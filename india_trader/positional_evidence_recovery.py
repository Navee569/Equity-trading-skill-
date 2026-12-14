"""Append-only NSE circuit / dual-source corporate history recovery.

Original ledgers, research inputs and dated eligibility audits are immutable.
Recovered evidence is available only from its actual capture time. Corporate
prices are rebuilt from the exchange's raw OHLCV, never adjusted twice.
"""
from __future__ import annotations
from .positional_eligibility import audit_path, recovery_folder
from datetime import date, datetime, timedelta
from decimal import Decimal
from fractions import Fraction
import hashlib
import csv
import io
from functools import lru_cache
import json
from pathlib import Path
import re

from .core import IST
from . import positional_nse_price_reports as reports
from .positional_nse_circuits import _write_once

DEST = Path('trader/state/overnight/eligibility/source-recovery')
MAX_BYTES = 2_000_000


class EvidenceRecoveryError(ValueError):
    pass


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, allow_nan=False).encode()).hexdigest()


def _safe(path):
    if any(p.is_symlink() for p in (path, *path.parents)):
        raise EvidenceRecoveryError('SOURCE_RECOVERY_SYMLINK')
    return path


def _read(path):
    _safe(path)
    if not path.is_file() or not 1 <= path.stat().st_size <= MAX_BYTES:
        raise EvidenceRecoveryError('SOURCE_RECOVERY_SIZE_OR_TYPE_INVALID')
    try:
        return json.loads(path.read_bytes())
    except (OSError, ValueError, TypeError):
        raise EvidenceRecoveryError('SOURCE_RECOVERY_JSON_INVALID') from None


def _publish(path, doc):
    _safe(path)
    raw = (json.dumps(doc, sort_keys=True, allow_nan=False) + '\n').encode()
    if len(raw) > MAX_BYTES:
        raise EvidenceRecoveryError('SOURCE_RECOVERY_OVERSIZED')
    if not path.exists():
        _write_once(path, raw)


def revision(root, as_of):
    folder = _safe(recovery_folder(root, DEST, as_of))
    paths = sorted(folder.rglob('*.json'))
    if len(paths) > 5000:
        raise EvidenceRecoveryError('SOURCE_RECOVERY_TOO_MANY_FILES')
    if not paths:
        return None
    return _digest([(str(p.relative_to(folder)), _digest(_read(p))) for p in paths])


def _common(record, raw, now):
    return {'schema': 1, 'as_of': record['as_of'],
            'base_audit_sha256': hashlib.sha256(raw).hexdigest(),
            'captured_at': now.isoformat(), 'paper_only': True,
            'orders_possible': False, 'historically_point_in_time_verified': False}


def _valid_common(doc, record, raw, now):
    if (not isinstance(doc, dict) or doc.get('schema') != 1 or
            doc.get('as_of') != record['as_of'] or
            doc.get('base_audit_sha256') != hashlib.sha256(raw).hexdigest() or
            doc.get('paper_only') is not True or doc.get('orders_possible') is not False or
            doc.get('historically_point_in_time_verified') is not False):
        raise EvidenceRecoveryError('SOURCE_RECOVERY_BASE_PROVENANCE_INVALID')
    try:
        captured = datetime.fromisoformat(doc['captured_at'])
        base = datetime.fromisoformat(record['captured_at'])
        if captured.tzinfo is None or captured < base:
            raise ValueError()
    except (KeyError, TypeError, ValueError):
        raise EvidenceRecoveryError('SOURCE_RECOVERY_CAPTURE_TIME_INVALID') from None
    return captured <= now


