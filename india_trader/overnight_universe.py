"""Resumable, sequential NSE universe history pass for both overnight strategies.

One immutable completed session is examined at a time. Swing paper staging may
use a clearly labeled validated subset above the coverage floor. This worker
never connects to a trading endpoint.
"""
from __future__ import annotations

import argparse
from datetime import date, datetime, time, timedelta
import hashlib
import json
import os
from pathlib import Path
import time as clock_time

from .core import IST
from .market_scanner import trading_day
from .nifty500_universe import load_nifty500_master
from .market_data_manager import MarketDataManager
from .overnight_settings import load as settings_load
from .overnight_paper import _path, snapshot, stage, MIN_SWING_COVERAGE_PCT
from .paper_lifecycle import _state_lock
from .paper_portfolios import _atomic_bytes
from . import swing_scan, positional_scan
from .provider_credentials import FIELDS, EXPIRY_FIELDS, resolve_credentials
from .strategy_contracts import CANDIDATES, PARTICIPATION

STATE = Path('trader/state/overnight/universe')
# A completed history collection is not a completed swing screen.
# Retain legacy values to recover runs that were incorrectly marked COMPLETE.
RETRYABLE_STAGING = frozenset({
    'SCREEN_STALE_BENCHMARK_NO_NEW_BUYS',
    'SCREEN_BLOCKED',
    'SCREEN_NO_ELIGIBLE_HISTORY',
    'SCREEN_INCOMPLETE_UNIVERSE_RESEARCH_ONLY',
    # A saved history pass does not mean a subsequent eligible staging
    # attempt happened. Reuse cache and reconsider without rescanning.
    'RESEARCH_ONLY_NO_PAPER_ORDERS',
    'HISTORICAL_RESEARCH_ONLY_NO_PAPER_ORDERS',
    'GLOBAL_ENTRY_HALT',
    'AI_UNAVAILABLE_NO_NEW_BUYS',
    'AI_EOD_CANDIDATE_LIMIT_NO_NEW_BUYS',
})
_CREDENTIAL_NAMES = {name for fields in FIELDS.values() for name in fields} | set(EXPIRY_FIELDS.values())
_BASE_CREDENTIAL_ENV = {name: os.environ[name] for name in _CREDENTIAL_NAMES if name in os.environ}


def _save(path, value):
    _atomic_bytes(path, json.dumps(value, sort_keys=True, allow_nan=False).encode())


def _history_digest(value):
    raw = json.dumps(value, sort_keys=True, allow_nan=False,
                     separators=(',', ':')).encode()
    return hashlib.sha256(raw).hexdigest()


def _publish_refreshed_history(folder, ticker, day, old_doc, new_doc,
                               reason, now):
    """Atomically replace one cached history only after the caller verified it."""
    path = Path(folder) / (ticker.replace('.', '_') + '.json')
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 2_000_000:
        raise ValueError('HISTORY_REFRESH_CACHE_UNAVAILABLE')
    record = json.loads(path.read_text(encoding='utf-8'))
    if (record.get('ticker') != ticker or record.get('date') != day.isoformat()
            or not isinstance(record.get('history'), dict)
            or not isinstance(old_doc, dict)):
        raise ValueError('HISTORY_REFRESH_CACHE_IDENTITY_MISMATCH')
    if (not isinstance(new_doc, dict) or
            new_doc.get('provider') not in ('UPSTOX', 'FYERS', 'NSE') or
            new_doc.get('orders_possible') is not False or
            not isinstance(new_doc.get('bars'), list) or
            not new_doc['bars'] or
            not isinstance(new_doc['bars'][-1], dict) or
            new_doc['bars'][-1].get('date') != day.isoformat()):
        raise ValueError('HISTORY_REFRESH_SOURCE_INVALID')

    old_hash = _history_digest(old_doc)
    current_hash = _history_digest(record['history'])
    new_hash = _history_digest(new_doc)
    if current_hash == new_hash:
        return False  # Idempotent if another worker already published this refresh.
    if current_hash != old_hash:
        raise ValueError('HISTORY_REFRESH_CACHE_CHANGED_DURING_RETRY')

    backup = path.with_name(path.name + '.pre-refresh-' + old_hash[:12] + '.bak')
    if backup.is_symlink():
        raise ValueError('HISTORY_REFRESH_BACKUP_UNSAFE')
    if not backup.exists():
        _save(backup, record)
    record['history'] = new_doc
    record['history_refresh_audit'] = {
        'at': now.isoformat(), 'reason': reason,
        'previous_sha256': old_hash, 'replacement_sha256': new_hash,
        'provider': new_doc['provider'],
    }
    _save(path, record)
    return True


