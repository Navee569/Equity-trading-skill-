"""Overnight observation hours; never grants paper execution permission."""
from datetime import time, timedelta
from pathlib import Path

def monitoring_window(root, clock, execution_bounds):
    """Use published cash hours for observation beyond conservative CTS.

    The session watcher's authenticated execution window remains authoritative
    for every fill. A published window only establishes when monitoring is
    expected; it cannot authorize a BUY, SELL fill, or an auction transaction.
    """
    from .market_session_runtime import STATE, _read, _stamp
    record = _read(Path(root) / STATE)
    if not record or record.get('date') != clock.date().isoformat() or (
            record.get('paper_only') is not True or
            record.get('orders_possible') is not False):
        return execution_bounds
    window = record.get('continuous_window')
    if not isinstance(window, dict) or window.get('date') != str(clock.date()) or (
            window.get('kind') not in ('NORMAL', 'SPECIAL') or
            not window.get('source')):
        return execution_bounds
    try:
        start = _stamp(window['start_at'])
        continuous_end = _stamp(window['end_at'])
        end = _stamp(window['published_end_at'])
        if (start.date() != clock.date() or continuous_end.date() != clock.date()
                or end.date() != clock.date() or not start < continuous_end <= end
                or end-start > timedelta(hours=12)):
            return execution_bounds
        if window['kind'] == 'NORMAL' and (
                start.time() != time(9, 15) or end.time() != time(15, 30)):
            return execution_bounds
        if execution_bounds and start.time() != execution_bounds[0]:
            return execution_bounds
        return start.time(), end.time()
    except (ValueError, KeyError, TypeError, OverflowError):
        return execution_bounds