@lru_cache(maxsize=600)
def _archive_hash(path, size, modified, created):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _validate_sources(root, sources, count, as_of, *, bars=None):
    if not isinstance(sources, list) or len(sources) != count:
        raise EvidenceRecoveryError('NSE_RECOVERY_SOURCE_COUNT_INVALID')
    days = []
    for item in sources:
        day = date.fromisoformat(item['as_of'])
        days.append(day.isoformat())
        if item.get('source_url') != reports.URL.format(day=day.strftime('%d%m%y')) or not re.fullmatch('[0-9a-f]{64}', item.get('sha256', '')):
            raise EvidenceRecoveryError('NSE_RECOVERY_SOURCE_ORIGIN_INVALID')
        security = item.get('security_source')
        if security is not None:
            from .positional_nse_security_history import ROOT, URL, MAX_BYTES
            if security.get('as_of') != day.isoformat() or security.get('source_url') != URL.format(day=day.strftime('%d%m%Y')) or not re.fullmatch('[0-9a-f]{64}',security.get('sha256','')):
                raise EvidenceRecoveryError('NSE_SECURITY_RECOVERY_PROVENANCE_INVALID')
            secure_path=_safe(Path(root)/ROOT/(day.isoformat()+'.csv.gz'));meta=secure_path.stat()
            if not 1<=meta.st_size<=MAX_BYTES or _archive_hash(str(secure_path),meta.st_size,meta.st_mtime_ns,meta.st_ctime_ns)!=security['sha256']:
                raise EvidenceRecoveryError('NSE_SECURITY_RECOVERY_HASH_MISMATCH')
        prior = item.get('security_previous_source')
        if prior is not None:
            from .positional_nse_security_history import ROOT, URL, MAX_BYTES
            prior_day=date.fromisoformat(prior['as_of'])
            if not 1<=(day-prior_day).days<=15 or prior.get('source_url')!=URL.format(day=prior_day.strftime('%d%m%Y')) or not re.fullmatch('[0-9a-f]{64}',prior.get('sha256','')):
                raise EvidenceRecoveryError('NSE_PREVIOUS_SECURITY_PROVENANCE_INVALID')
            previous_path=_safe(Path(root)/ROOT/(prior_day.isoformat()+'.csv.gz'));meta=previous_path.stat()
            if not 1<=meta.st_size<=MAX_BYTES or _archive_hash(str(previous_path),meta.st_size,meta.st_mtime_ns,meta.st_ctime_ns)!=prior['sha256']:
                raise EvidenceRecoveryError('NSE_PREVIOUS_SECURITY_HASH_MISMATCH')
        path = _safe(Path(root) / reports.ROOT / (day.isoformat()+'.zip'))
        stat = path.stat()
        if not 1 <= stat.st_size <= reports.MAX_BYTES or _archive_hash(str(path), stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns) != item['sha256']:
            raise EvidenceRecoveryError('NSE_RECOVERY_ARCHIVE_HASH_MISMATCH')
    if days != sorted(set(days)) or days[-1] != as_of or (bars is not None and days != [b['date'] for b in bars]):
        raise EvidenceRecoveryError('NSE_RECOVERY_SOURCE_SESSIONS_INVALID')