def _save_research_attempt(report_path, report, day, now):
    """Preserve the last usable Swing result when a fresh attempt is blocked.

    An older SCANNED report is historical display data only. Paper staging
    always uses the current in-memory report and never this preserved file.
    """
    attempt = {
        'mode': 'PAPER_ONLY', 'paper_only': True, 'orders_possible': False,
        'requested_session': day.isoformat(),
        'attempted_at': now.isoformat(),
        'status': report.get('status'),
        'as_of': report.get('as_of'),
        'reason': report.get('reason'),
        'benchmark_error_category': report.get('benchmark_error_category'),
        'benchmark_provider_attempts': report.get('benchmark_provider_attempts', []),
        'error_category': report.get('error_category'),
        'skipped': report.get('skipped', []) if isinstance(report.get('skipped'), list) else [],
        'rank_universe_exclusions': report.get('rank_universe_exclusions', {}),
        'source_quality_count': len(report.get('source_quality', {})) if isinstance(report.get('source_quality'), dict) else 0,
        'universe_coverage': report.get('universe_coverage'),
    }
    if report.get('as_of') not in (None, day.isoformat()):
        attempt['reason'] = 'BENCHMARK_SESSION_MISMATCH'
    _save(report_path.with_name('swing-latest-attempt.json'), attempt)
    current = (report.get('status') in ('SCANNED', 'RISK_OFF') and
               report.get('as_of') == day.isoformat())
    if not current and report_path.is_file():
        # Only preserve a completed successful scan; do not silently promote
        # an old or blocked attempt into today's actionable research.
        if report_path.is_symlink():
            raise ValueError('RESEARCH_REPORT_SYMLINK')
        if report_path.stat().st_size > 2_000_000:
            raise ValueError('RESEARCH_REPORT_OVERSIZED')
        previous = json.loads(report_path.read_text(encoding='utf-8'))
        if (previous.get('status') in ('SCANNED', 'RISK_OFF') and
                isinstance(previous.get('as_of'), str)):
            return
    _save(report_path, report)


def _source_day(now):
    """Select a recent, verified completed session; never rewind for years.

    An unavailable future-year calendar must not silently make old historical
    prices appear to be yesterday's actionable overnight research.
    """
    day = swing_scan._cutoff(now)
    for _ in range(15):
        if trading_day(day)[0]:
            return day
        day -= timedelta(days=1)
    raise ValueError("NO_RECENT_VERIFIED_NSE_SESSION")


def _members(root, now=None):
    # Never build new Swing/Positional research or paper BUYs from broad NSE EQ.
    # A missing current official NIFTY 500 source blocks staging, not widens it.
    return swing_scan._universe(sorted(load_nifty500_master(root, now=now)))


def _refresh_credentials(root, now):
    """Resolve the same dashboard or mounted read-only data keys as other workers."""
    base = {name: value for name, value in os.environ.items()
            if name not in _CREDENTIAL_NAMES}
    base.update(_BASE_CREDENTIAL_ENV)
    selected = resolve_credentials(root, environ=base, compose_dir='/run/secrets', now=now)
    for name in _CREDENTIAL_NAMES:
        os.environ.pop(name, None)
    os.environ.update(selected)


class CachedManager:
    def __init__(self, folder):
        self.folder = folder

    def fetch_daily(self, ticker, end_day=None):
        path = self.folder / (ticker.replace('.', '_') + '.json')
        row = json.loads(path.read_text(encoding='utf-8'))
        if row['ticker'] != ticker or row['date'] < end_day.isoformat():
            raise ValueError('STALE_UNIVERSE_CACHE')
        primary = row.get('primary')
        if not isinstance(primary, dict):
            raise ValueError('PRIMARY_DAILY_UNAVAILABLE')
        return {**primary, 'bars': [bar for bar in primary['bars']
                                    if bar['date'] <= end_day.isoformat()]}


