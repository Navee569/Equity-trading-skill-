"""Durable, paper-only overnight threshold crossing journal (F02).

Stream events may flag an INTENT, but NEVER supply a fill price or depth.
This module contains no broker/trading API calls or executable order logic.
"""
from __future__ import annotations

from datetime import datetime, timedelta
import hashlib
import json
import math
import os
from pathlib import Path
from threading import Lock

from .paper_lifecycle import _state_lock

from .core import IST

MAX_EVENT_BYTES = 8_000_000
MAX_REPLAY_AGE = timedelta(hours=8)
MAX_QUOTE_AGE = timedelta(seconds=30)
_LOCK = Lock()
_PEAKS = {}  # (state root, strategy, signal, entry) prevents cross-project leaks
_RECORDED = set()  # contains normalized journal-path identifiers for deduplication
_LOADED_DAYS = {}  # journal-path -> (file size, mtime_ns) last read under file lock
TRAILING_PCT = 8  # same protective percentage as swing_protection monitor


class JournalError(ValueError):
    pass


def _event_path(state_dir, day):
    return Path(state_dir) / ('overnight-trigger-' + day.isoformat() + '.jsonl')


def _instant(text):
    value = datetime.fromisoformat(text)
    if value.tzinfo is None:
        raise JournalError('quote time must be timezone aware')
    return value.astimezone(IST)


def _read_ledger(state_dir, strategy):
    path = Path(state_dir) / 'overnight' / strategy / 'ledger.json'
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 5_000_000:
        return None
    try:
        doc = json.loads(path.read_text(encoding='utf-8'))
        if (doc.get('portfolio_id') != 'overnight-' + strategy or
                doc.get('overnight_strategy') != strategy or
                doc.get('mode') != 'PAPER_ONLY' or
                doc.get('orders_possible') is not False or
                doc.get('account_kind') != 'OVERNIGHT_PAPER'):
            return None
        return doc
    except (OSError, TypeError, ValueError, UnicodeError):
        return None


def _event_for(position, strategy, quote, received, state_dir):
    if not isinstance(position, dict) or position.get('ticker') != quote['ticker']:
        return None
    if _instant(position['opened_at']) > _instant(quote['time']):
        return None
    key = (str(Path(state_dir).resolve()), strategy, position['signal_id'],
           position['opened_at'])
    prior_high = float(position['high_water_inr'])
    running_high = max(prior_high, _PEAKS.get(key, prior_high), float(quote['price']))
    _PEAKS[key] = running_high
    stop = max(float(position['stop_inr']),
               float(position.get('trailing_stop_inr', position['stop_inr'])),
               round(running_high * (1 - TRAILING_PCT / 100), 2))
    bid = float(quote['bid'])
    if bid <= stop:
        reason = 'STOP_OR_TRAIL'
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
    return {
        'id': event_id, 'strategy': strategy, 'ticker': quote['ticker'],
        'signal_id': signal, 'opened_at': position['opened_at'],
        'reason': reason, 'provider': quote['provider'],
        'source_quote_at': quote['time'], 'received_at': received.isoformat(),
        'observed_bid': bid, 'observed_high_water': running_high,
        'trigger_level': (stop if reason == 'STOP_OR_TRAIL' else
                          float(position['target_inr']) if reason == 'TARGET' else
                          float(position['t1_inr'])),
        'orders_possible': False,
        'evidence_kind': 'TRIGGER_ONLY_NOT_EXECUTABLE',
    }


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
    for strategy in ('swing', 'positional'):
        ledger = _read_ledger(state_dir, strategy)
        if not ledger:
            continue
        for position in ledger.get('positions', ()):
            try:
                event = _event_for(position, strategy, quote, received, state_dir)
            except (ValueError, TypeError, KeyError, OverflowError):
                continue
            if event is not None:
                events.append(event)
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
    with _LOCK, _state_lock(journal):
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
    results = {}
    with journal.open('rb') as file:
        for line in file:
            if len(line) > 10_000:
                raise JournalError('oversized journal record')
            try:
                row = json.loads(line)
                source = _instant(row['source_quote_at'])
                received = _instant(row['received_at'])
                if (row['strategy'] != strategy or
                        row['ticker'] != position['ticker'] or
                        row['signal_id'] != position['signal_id'] or
                        row['opened_at'] != position['opened_at'] or
                        row['orders_possible'] is not False or
                        row['evidence_kind'] != 'TRIGGER_ONLY_NOT_EXECUTABLE' or
                        row['provider'] not in ('UPSTOX', 'FYERS') or
                        row['reason'] not in ('STOP_OR_TRAIL', 'TARGET', 'TARGET_T1') or
                        source < _instant(position['opened_at']) or
                        not timedelta(0) <= received - source <= MAX_QUOTE_AGE or
                        not timedelta(0) <= now - received <= MAX_REPLAY_AGE):
                    continue
                results[row['id']] = row
            except (ValueError, TypeError, KeyError, OverflowError) as exc:
                raise JournalError('malformed trigger journal; operator review required') from exc
    return sorted(results.values(), key=lambda row: row['source_quote_at'])