def apply(root, record, raw, items, *, now):
    """Overlay independently verified source proof, without rewriting base flags."""
    folder = _safe(recovery_folder(root, DEST, date.fromisoformat(record['as_of']), record))
    confirmed = folder / 'not-before.json'
    if confirmed.exists():
        confirmation = _read(confirmed)
        if confirmation.get('kind') != 'SOURCE_RECOVERY_NOT_BEFORE':
            raise EvidenceRecoveryError('SOURCE_RECOVERY_CONFIRMATION_INVALID')
        if not _valid_common(confirmation, record, raw, now):
            return items
    listing_path = folder / 'listings.json'
    if listing_path.exists():
        listing = _read(listing_path)
        if _valid_common(listing, record, raw, now):
            if listing.get('kind') != 'NSE_CURRENT_LISTING_DATES' or listing.get('source_url') != LISTING_URL or not re.fullmatch('[0-9a-f]{64}', listing.get('sha256', '')) or not set(listing.get('listing_dates', {})) <= set(items):
                raise EvidenceRecoveryError('NSE_LISTING_RECOVERY_PROVENANCE_INVALID')
            for ticker, day in listing['listing_dates'].items():
                if date.fromisoformat(day) > date.fromisoformat(record['as_of']):
                    raise EvidenceRecoveryError('NSE_LISTING_DATE_FUTURE')
                items[ticker].update(official_listing_date=day,
                    official_listing_source_sha256=listing['sha256'])
    candidates = [folder/name for name in ('circuits.json','circuits-isin.json','circuits-identity.json')]
    candidates += list(folder.glob('circuits-identity-*.json'))
    visible = []
    for path in candidates:
        if path.exists():
            value = _read(path)
            if _valid_common(value, record, raw, now):
                visible.append((datetime.fromisoformat(value['captured_at']),path.name,path))
    circuit = max(visible)[2] if visible else None
    if circuit is not None:
        doc = _read(circuit)
        if _valid_common(doc, record, raw, now):
            days = doc.get('sources', [])
            if (doc.get('kind') not in ('NSE_REPORTED_LIMIT_HITS', 'NSE_REPORTED_LIMIT_HITS_ISIN', 'NSE_REPORTED_LIMIT_HITS_IDENTITY') or len(days) != 126 or
                    len({r.get('as_of') for r in days}) != 126 or
                    [r.get('as_of') for r in days] != sorted(r.get('as_of') for r in days) or
                    days[-1]['as_of'] != record['as_of'] or
                    not isinstance(doc.get('stocks'), dict) or set(doc['stocks']) != set(items)):
                raise EvidenceRecoveryError('NSE_CIRCUIT_RECOVERY_COVERAGE_INVALID')
            _validate_sources(root, days, 126, record['as_of'])
            for source in days:
                day = date.fromisoformat(source['as_of'])
                if source.get('source_url') != reports.URL.format(day=day.strftime('%d%m%y')) or not re.fullmatch('[0-9a-f]{64}', source.get('sha256', '')):
                    raise EvidenceRecoveryError('NSE_CIRCUIT_RECOVERY_ORIGIN_INVALID')
            for ticker, proof in doc['stocks'].items():
                if not isinstance(proof, dict) or type(proof.get('circuit_history_verified')) is not bool or not set(proof) <= {'circuit_history_verified', 'circuit_hits_126', 'circuit_hits_120', 'circuit_hits_5'}:
                    raise EvidenceRecoveryError('NSE_CIRCUIT_RECOVERY_FIELDS_INVALID')
                if proof.get('circuit_history_verified') is not True:
                    # A pre-listing session cannot be manufactured as a zero
                    # hit. Surface the strategy lookback exclusion explicitly.
                    listed = items[ticker].get('official_listing_date')
                    if isinstance(listed, str) and days[0]['as_of'] < listed:
                        items[ticker].update(
                            circuit_history_block_reason='INSUFFICIENT_POST_LISTING_CIRCUIT_HISTORY',
                            circuit_required_sessions=126,
                            circuit_first_required_session=days[0]['as_of'],
                            circuit_official_listing_date=listed)
                    else:
                        items[ticker]['circuit_history_block_reason'] = 'DATED_CIRCUIT_SOURCE_UNVERIFIED'
                    continue
                counts = [proof.get('circuit_hits_' + str(n)) for n in (126, 120, 5)]
                if not all(type(c) is int and 0 <= c <= n for c, n in zip(counts, (126, 120, 5))) or not counts[2] <= counts[1] <= counts[0] or counts[0]-counts[1] > 6:
                    raise EvidenceRecoveryError('NSE_CIRCUIT_RECOVERY_COUNTS_INVALID')
                items[ticker].update(proof)
                items[ticker]['circuit_evidence_source'] = 'NSE_DATED_REPORTED_BAND_HITS'
                items[ticker]['circuit_recovered_at'] = doc['captured_at']
    for ticker, item in items.items():
        path = folder / ('price-' + ticker + '.json')
        if not path.exists():
            continue
        doc = _read(path)
        if not _valid_common(doc, record, raw, now):
            continue
        if (doc.get('kind') != 'NSE_RAW_DUAL_SOURCE_PRICE_HISTORY' or
                doc.get('ticker') != ticker or
                doc.get('isin') != item.get('source_instrument_isin') or
                doc.get('history_sha256') != _digest(doc.get('bars')) or
                len(doc.get('sources', [])) != 260 or
                not isinstance(doc.get('upstox_sha256'), str) or
                not re.fullmatch('[0-9a-f]{64}', doc['upstox_sha256']) or
                not re.fullmatch('[0-9a-f]{64}', doc.get('nse_actions_sha256', ''))):
            raise EvidenceRecoveryError('NSE_PRICE_RECOVERY_PROVENANCE_INVALID')
        for factor in doc.get('factors', []):
            if 'prior_proof' in factor:
                _validate_archived_action(
                    root, factor['prior_proof'], ticker, item['source_instrument_isin'],
                    {**factor, 'as_of': record['as_of']}, factor['kind'],
                    Fraction(factor['numerator'], factor['denominator']), now)
        _validate_sources(root, doc['sources'], 260, record['as_of'], bars=doc['bars'])
        from .positional_momentum import _bars
        _bars(doc['bars'], date.fromisoformat(record['as_of']), minimum=260)
        item.update(adjusted_prices_verified=True,
                    price_history_recovered_at=doc['captured_at'],
                    price_history_sha256=doc['history_sha256'],
                    price_history_provider='NSE',
                    _verified_adjusted_history=doc['bars'],
                    _verified_adjusted_ticker=ticker)
    return items