def _usable_history_cache(path, ticker, day, *, verified_only=False):
    """A research fallback must be retried after broker data recovers."""
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 2_000_000:
            return False
        row = json.loads(path.read_text(encoding="utf-8"))
        if row.get("ticker") != ticker or row.get("date") != day.isoformat():
            return False
        history = row.get("history")
        if verified_only and (not isinstance(history, dict) or
                history.get("provider") not in ("UPSTOX", "FYERS", "NSE")):
            return False
        bars = history.get("bars") if isinstance(history, dict) else history
        return (isinstance(bars, list) and bool(bars) and
                isinstance(bars[-1], dict) and bars[-1].get("date") == day.isoformat())
    except (OSError, ValueError, TypeError, AttributeError):
        return False


def _combined_coverage(collection, screen):
    """Preserve source-validation gaps discovered by the strategy scanner."""
    if not isinstance(screen, dict):
        return collection
    valid = min(collection["valid"], screen.get("valid", 0))
    return {**collection, "valid": valid,
            "excluded": collection["total"] - valid,
            "complete": collection["complete"] and screen.get("complete") is True,
            "paper_staging_eligible": (collection["paper_staging_eligible"] and
                                       screen.get("paper_staging_eligible") is True)}


def _positional_due(root, day, now, cfg):
    from .strategy_contracts import CANDIDATES
    from .positional_momentum_scan import recoverable_completed_month_end
    active = snapshot(root, "positional").get("active_strategy_version")
    return (recoverable_completed_month_end(day, root=root, now=now) is not None
            if active == CANDIDATES["positional"] else
            day.weekday() == cfg["positional"]["review_weekday"])


