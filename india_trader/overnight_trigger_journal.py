"""Durable, paper-only overnight threshold crossing journal (F02).

Stream events may flag an INTENT, but NEVER supply a fill price or depth.
This module contains no broker/trading API calls or executable order logic.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from contextlib import contextmanager, ExitStack
import errno
import time
import hashlib
import json
import math
import os
import stat
from pathlib import Path
from threading import Lock

from .paper_lifecycle import _state_lock, LifecycleError

from .core import IST

MAX_EVENT_BYTES = 8_000_000
MAX_REPLAY_AGE = timedelta(hours=8)
MAX_QUOTE_AGE = timedelta(seconds=30)
_LOCK = Lock()
PEAK_STATE_BYTES = 256_000
MAX_PEAK_ITEMS = 500  # bounded per repository, independent of process restarts
_RECORDED = set()  # contains normalized journal-path identifiers for deduplication
_LOADED_DAYS = {}  # journal-path -> (file size, mtime_ns) last read under file lock
TRAILING_PCT = 8  # same protective percentage as swing_protection monitor


class JournalError(ValueError):
    pass


@contextmanager
def _journal_lock(path):
    """Retry short shared journal/peak contention, never a financial cycle.

    Streams and both protection monitors share these files. The financial
    ledger lock intentionally stays nonblocking; these tiny source updates
    can wait briefly for each other without inventing a missing crossing.
    """
    deadline = time.monotonic() + 0.5
    delay = 0.01
    with ExitStack() as stack:
        while True:
            try:
                stack.enter_context(_state_lock(path))
                break
            except LifecycleError as exc:
                cause = exc.__cause__
                if not isinstance(cause, OSError) or cause.errno not in (errno.EACCES, errno.EAGAIN):
                    raise
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise JournalError('durable journal state lock busy') from exc
                time.sleep(min(delay, remaining))
                delay = min(0.08, delay * 2)
        yield


def _event_path(state_dir, day):
    return Path(state_dir) / ('overnight-trigger-' + day.isoformat() + '.jsonl')


def _instant(text):
    value = datetime.fromisoformat(text)
    if value.tzinfo is None:
        raise JournalError('quote time must be timezone aware')
    return value.astimezone(IST)


def _source_document(path, limit):
    # One open handle avoids exists/is_file/stat races with atomic replacement
    # on the Windows-backed volume. Bound reads and reject non-regular files.
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    descriptor = os.open(path, flags)
    with os.fdopen(descriptor, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            raise ValueError('source is not a bounded regular JSON file')
        raw = handle.read(limit + 1)
        if len(raw) > limit:
            raise ValueError('source JSON exceeds size limit')
    return json.loads(raw)


def _read_ledger_once(state_dir, strategy):
    path = Path(state_dir) / 'overnight' / strategy / 'ledger.json'
    # An absent ledger means no initialized portfolio. A present damaged
    # ledger must NOT silently masquerade as a portfolio without holdings.
    if path.is_symlink():
        raise JournalError('overnight ledger path is a symlink')
    try:
        doc = _source_document(path, 5_000_000)
    except FileNotFoundError:
        return None
    except (OSError, TypeError, ValueError, UnicodeError) as exc:
        raise JournalError('overnight ledger cannot be read') from exc
    if (not isinstance(doc, dict) or
            doc.get('portfolio_id') != 'overnight-' + strategy or
            doc.get('overnight_strategy') != strategy or
            doc.get('mode') != 'PAPER_ONLY' or
            doc.get('orders_possible') is not False or
            doc.get('account_kind') != 'OVERNIGHT_PAPER' or
            not isinstance(doc.get('positions'), list) or
            any(not isinstance(p, dict) or
                not isinstance(p.get('ticker'), str) or not p['ticker']
                for p in doc['positions'])):
        raise JournalError('overnight ledger identity or positions invalid')
    return doc


def _coherent_read(reader, *args):
    # Atomic replacement on the Windows bind mount can briefly expose an
    # unreadable or incomplete old handle. Re-read, but never accept malformed
    # state or ignore a persistent failure/identity mismatch.
    for attempt in range(3):
        try:
            return reader(*args)
        except (JournalError, OSError) as exc:
            cause = exc if isinstance(exc, OSError) else exc.__cause__
            if attempt == 2 or not isinstance(cause, (OSError, json.JSONDecodeError, UnicodeError)):
                raise
            time.sleep((0.01, 0.03)[attempt])


def _read_ledger(state_dir, strategy):
    return _coherent_read(_read_ledger_once, state_dir, strategy)


def _peak_file(state_dir):
    return Path(state_dir) / 'overnight-stream-peaks.json'


def _peak_id(strategy, position):
    """A position incarnation, not its ticker, owns a recorded high."""
    return hashlib.sha256(json.dumps([
        strategy, position['ticker'], position['signal_id'], position['opened_at']
    ], separators=(',', ':')).encode()).hexdigest()


def _read_peaks_once(path):
    if path.is_symlink():
        raise JournalError('durable trailing peak path is a symlink')
    try:
        try:
            doc = _source_document(path, PEAK_STATE_BYTES)
        except FileNotFoundError:
            return {'version': 1, 'positions': {}}
        if (not isinstance(doc, dict) or doc.get('version') != 1 or
                not isinstance(doc.get('positions'), dict) or
                len(doc['positions']) > MAX_PEAK_ITEMS):
            raise ValueError('invalid trailing peaks')
        return doc
    except (OSError, ValueError, TypeError, UnicodeError) as exc:
        raise JournalError('unverifiable durable trailing peaks') from exc


def _read_peaks(path):
    return _coherent_read(_read_peaks_once, path)


def _write_peaks(path, doc):
    """Atomically persist higher observed prices before interpreting a breach."""
    if path.is_symlink():
        raise JournalError('durable trailing peak path is a symlink')
    raw = (json.dumps(doc, allow_nan=False, sort_keys=True) + '\n').encode()
    if len(raw) > PEAK_STATE_BYTES:
        raise JournalError('durable trailing peak capacity exceeded')
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + '.' + os.urandom(8).hex() + '.tmp')
    try:
        with temp.open('xb') as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        if path.is_symlink():
            raise JournalError('durable trailing peak path replaced by symlink')
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def _usable_peak_at(row, strategy, position, base):
    """Validate one position's peak; distinguish a redundant old baseline.

    Older writers could persist the entry high against a quote received after
    the fill whose source time was just before opened_at. Such a row contains
    no additional high-water evidence when it is <= the authoritative ledger
    high. Ignore that redundant baseline, but never accept a pre-entry higher
    price, an identity mismatch, or a malformed time as a valid stream peak.
    """
    if (not isinstance(row, dict) or row.get('strategy') != strategy or
            row.get('ticker') != position['ticker'] or
            row.get('signal_id') != position['signal_id'] or
            row.get('opened_at') != position['opened_at'] or
            type(row.get('high_water')) not in (int, float) or
            not math.isfinite(row['high_water']) or row['high_water'] <= 0):
        raise JournalError('durable trailing peak identity mismatch')
    try:
        peak_at = _instant(row['source_quote_at'])
        opened = _instant(position['opened_at'])
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        raise JournalError('invalid durable trailing peak timestamp') from exc
    if peak_at < opened:
        if row['high_water'] <= base:
            return None
        raise JournalError('durable trailing peak predates position')
    return peak_at


def persisted_high_water(state_dir, strategy, position, quote_at=None):
    """Recover a persisted stream high after restart, without future lookahead."""
    if strategy not in ('swing', 'positional'):
        raise JournalError('unsupported peak portfolio')
    base = float(position['high_water_inr'])
    if not math.isfinite(base) or base <= 0:
        raise JournalError('invalid position high')
    path = _peak_file(state_dir)
    with _journal_lock(path):
        doc = _read_peaks(path)
    row = doc['positions'].get(_peak_id(strategy, position))
    if row is None:
        return base
    peak_at = _usable_peak_at(row, strategy, position, base)
    if peak_at is None:
        # Read-only compatibility for the old entry-baseline artifact. A later
        # valid stream quote replaces it even if the price makes no new high.
        return base
    if quote_at is not None:
        at = _instant(quote_at.isoformat() if isinstance(quote_at, datetime) else quote_at)
        if peak_at > at:
            return base
    return max(base, float(row['high_water']))


def _event_for(position, strategy, quote, received, running_high):
    from .strategy_contracts import CANDIDATES
    if (strategy == "positional" and
            position.get("strategy_version") == CANDIDATES["positional"]):
        return None  # no ordinary live positional exit
    if not isinstance(position, dict) or position.get('ticker') != quote['ticker']:
        return None
    if _instant(position['opened_at']) > _instant(quote['time']):
        return None
    prior_high = float(position['high_water_inr'])
    if not math.isfinite(running_high) or running_high < prior_high:
        raise JournalError('invalid recovered trailing high')
    donchian = (strategy == 'swing' and
                position.get('strategy_version') == CANDIDATES['swing'])
    stop = (float(position['catastrophe_stop_inr']) if donchian else
            max(float(position['stop_inr']),
                float(position.get('trailing_stop_inr', position['stop_inr'])),
                round(running_high * (1 - TRAILING_PCT / 100), 2)))
    from .strategy_contracts import PARTICIPATION
    if position.get('strategy_version') == PARTICIPATION:
        stop = max(float(position['stop_inr']), float(position.get('trailing_stop_inr',position['stop_inr'])))
    bid = float(quote['bid'])
    if bid <= stop:
        reason = 'SWING_CATASTROPHE' if donchian else 'STOP_OR_TRAIL'
    elif donchian:
        return None  # no intraday normal stop, target or T1
    elif strategy == 'swing' and position.get('target_inr') is not None and (
            bid >= float(position['target_inr'])):
        reason = 'TARGET'
    elif (strategy == 'swing' and position.get('t1_inr') is not None and
          bid >= float(position['t1_inr']) and
          position.get('t1_plan_quantity', 0) > position.get('t1_filled_quantity', 0)):
        reason = 'TARGET_T1'
    else:
        return None
    signal = position['signal_id']
    # One id per source event (crossed price, timestamp, strategy and position).
    payload = [strategy, quote['ticker'], signal, position['opened_at'],
               reason, quote['provider'], quote['time'], bid]
    event_id = hashlib.sha256(json.dumps(payload, separators=(',', ':')).encode()).hexdigest()
    event = {
        'id': event_id, 'strategy': strategy, 'ticker': quote['ticker'],
        'signal_id': signal, 'opened_at': position['opened_at'],
        'reason': reason, 'provider': quote['provider'],
        'source_quote_at': quote['time'], 'received_at': received.isoformat(),
        'observed_bid': bid, 'observed_high_water': running_high,
        'trigger_level': (stop if reason in ('STOP_OR_TRAIL', 'SWING_CATASTROPHE') else
                          float(position['target_inr']) if reason == 'TARGET' else
                          float(position['t1_inr'])),
        'orders_possible': False,
        'evidence_kind': 'TRIGGER_ONLY_NOT_EXECUTABLE',
    }
    from .strategy_contracts import stamp
    stamp(event, strategy, source=position)
    return event


def capture_crossings(state_dir, quote, received):
    """Called for EVERY stream quote; durable append only on actual crossings.

    A full journal raises JournalError rather than dropping events silently.
    A cross is never an order fill and does not carry executable liquidity.
    """
    if not isinstance(received, datetime) or received.tzinfo is None:
        raise JournalError('invalid stream receipt clock')
    received = received.astimezone(IST)
    try:
        tick = _instant(quote['time'])
        bid, ask, price = (float(quote[k]) for k in ('bid', 'ask', 'price'))
        if (quote['provider'] not in ('UPSTOX', 'FYERS') or
                received.date() != tick.date() or
                not timedelta(0) <= received - tick <= MAX_QUOTE_AGE or
                not all(math.isfinite(n) and n > 0 for n in (bid, ask, price)) or
                bid > ask or abs(price / ((bid + ask) / 2) - 1) > .02):
            raise JournalError('stream crossing source not trusted')
    except (KeyError, ValueError, TypeError, OverflowError) as exc:
        raise JournalError('invalid streaming evidence') from exc
    events = []
    # The previous RAM-only peak cache lost high-water evidence on restart.
    # Keep one bounded durable snapshot for both isolated strategy ledgers.
    peak_path = _peak_file(state_dir)
    with _journal_lock(peak_path):
        peaks = _read_peaks(peak_path)
        stored = peaks['positions']
        changed = False
        for strategy in ('swing', 'positional'):
            ledger = _read_ledger(state_dir, strategy)
            if not ledger:
                continue
            for position in ledger.get('positions', ()):
                try:
                    if position.get('ticker') != quote['ticker']:
                        continue
                    # Source time, not receipt time, determines ownership by
                    # this position. Check BEFORE creating or changing a peak.
                    stamp = _instant(quote['time'])
                    if stamp < _instant(position['opened_at']):
                        continue
                    base = float(position['high_water_inr'])
                    if not math.isfinite(base) or base <= 0:
                        raise JournalError('invalid position high')
                    identity = _peak_id(strategy, position)
                    prior = stored.get(identity)
                    if prior is not None:
                        prior_at = _usable_peak_at(prior, strategy, position, base)
                        if prior_at is None:
                            # Replace only the redundant legacy baseline with
                            # this genuine post-entry observation, even below
                            # the entry price. Never backdate or invent a tick.
                            prior = None
                        elif stamp < prior_at:
                            continue  # no out-of-order trigger or future peak
                    high = max(base,
                               float(prior['high_water']) if prior else 0.0,
                               float(quote['price']))
                    if not math.isfinite(high) or high <= 0:
                        raise JournalError('invalid observed high')
                    if prior is None or high > prior['high_water']:
                        stored[identity] = {
                            'strategy': strategy, 'ticker': position['ticker'],
                            'signal_id': position['signal_id'],
                            'opened_at': position['opened_at'],
                            'source_quote_at': quote['time'], 'high_water': high,
                        }
                        from .strategy_contracts import stamp
                        stamp(stored[identity], strategy, source=position)
                        changed = True
                    event = _event_for(position, strategy, quote, received, high)
                    if event is not None:
                        events.append(event)
                except (ValueError, TypeError, KeyError, OverflowError) as exc:
                    raise JournalError('position peak evidence unavailable') from exc
            active_ids = {_peak_id(strategy, x) for x in ledger.get('positions', ())
                          if isinstance(x, dict)}
            for key, value in list(stored.items()):
                if (isinstance(value, dict) and value.get('strategy') == strategy
                        and key not in active_ids):
                    del stored[key]
                    changed = True
        if len(stored) > MAX_PEAK_ITEMS:
            raise JournalError('durable peak capacity exceeded')
        if changed:
            _write_peaks(peak_path, peaks)
    if not events:
        return 0
    # One first-crossing event per position/reason/session, per project root.
    # A cross-process file lock prevents two bridge instances appending the
    # same observation after a restart or a supervisor handoff.
    day = received.date().isoformat()
    journal = _event_path(state_dir, received.date())
    journal.parent.mkdir(parents=True, exist_ok=True)
    if journal.is_symlink():
        raise JournalError('journal path is a symlink')
    origin = str(journal.resolve())
    candidates = [(event, (origin, day, event['strategy'], event['signal_id'],
                            event['opened_at'], event['reason'])) for event in events]
    with _LOCK, _journal_lock(journal):
        if journal.is_symlink():
            raise JournalError('journal path was replaced with a symlink')
        if journal.exists() and journal.stat().st_size > MAX_EVENT_BYTES:
            raise JournalError('journal capacity reached')
        size = journal.stat().st_size if journal.exists() else 0
        mtime = journal.stat().st_mtime_ns if journal.exists() else 0
        if _LOADED_DAYS.get(origin) != (size, mtime):
            if journal.exists():
                with journal.open('rb') as file:
                    for line in file:
                        if len(line) > 10_000:
                            raise JournalError('oversized persisted crossing')
                        try:
                            old = json.loads(line)
                            if old.get('strategy') not in ('swing', 'positional'):
                                raise ValueError('invalid strategy in journal')
                            _RECORDED.add((origin, day, old['strategy'], old['signal_id'],
                                           old['opened_at'], old['reason']))
                        except (ValueError, TypeError, KeyError, AttributeError) as exc:
                            raise JournalError('corrupt persisted journal') from exc
            _LOADED_DAYS[origin] = (size, mtime)
        candidates = [(event, key) for event, key in candidates if key not in _RECORDED]
        if not candidates:
            return 0
        data = ''.join(json.dumps(event, sort_keys=True, allow_nan=False) + '\n'
                       for event, _ in candidates).encode()
        if len(data) > 20_000:
            raise JournalError('journal event batch is oversized')
        if size + len(data) > MAX_EVENT_BYTES:
            raise JournalError('journal capacity reached; do not silently drop crossings')
        with journal.open('ab') as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        _RECORDED.update(key for _, key in candidates)
        _LOADED_DAYS[origin] = (journal.stat().st_size,
                                journal.stat().st_mtime_ns)
        if len(_RECORDED) > 2000:
            _RECORDED.intersection_update({key for key in _RECORDED if key[1] == day})
    return len(candidates)


def pending_crossings(state_dir, strategy, position, now):
    """Replay same-day source triggers for a still-held signal after restart.

    Do not replay a prior day's crossing into a new trading session; any
    unresolved SELL intent is persisted separately in the portfolio ledger.
    """
    if strategy not in ('swing', 'positional') or now.tzinfo is None:
        raise JournalError('invalid journal replay request')
    journal = _event_path(state_dir, now.astimezone(IST).date())
    if not journal.exists():
        return []
    if journal.is_symlink() or journal.stat().st_size > MAX_EVENT_BYTES:
        raise JournalError('journal unavailable or overflowed')
    from .strategy_contracts import stamp
    stamp(position, strategy)
    results = {}
    with journal.open('rb') as file:
        for line in file:
            if len(line) > 10_000:
                raise JournalError('oversized journal record')
            try:
                row = json.loads(line)
                stamp(row, strategy)
                if row["strategy_version"] != position["strategy_version"]:
                    continue  # a legacy trigger cannot exit a new-profile holding
                source = _instant(row['source_quote_at'])
                received = _instant(row['received_at'])
                if (row['strategy'] != strategy or
                        row['ticker'] != position['ticker'] or
                        row['signal_id'] != position['signal_id'] or
                        row['opened_at'] != position['opened_at'] or
                        row['orders_possible'] is not False or
                        row['evidence_kind'] != 'TRIGGER_ONLY_NOT_EXECUTABLE' or
                        row['provider'] not in ('UPSTOX', 'FYERS') or
                        row['reason'] not in ('STOP_OR_TRAIL', 'TARGET', 'TARGET_T1',
                                              'SWING_CATASTROPHE') or
                        source < _instant(position['opened_at']) or
                        not timedelta(0) <= received - source <= MAX_QUOTE_AGE or
                        not timedelta(0) <= now - received <= MAX_REPLAY_AGE):
                    continue
                results[row['id']] = row
            except (ValueError, TypeError, KeyError, OverflowError) as exc:
                raise JournalError('malformed trigger journal; operator review required') from exc
    return sorted(results.values(), key=lambda row: row['source_quote_at'])