def _verified_history_with_mark_check(ticker, rows, as_of, evidence, *,
                                        provider=None):
    """Validate NSE recovery provenance and describe the latest provider mark."""
    if not isinstance(evidence, dict) or '_verified_adjusted_history' not in evidence:
        return rows, None
    if evidence.get('as_of') != as_of.isoformat() or evidence.get('_verified_adjusted_ticker') != ticker:
        raise EvidenceRecoveryError('PRICE_RECOVERY_AS_OF_MISMATCH')
    bars = evidence['_verified_adjusted_history']
    if not isinstance(bars, list) or len(bars) != 260 or _digest(bars) != evidence.get('price_history_sha256'):
        raise EvidenceRecoveryError('PRICE_RECOVERY_HISTORY_MISMATCH')
    # The recovered NSE history remains the calculation authority. Require a
    # same-session provider mark, but do not let a small close-methodology
    # difference replace otherwise hash-verified exchange candles.
    if (not isinstance(rows, (list, tuple)) or not rows or
            not isinstance(rows[-1], dict) or
            rows[-1].get('date') != as_of.isoformat()):
        raise EvidenceRecoveryError('PRICE_RECOVERY_PROVIDER_SESSION_MISMATCH')
    if provider is not None and provider not in ('UPSTOX', 'FYERS', 'NSE'):
        raise EvidenceRecoveryError('PRICE_RECOVERY_PROVIDER_UNVERIFIED')
    try:
        actual = Decimal(str(rows[-1]['close']))
        official = Decimal(str(bars[-1]['close']))
        official_low = Decimal(str(bars[-1]['low']))
        official_high = Decimal(str(bars[-1]['high']))
        if (not all(value.is_finite() for value in
                    (actual, official, official_low, official_high)) or
                actual <= 0 or official <= 0 or
                official_low <= 0 or official_high < official_low or
                not official_low <= official <= official_high):
            raise ValueError()
    except (KeyError, TypeError, ArithmeticError, ValueError):
        raise EvidenceRecoveryError('PRICE_RECOVERY_LATEST_MARK_INVALID') from None
    difference = abs(actual - official)
    tolerance = max(Decimal('.10'), official * Decimal('.002'))
    in_session_range = official_low <= actual <= official_high
    return [dict(row) for row in bars], {
        'provider': provider or 'UNSPECIFIED',
        'provider_close': str(actual),
        'nse_verified_close': str(official),
        'absolute_difference': str(difference),
        'difference_pct': str(difference / official * Decimal(100)),
        'allowed_difference': str(tolerance),
        'status': (
            'OUTSIDE_NSE_SESSION_RANGE' if not in_session_range else
            'MATCH' if difference <= tolerance else
            'WITHIN_NSE_SESSION_RANGE_DIFFERENCE'),
    }