def once(root, *, now=None, max_symbols=None, manager=None, history_fetcher=None,
         ai_adapter=None, research_only=False, swing_only=False, as_of=None, clock_fn=None):
    root = Path(root)
    live_clock = clock_fn is not None or now is None
    initial = datetime.now(IST) if now is None else now.astimezone(IST)
    read_clock = clock_fn or ((lambda: datetime.now(IST)) if live_clock else (lambda: initial))
    now = initial
    cfg = settings_load(root)
    from .strategy_controls import explicit, synchronize
    preferences=explicit(root)
    if preferences is not None:
        for horizon in ('swing','positional'):
            synchronize(root,horizon,now)
            cfg[horizon]={**cfg[horizon],'enabled':preferences[horizon]['enabled']}
        cfg['automation_enabled']=True

    requested_horizons = ('swing',) if swing_only else ('swing','positional')
    if preferences is not None and not research_only and not any(cfg[h]['enabled'] for h in requested_horizons):
        return {'status':'DISABLED','paper_only':True,'orders_possible':False}
    if not cfg['universe_enabled']:
        return {'status': 'DISABLED', 'paper_only': True, 'orders_possible': False}
    if now.time() < time(0, 0):
        raise ValueError('INVALID_CLOCK')
    day = date.fromisoformat(as_of) if isinstance(as_of, str) else as_of or _source_day(now)
    if not isinstance(day, date) or isinstance(day, datetime) or day > _source_day(now) or not trading_day(day)[0]:
        raise ValueError('INVALID_COMPLETED_SESSION')
    members = _members(root, now)
    if max_symbols is not None and (type(max_symbols) is not int or max_symbols < 1):
        raise ValueError('INVALID_BATCH_LIMIT')
    fingerprint = hashlib.sha256('\n'.join(members).encode()).hexdigest()
    folder = root / STATE / day.isoformat()
    manifest_path = folder / 'manifest.json'
    if manager is None:
        _refresh_credentials(root, now)
    source = manager if manager is not None else MarketDataManager(now=now, root=root)
    fetch = history_fetcher or getattr(source, 'fetch_daily_history', swing_scan.yahoo_daily_history)
    if history_fetcher is None and isinstance(source, MarketDataManager):
        from functools import partial
        fetch = partial(source.fetch_daily_history, allow_short_history=True)
    with _state_lock(root / STATE / 'worker.json'):
        requested = ('swing',) if swing_only else ('swing', 'positional')
        verified_only = any(
            cfg[strategy]['enabled'] and _path(root, strategy).is_file() and
            snapshot(root, strategy).get('active_strategy_version') in (CANDIDATES[strategy], PARTICIPATION if strategy == 'swing' else CANDIDATES[strategy])
            for strategy in requested)
        if history_fetcher is None and isinstance(source, MarketDataManager) and verified_only:
            from functools import partial
            fetch = partial(source.fetch_daily_history, allow_short_history=True, recover_nse=True)
        eligible = {strategy for strategy in requested
                    if cfg['automation_enabled'] and cfg[strategy]['enabled']
                    and _path(root, strategy).is_file()
                    and (strategy != 'positional' or
                         _positional_due(root, day, now, cfg))}
        evidence_sensitive = {strategy for strategy in eligible
                              if snapshot(root, strategy).get('active_strategy_version')
                              in (CANDIDATES[strategy], PARTICIPATION if strategy == 'swing' else CANDIDATES[strategy])}
        from .positional_sector_recovery import revision
        evidence_revision = revision(root, day) if evidence_sensitive else None
        recovery_refresh = False
        staged_before = {}
        versions = {h:snapshot(root,h).get('active_strategy_version') for h in requested if _path(root,h).is_file()}
        if manifest_path.is_symlink():
            raise ValueError('UNIVERSE_CHECKPOINT_SYMLINK')
        if manifest_path.is_file():
            manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
            if manifest.get('date') != day.isoformat() or manifest.get('universe_sha256') != fingerprint:
                raise ValueError('UNIVERSE_CHANGED_DURING_PASS')
            saved, excluded = manifest.get('completed'), manifest.get('excluded')
            # Never trust an inconsistent checkpoint to authorize staging.
            if (not isinstance(saved, list) or not isinstance(excluded, dict) or
                    any(not isinstance(name, str) for name in saved) or
                    len(saved) != len(set(saved)) or
                    not set(saved).issubset(members) or
                    not set(excluded).issubset(members) or
                    set(saved).intersection(excluded)):
                raise ValueError('INVALID_UNIVERSE_CHECKPOINT')
            # Never count a missing/replaced history artifact as a completed
            # ticker. Crash recovery should refetch only lost cache files.
            manifest['completed'] = [
                ticker for ticker in saved
                if _usable_history_cache(folder / (ticker.replace('.', '_') + '.json'),
                                         ticker, day, verified_only=verified_only)]
            # A previously completed scan may predate account initialization,
            # a newly enabled strategy or an earlier --swing-only pass.
            # Reuse the completed symbol cache rather than silently skipping
            # the newly eligible strategy's paper/research step.
            staged_before = manifest.get('staging', {})
            saved_versions = manifest.get('strategy_versions', {})
            profile_changed = (preferences is not None and 'strategy_versions' not in manifest) or any(h in saved_versions and saved_versions[h] != v for h,v in versions.items())
            recovery_refresh = profile_changed or bool(evidence_sensitive and
                manifest.get('status') == 'COMPLETE' and
                manifest.get('eligibility_evidence_revision') != evidence_revision)
            if (manifest.get('status') == 'COMPLETE' and not recovery_refresh and
                    not manifest['excluded'] and
                    len(manifest['completed']) == len(members) and
                    isinstance(staged_before, dict) and
                    eligible.issubset(staged_before) and not any(
                        isinstance(value, str) and
                        (value in RETRYABLE_STAGING or value.startswith('BLOCKED_'))
                        for value in staged_before.values())):
                return {'status': 'COMPLETE', 'date': day.isoformat(),
                        'total': len(members), 'completed': len(manifest['completed']),
                        'excluded': len(manifest['excluded']),
                        'paper_only': True, 'orders_possible': False}
        else:
            manifest = {'date': day.isoformat(), 'universe_sha256': fingerprint,
                        'total': len(members), 'completed': [], 'excluded': {},
                        'status': 'SCANNING', 'orders_possible': False}
            _save(manifest_path, manifest)
        completed = set(manifest['completed'])
        # Attempt every never-checked stock before retrying previously failed
        # stocks; a bad first ticker must not starve later names in a manual
        # one-ticker resume or in the unattended sequential pass.
        pending = ([name for name in members
                    if name not in completed and name not in manifest['excluded']] +
                   [name for name in members if name in manifest['excluded']])
        diagnostics = manifest.setdefault('collection_diagnostics', {})
        if not isinstance(diagnostics, dict) or not set(diagnostics).issubset(members):
            raise ValueError('INVALID_COLLECTION_DIAGNOSTICS')
        for ticker in pending[:max_symbols]:
            last_error = None
            for attempt in range(1, 5):
                try:
                    attempt_at = read_clock().astimezone(IST)
                    if isinstance(source, MarketDataManager) and live_clock:
                        source.now = attempt_at
                    history = fetch(ticker, day)
                    frame = swing_scan._validated_rows(history['bars'] if isinstance(history, dict)
                                                       else history, day)
                    if verified_only and not research_only and (not isinstance(history, dict) or
                            history.get('provider') not in ('UPSTOX', 'FYERS', 'NSE') or
                            frame.index[-1].date() != day):
                        raise ValueError('VERIFIED_COMPLETED_HISTORY_REQUIRED')
                    try:
                        primary = source.fetch_daily(ticker, end_day=day)
                        if primary.get('provider') not in ('UPSTOX', 'FYERS', 'NSE') or primary.get('orders_possible') is not False or primary.get('entry_ready') is not False:
                            raise ValueError('UNTRUSTED_PRIMARY_DAILY')
                    except Exception:
                        # The last Yahoo fallback can support research, while
                        # settlement still requires broker or NSE verification.
                        rows = history['bars'] if isinstance(history, dict) else history
                        primary = {'provider': 'YAHOO', 'bars': rows[-35:],
                                   'orders_possible': False, 'entry_ready': False}
                    _save(folder / (ticker.replace('.', '_') + '.json'),
                          {'ticker': ticker, 'date': day.isoformat(), 'primary': primary,
                           'history': history})
                    manifest['completed'].append(ticker)
                    manifest['excluded'].pop(ticker, None)
                    if ticker in diagnostics:
                        diagnostics[ticker].update({
                            'recovered_at': read_clock().astimezone(IST).isoformat(),
                            'recovered_provider': history.get('provider') if isinstance(history, dict) else 'YAHOO',
                            'recovered_history_sha256': _history_digest(history)})
                    last_error = None
                    break
                except Exception as exc:
                    from .failure_diagnostics import exception_details
                    detail = exception_details(exc, 'OVERNIGHT_HISTORY_COLLECTION')
                    last_error = {'reason': type(exc).__name__, 'failure': detail,
                                  'provider_attempts': detail.get('provider_attempts', [])}
                    stamp = read_clock().astimezone(IST).isoformat()
                    retained = diagnostics.setdefault(ticker, {
                        'first_failed_at': stamp, 'first_failure': detail, 'failed_attempts': 0})
                    retained.update({'last_failed_at': stamp, 'last_failure': detail,
                                     'failed_attempts': min(retained['failed_attempts'] + 1, 1_000_000)})
                    if attempt < 4:
                        clock_time.sleep(attempt)
            if last_error is not None:
                manifest['excluded'][ticker] = {**last_error, 'attempts': 4, 'retries': 3}
            _save(manifest_path, manifest)
        if live_clock:
            now = read_clock().astimezone(IST)
        if len(manifest['completed']) + len(manifest['excluded']) != len(members):
            return {'status': 'SCANNING', 'date': day.isoformat(), 'total': len(members),
                    'completed': len(manifest['completed']), 'excluded': len(manifest['excluded']),
                    'paper_only': True, 'orders_possible': False}
        # Missing histories prohibit paper staging, but validated members can
        # still produce an explicitly incomplete, research-only screen.
        incomplete = bool(manifest['excluded'])
        available = [name for name in members if name in manifest['completed']]
        partial_swing_allowed = (incomplete and
            len(available) * 100 >= len(members) * MIN_SWING_COVERAGE_PCT)
        if not available:
            manifest['status'] = 'INCOMPLETE_UNIVERSE' if incomplete else 'NO_VALID_HISTORY'
            manifest['staging'] = {'reason': 'MISSING_VERIFIED_HISTORY_NO_PAPER_STAGING'}
            _save(manifest_path, manifest)
            return manifest
        def cached_history(ticker, cutoff):
            if ticker in ('^NSEI', '^NIFTY500', '^INDIAVIX'):
                return fetch(ticker, cutoff)
            row = json.loads((folder / (ticker.replace('.', '_') + '.json')).read_text(encoding='utf-8'))
            if row['date'] < cutoff.isoformat():
                raise ValueError('CACHE_DATE_MISMATCH')
            history = row['history']
            if isinstance(history, dict):
                return {**history, 'bars': [bar for bar in history['bars']
                                             if bar['date'] <= cutoff.isoformat()]}
            return [bar for bar in history if bar['date'] <= cutoff.isoformat()]
        cached = CachedManager(folder)
        staged = {}
        from .entry_control import control_path, read_control
        from .overnight_ai import veto_buys, _active_buy
        halted = read_control(control_path(root / 'trader/state/paper-lifecycle.json'))['halted']
        for strategy in (('swing',) if swing_only else ('swing', 'positional')):
            if not cfg['automation_enabled'] or not cfg[strategy]['enabled'] or not _path(root, strategy).is_file():
                continue
            if strategy == 'positional' and not _positional_due(root, day, now, cfg):
                continue
            if incomplete and strategy != 'swing':
                staged[strategy] = 'INCOMPLETE_UNIVERSE_NO_PAPER_STAGING'
                continue
            report_path = root / 'trader/state/overnight/research' / (strategy + '.json')
            coverage = {'total': len(members), 'valid': len(available),
                        'excluded': len(manifest['excluded']), 'complete': not incomplete,
                        'paper_staging_eligible': not incomplete or partial_swing_allowed,
                        # Bind this staging report to the same official index
                        # membership used by the resumed cache manifest.
                        'universe_sha256': fingerprint}
            if incomplete and not partial_swing_allowed and report_path.is_file():
                try:
                    previous = json.loads(report_path.read_text(encoding='utf-8'))
                    if (previous.get('as_of') == day.isoformat() and
                            previous.get('universe_coverage') == coverage and
                            previous.get('status') == 'INCOMPLETE_UNIVERSE_RESEARCH_ONLY'):
                        staged[strategy] = 'INCOMPLETE_UNIVERSE_NO_PAPER_STAGING'
                        continue
                except (OSError, ValueError, TypeError):
                    pass
            if (recovery_refresh and strategy not in evidence_sensitive and
                    isinstance(staged_before, dict) and strategy in staged_before and
                    staged_before[strategy] not in RETRYABLE_STAGING and
                    not str(staged_before[strategy]).startswith('BLOCKED_')):
                # A sector recovery is not a new legacy strategy signal.
                staged[strategy] = staged_before[strategy]
                continue
            held = snapshot(root, strategy)
            research_day = day
            if (strategy == 'positional' and
                    held.get('active_strategy_version') == CANDIDATES['positional']):
                from .positional_momentum_scan import recoverable_completed_month_end
                research_day = recoverable_completed_month_end(
                    day, root=root, now=now)
                if research_day is None:
                    staged[strategy] = 'WAIT_VERIFIED_MONTH_END'
                    continue
            common = {'manager': cached, 'history_fetcher': cached_history,
                      'now': now, 'as_of': research_day}
            if (strategy == 'swing' and
                    held.get('active_strategy_version') == PARTICIPATION):
                common['history_refresher'] = fetch
                common['history_cache_writer'] = (
                    lambda ticker, cutoff, old_doc, new_doc, reason:
                    _publish_refreshed_history(
                        folder, ticker, cutoff, old_doc, new_doc, reason, now))
            if strategy == 'swing':
                report = swing_scan.screen_swing(
                    available, capital=held['initial_capital_inr'],
                    held_tickers=list(held['positions']),
                    max_signals=(30 if held.get("active_strategy_version") ==
                                 CANDIDATES["swing"] else 5),
                    paper_snapshot=held, root=root, **common)
            else:
                report = positional_scan.screen_positional(available,
                    capital=held['initial_capital_inr'], paper_snapshot=held,
                    root=root, **common)
            coverage = _combined_coverage(coverage, report.get('universe_coverage'))
            report['universe_coverage'] = coverage
            if incomplete and not partial_swing_allowed:
                report['screen_status'] = report['status']
                if report['status'] in ('SCANNED', 'RISK_OFF'):
                    report['status'] = 'INCOMPLETE_UNIVERSE_RESEARCH_ONLY'
                report['orders_possible'] = False
                report['entry_ready'] = False
                if strategy == 'swing':
                    _save_research_attempt(report_path, report, day, now)
                else:
                    _save(report_path, report)
                staged[strategy] = 'INCOMPLETE_UNIVERSE_NO_PAPER_STAGING'
                continue
            field = 'signals' if strategy == 'swing' else 'proposals'
            if halted:
                report[field] = [row for row in report[field]
                                 if not _active_buy(row, strategy)]
                staged[strategy] = 'GLOBAL_ENTRY_HALT'
            elif cfg['ai_veto_enabled'] and report['status'] in ('SCANNED', 'RISK_OFF'):
                active = [row for row in report[field] if _active_buy(row, strategy)]
                if len(active) > cfg['max_report_candidates']:
                    report[field] = [row for row in report[field]
                                     if not _active_buy(row, strategy)]
                    staged[strategy] = 'AI_EOD_CANDIDATE_LIMIT_NO_NEW_BUYS'
                else:
                    try:
                        report, decision = veto_buys(root, strategy, report, now=now,
                                                     adapter=ai_adapter)
                        staged[strategy] = decision['status']
                    except Exception:
                        report[field] = [row for row in report[field]
                                         if not _active_buy(row, strategy)]
                        staged[strategy] = 'AI_UNAVAILABLE_NO_NEW_BUYS'
            if strategy == 'swing':
                _save_research_attempt(report_path, report, day, now)
            else:
                _save(report_path, report)
            if report.get('as_of') != research_day.isoformat():
                staged[strategy] = 'SCREEN_STALE_BENCHMARK_NO_NEW_BUYS'
                continue
            if research_only or day != _source_day(now):
                staged[strategy] = ('RESEARCH_ONLY_NO_PAPER_ORDERS' if research_only
                                    else 'HISTORICAL_RESEARCH_ONLY_NO_PAPER_ORDERS')
                continue
            if report['status'] in (('SCANNED',) if strategy == 'swing' else ('SCANNED', 'RISK_OFF')):
                try:
                    stage_status = stage(root, strategy, report, now=now)['status']
                    # A successful SELL-only staging pass does not lift an
                    # emergency BUY halt or retroactively authorize rejected
                    # AI BUYs. Keep the gate visible and retry when resolved.
                    if staged.get(strategy) not in (
                            'GLOBAL_ENTRY_HALT', 'AI_UNAVAILABLE_NO_NEW_BUYS',
                            'AI_EOD_CANDIDATE_LIMIT_NO_NEW_BUYS'):
                        staged[strategy] = stage_status
                except Exception as exc:
                    from .failure_diagnostics import exception_details
                    manifest.setdefault('staging_diagnostics', {})[strategy] = {
                        'at': now.isoformat(), **exception_details(exc, 'EOD_SCAN')}
                    staged[strategy] = 'BLOCKED_' + type(exc).__name__
            else:
                staged[strategy] = 'SCREEN_' + report['status']
        if evidence_sensitive:
            manifest['eligibility_evidence_revision'] = evidence_revision
        manifest['strategy_versions'] = versions
        manifest['staging'] = staged
        if incomplete and (not partial_swing_allowed or 'swing' not in staged):
            manifest['staging']['reason'] = 'MISSING_VERIFIED_HISTORY_NO_PAPER_STAGING'
            manifest['status'] = 'INCOMPLETE_UNIVERSE'
        elif any(value.startswith('BLOCKED_') for value in staged.values()):
            manifest['status'] = 'STAGE_BLOCKED'
        elif any(value in RETRYABLE_STAGING - {
                'RESEARCH_ONLY_NO_PAPER_ORDERS',
                'HISTORICAL_RESEARCH_ONLY_NO_PAPER_ORDERS'}
                 for value in staged.values()):
            manifest['status'] = 'SCREEN_BLOCKED'
        else:
            manifest['status'] = 'COMPLETE_WITH_EXCLUSIONS' if incomplete else 'COMPLETE'
        _save(manifest_path, manifest)
        return {'status': manifest['status'], 'date': day.isoformat(), 'total': len(members),
                'completed': len(available), 'excluded': len(manifest['excluded']),
                'staging': staged,
                'paper_only': True, 'orders_possible': False}