def normalized_history(ticker, rows, as_of, evidence):
    """Strict recovered history view used by non-ORB consumers."""
    bars, mark_check = _verified_history_with_mark_check(
        ticker, rows, as_of, evidence)
    if mark_check is not None and mark_check['status'] != 'MATCH':
        raise EvidenceRecoveryError('PRICE_RECOVERY_LATEST_MARK_DISAGREES')
    return bars


def normalized_history_for_orb(ticker, rows, as_of, evidence, *, provider):
    """ORB-only NSE-authoritative history with an explicit provider mark audit.

    The recovered NSE candles are accepted only after the same provenance,
    hash, ticker, session and official-day-range checks as the strict view.
    The Upstox close difference is carried into the ORB candidate for review;
    positional consumers continue using normalized_history() and its
    original strict close-match requirement.
    """
    bars, mark_check = _verified_history_with_mark_check(
        ticker, rows, as_of, evidence, provider=provider)
    if (mark_check is not None and
            mark_check['status'] == 'OUTSIDE_NSE_SESSION_RANGE'):
        raise EvidenceRecoveryError('PRICE_RECOVERY_PROVIDER_MARK_OUTSIDE_NSE_RANGE')
    return bars, mark_check



def _validate_archived_action(root, reference, ticker, isin, event, kind, factor, now):
    """An earlier genuine dual-source proof can outlive a provider event window."""
    if not isinstance(reference, dict):
        raise EvidenceRecoveryError('ARCHIVED_ACTION_REFERENCE_INVALID')
    paths = []
    for key in ('proof_path', 'base_audit_path'):
        value = reference.get(key)
        if (not isinstance(value, str) or
                not value.startswith('trader/state/overnight/eligibility/') or
                Path(value).is_absolute() or '..' in Path(value).parts):
            raise EvidenceRecoveryError('ARCHIVED_ACTION_PATH_INVALID')
        paths.append(_safe(Path(root)/value))
    proof_path, base_path = paths
    proof = _read(proof_path);base = _read(base_path);raw = base_path.read_bytes()
    if (hashlib.sha256(proof_path.read_bytes()).hexdigest() != reference.get('proof_sha256')
            or proof.get('kind') != 'NSE_RAW_DUAL_SOURCE_PRICE_HISTORY'
            or proof.get('ticker') != ticker or proof.get('isin') != isin
            or base.get('stocks', {}).get(ticker, {}).get('source_instrument_isin') != isin
            or not event['ex_date'] <= proof.get('as_of', '') <= event['as_of']
            or not _valid_common(proof, base, raw, now)
            or proof.get('history_sha256') != _digest(proof.get('bars'))
            or not re.fullmatch('[0-9a-f]{64}', proof.get('upstox_sha256', ''))
            or not re.fullmatch('[0-9a-f]{64}', proof.get('nse_actions_sha256', ''))):
        raise EvidenceRecoveryError('ARCHIVED_ACTION_PROVENANCE_INVALID')
    matches = [a for a in proof.get('factors', [])
               if a.get('ex_date') == event['ex_date'] and a.get('kind') == kind
               and 'prior_proof' not in a]
    if (len(matches) != 1 or
            Fraction(matches[0]['numerator'], matches[0]['denominator']) != factor):
        raise EvidenceRecoveryError('ARCHIVED_ACTION_RATIO_DISAGREES')
    _validate_sources(root, proof['sources'], 260, proof['as_of'], bars=proof['bars'])
    from .positional_momentum import _bars
    _bars(proof['bars'], date.fromisoformat(proof['as_of']), minimum=260)
    return proof


def _archived_action(root, ticker, isin, event, kind, factor, now):
    folder = _safe(Path(root)/DEST)
    candidates = sorted(folder.rglob('price-'+ticker+'.json'), reverse=True)
    if len(candidates) > 600:
        raise EvidenceRecoveryError('ARCHIVED_ACTION_SEARCH_OVERSIZED')
    for path in candidates:
        doc = _read(path)
        if doc.get('as_of', '') > event['as_of']:
            continue
        bases = [Path(root)/'trader/state/overnight/eligibility'/(doc['as_of']+'.json')]
        bases += list((Path(root)/'trader/state/overnight/eligibility/membership').glob('*/'+doc['as_of']+'.json'))
        for base in bases:
            if not base.is_file() or base.is_symlink():
                continue
            if hashlib.sha256(base.read_bytes()).hexdigest() != doc.get('base_audit_sha256'):
                continue
            ref = {'proof_path': str(path.relative_to(root)),
                   'base_audit_path': str(base.relative_to(root)),
                   'proof_sha256': hashlib.sha256(path.read_bytes()).hexdigest()}
            try:
                _validate_archived_action(root, ref, ticker, isin, event, kind, factor, now)
                return ref
            except (ValueError, OSError, KeyError, TypeError):
                continue
    raise EvidenceRecoveryError('NSE_UPSTOX_CAPITAL_EVENT_SET_DISAGREES')

def adjusted_bars(ticker, raw_reports, nse, provider, first, as_of, *, isin, root=None, now=None):
    """Exact split/bonus factors independently agreed by NSE and Upstox.

    Rights, demergers, unknown actions and contradictory sources require
    independent valuation evidence. A buyback does not rescale every holder's
    shares, so its record date alone is not a candle adjustment event.
    """
    from .positional_upstox_actions import classify
    from .swing_corporate_adjust import multiplier, corroborated_upstox_ratio
    upstream = classify(provider, isin, first, as_of)
    events = [e for e in nse['stocks'][ticker] if first.isoformat() <= e['ex_date'] <= as_of.isoformat() and e['classification'] != 'NON_CAPITAL_EVENT' and e['purpose'].strip().casefold() not in ('buy back', 'buyback')]
    affected = upstream['events_requiring_rebuild']
    if any(not any(e['ex_date'] == a['ex_date'] for e in events) for a in affected):
        raise EvidenceRecoveryError('NSE_UPSTOX_CAPITAL_EVENT_SET_DISAGREES')
    factors = []
    for event in events:
        matches = [e for e in affected if e['ex_date'] == event['ex_date']]
        purpose = event['purpose'].casefold()
        if 'demerg' in purpose:
            raise EvidenceRecoveryError('DEMERGER_VERIFIED_PRICE_ADJUSTMENT_REQUIRED')
        if 'rights' in purpose:
            raise EvidenceRecoveryError('RIGHTS_VERIFIED_PRICE_ADJUSTMENT_REQUIRED')
        factor, kind = multiplier(event['purpose'])
        reference = None
        if len(matches) == 1:
            if matches[0]['name'].casefold() != kind.casefold():
                raise EvidenceRecoveryError('CAPITAL_EVENT_KIND_DISAGREES')
            corroborated_upstox_ratio(provider, matches[0], kind, factor)
        elif not matches and root is not None:
            reference = _archived_action(
                Path(root), ticker, isin, {**event, 'as_of': as_of.isoformat()},
                kind, factor, now or datetime.now(IST))
        else:
            raise EvidenceRecoveryError('NSE_UPSTOX_CAPITAL_EVENT_SET_DISAGREES')
        item = {'ex_date': event['ex_date'], 'numerator': factor.numerator,
                'denominator': factor.denominator, 'kind': kind}
        if reference is not None:
            item['prior_proof'] = reference
        factors.append(item)
    result = []
    for report in raw_reports:
        observed = report['stocks'].get(ticker)
        if observed is None:
            raise EvidenceRecoveryError('NSE_RAW_HISTORY_MISSING_SESSION')
        row = dict(observed['bar'])
        factor = Fraction(1)
        for action in factors:
            if row['date'] < action['ex_date']:
                factor *= Fraction(action['numerator'], action['denominator'])
        for key in ('open', 'high', 'low', 'close'):
            row[key] = float(Decimal(str(row[key])) * factor.denominator / factor.numerator)
        row['volume'] = float(Decimal(str(row['volume'])) * factor.numerator / factor.denominator)
        result.append(row)
    return result, factors