def main(argv=None):
    parser = argparse.ArgumentParser(prog='python -m india_trader overnight-universe')
    parser.add_argument('command', choices=('once', 'run'))
    parser.add_argument('--root', default='.')
    parser.add_argument('--batch-size', type=int, default=None,
                        help='Optional manual once/checkpoint test limit; unattended run always processes the complete remaining universe sequentially')
    parser.add_argument('--research-only', action='store_true',
                        help='save reports without staging paper orders')
    parser.add_argument('--swing-only', action='store_true',
                        help='screen swing only after the shared history pass')
    parser.add_argument('--as-of', help='completed NSE session to resume (YYYY-MM-DD)')
    args = parser.parse_args(argv)
    if args.command == 'once':
        print(json.dumps(once(args.root, max_symbols=args.batch_size,
                              research_only=args.research_only,
                              swing_only=args.swing_only, as_of=args.as_of)))
        return 0
    last_day = None
    last_evidence_revision = None
    last_blocked_retry = None
    last_blocked_day = None
    while True:
        now = datetime.now(IST)
        if time(0, 30) <= now.time() < time(8, 45) or args.research_only and args.as_of:
            try:
                day = date.fromisoformat(args.as_of) if args.as_of else _source_day(now)
                from .positional_sector_recovery import revision
                evidence_revision = revision(args.root, day)
            except (OSError, ValueError, TypeError, KeyError) as exc:
                # Calendar proof is unavailable. Keep the worker alive without
                # rolling back to an unverified historical NSE trading date.
                day = now.date()
                result = {'status': 'SOURCE_UNAVAILABLE',
                          'error_category': type(exc).__name__,
                          'paper_only': True, 'orders_possible': False}
                print(json.dumps(result), flush=True)
                last_blocked_day, last_blocked_retry = day, now
            else:
                # A failed official index, history/manifest or benchmark fetch
                # is not a permanent worker exit. Retry with a bounded cadence
                # without touching previously completed per-symbol checkpoints.
                due = (last_blocked_day != day or last_blocked_retry is None or
                       now - last_blocked_retry >= timedelta(minutes=15))
                if (last_day != day or evidence_revision != last_evidence_revision) and due:
                    try:
                        result = once(args.root, now=now, max_symbols=None,
                                      research_only=args.research_only,
                                      swing_only=args.swing_only, as_of=args.as_of,
                                      clock_fn=lambda: datetime.now(IST))
                    except (OSError, ValueError, TypeError, KeyError,
                            IndexError, AttributeError) as exc:
                        result = {'status': 'SOURCE_UNAVAILABLE',
                                  'error_category': type(exc).__name__,
                                  'paper_only': True, 'orders_possible': False}
                    print(json.dumps(result), flush=True)
                    if result['status'] in (
                            'SOURCE_UNAVAILABLE', 'SCREEN_BLOCKED',
                            'STAGE_BLOCKED', 'INCOMPLETE_UNIVERSE'):
                        last_blocked_day, last_blocked_retry = day, now
                    elif result['status'] != 'SCANNING':
                        last_day = day
                        # Capture before screening: if a concurrent collector
                        # publishes more sectors mid-pass, refresh next loop.
                        last_evidence_revision = evidence_revision
                        last_blocked_day, last_blocked_retry = None, None
        clock_time.sleep(30)


if __name__ == '__main__':
    raise SystemExit(main())