LISTING_URL = 'https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv'


def _collect_listings(members, as_of, *, opener=None):
    from .positional_nse_circuits import _fetch
    raw = _fetch(LISTING_URL, opener=opener)
    reader = csv.DictReader(io.StringIO(raw.decode('utf-8-sig')))
    if not reader.fieldnames or not {'SYMBOL', 'SERIES', 'ISIN NUMBER', 'DATE OF LISTING'} <= {k.strip() for k in reader.fieldnames}:
        raise EvidenceRecoveryError('NSE_LISTING_SOURCE_SCHEMA_INVALID')
    found = {}
    for record in reader:
        row = {k.strip(): v.strip() for k, v in record.items() if k is not None and v is not None}
        ticker = row.get('SYMBOL', '') + '.NS'
        if ticker not in members or row.get('SERIES') != 'EQ':
            continue
        if ticker in found or row.get('ISIN NUMBER') != members[ticker]:
            raise EvidenceRecoveryError('NSE_LISTING_ISIN_OR_SYMBOL_MISMATCH')
        day = datetime.strptime(row['DATE OF LISTING'], '%d-%b-%Y').date()
        if day <= as_of:
            found[ticker] = day.isoformat()
    return {'source_url': LISTING_URL, 'sha256': hashlib.sha256(raw).hexdigest(),
            'listing_dates': found}


def recover(root, as_of, *, manager, token, now, opener=None, capture_clock=None, members=None):
    """Retryable source collection. Never creates a paper order or edits a ledger."""
    from .positional_upstox_actions import _download
    from .positional_nse_actions import collect as nse_collect
    from .positional_momentum import _bars
    actual_clock = capture_clock or (lambda: datetime.now(IST))
    def captured():
        return max(now, actual_clock().astimezone(IST))
    root = Path(root)
    base_path = audit_path(root, as_of, members)
    record = _read(base_path)
    if record.get('audit_method') != 'AUTOMATED_NSE_REG1_BHAVCOPY_BANDS_UPSTOX_ACTIONS':
        return {'status': 'EXTERNAL_AUDIT_NOT_AUTOMATICALLY_REWRITTEN'}
    raw = base_path.read_bytes()
    folder = _safe(recovery_folder(root, DEST, as_of, record))
    wanted = {t: row for t, row in record['stocks'].items() if row.get('adjusted_prices_verified') is not True and not (folder / ('price-' + t + '.json')).exists()}
    # Cache retryable failures outside the immutable evidence/revision path.
    progress = root / 'trader/state/overnight' / ('source-recovery-' + as_of.isoformat() + ('-' + record['universe_sha256'] if record.get('membership_revision') is True else '') + '-latest.json')
    if progress.is_file():
        last = _read(progress)
        if last.get('schema') == 4 and now < datetime.fromisoformat(last['retry_after']):
            return last
    if not token:
        raise EvidenceRecoveryError('READ_ONLY_UPSTOX_CREDENTIAL_REQUIRED')
    index = manager.fetch_daily_history('^NIFTY500', as_of)
    if index.get('provider') != 'UPSTOX':
        raise EvidenceRecoveryError('SOURCE_RECOVERY_NIFTY500_DATES_UNVERIFIED')
    series = _bars(index['bars'], as_of, minimum=260, require_volume=False)[-260:]
    days = [bar['date'] for bar in series]
    raw_reports = reports.history(root, days, now=now, opener=opener, members=record['stocks'])
    listing_status = 'PRESENT'
    listing_path = folder / 'listings.json'
    if not listing_path.exists():
        try:
            listed = _collect_listings({t:r['source_instrument_isin'] for t,r in record['stocks'].items()},as_of,opener=opener)
            _publish(listing_path,{**_common(record,raw,captured()),'kind':'NSE_CURRENT_LISTING_DATES',**listed})
        except (ValueError,OSError,KeyError,TypeError):
            listing_status = 'NSE_LISTING_DATES_UNVERIFIED'
    listings = _read(listing_path)['listing_dates'] if listing_path.exists() else {}
    from .positional_nse_security_history import resolve
    circuit_reports = resolve(root,raw_reports[-126:],
        {t:r['source_instrument_isin'] for t,r in record['stocks'].items()},
        listings,now=now,opener=opener)
    circuit = reports.circuit_counts(circuit_reports, record['stocks'])
    def sources(items):
        return [{k:r[k] for k in ('as_of','source_url','sha256','security_source','security_previous_source') if k in r} for r in items]
    circuit_identity = _digest({'stocks': circuit, 'sources': sources(circuit_reports)})
    _publish(folder / ('circuits-identity-' + circuit_identity + '.json'), {**_common(record, raw, captured()),
             'kind': 'NSE_REPORTED_LIMIT_HITS_IDENTITY', 'sources': sources(circuit_reports), 'stocks': circuit})
    nse = nse_collect(days[0], as_of + timedelta(days=3), list(record['stocks']), opener=opener) if wanted else None
    failed, recovered = {}, []
    for ticker, item in sorted(wanted.items()):
        try:
            provider = _download(item['source_instrument_isin'], token, opener=opener)
            bars, factors = adjusted_bars(ticker, raw_reports, nse, provider, days[0], as_of, isin=item['source_instrument_isin'], root=root, now=captured())
            _bars(bars, as_of, minimum=260)
            _publish(folder / ('price-' + ticker + '.json'), {
                **_common(record, raw, captured()), 'kind': 'NSE_RAW_DUAL_SOURCE_PRICE_HISTORY',
                'ticker': ticker, 'isin': item['source_instrument_isin'],
                'nse_actions_sha256': nse['sha256'],
                'upstox_sha256': _digest(provider), 'sources': sources(raw_reports),
                'factors': factors, 'bars': bars, 'history_sha256': _digest(bars)})
            recovered.append(ticker)
        except (ValueError, OSError, KeyError, TypeError) as exc:
            message = str(exc)
            failed[ticker] = message if re.fullmatch('[A-Z][A-Z0-9_]{2,120}', message) else type(exc).__name__
    finished = captured()
    result = {'schema': 4, 'status': 'SOURCE_RECOVERY_CHECKED', 'as_of': as_of.isoformat(),
              'captured_at': finished.isoformat(), 'retry_after': (finished + timedelta(hours=6)).isoformat(),
              'listing_dates': listing_status,
              'price_recovered': recovered, 'price_blockers': failed,
              'circuit_verified': sum(v['circuit_history_verified'] for v in circuit.values()),
              'circuit_unknown': [t for t, v in circuit.items() if not v['circuit_history_verified']],
              'circuit_gap_details': {
                  t: {'status': ('INSUFFICIENT_POST_LISTING_CIRCUIT_HISTORY'
                                 if listings.get(t) and days[-126].isoformat() < listings[t]
                                 else 'DATED_CIRCUIT_SOURCE_UNVERIFIED'),
                      'listing_date': listings.get(t),
                      'required_sessions': 126,
                      'unknown_sessions': [row['as_of'] for row in circuit_reports
                                           if row['stocks'].get(t) is None]}
                  for t, proof in circuit.items()
                  if not proof['circuit_history_verified']},
              'paper_only': True, 'orders_possible': False}
    from .overnight_universe import _save
    _safe(progress)
    _save(progress, result)
    return result
