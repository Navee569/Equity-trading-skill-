"""Read-only month-end data adapter for POS_MOMENTUM.

Source requirements are deliberately explicit and fail closed. The existing
Clenow adapter remains available to positions opened under its own profile.
"""
from __future__ import annotations
from datetime import datetime
from pathlib import Path

from .core import IST
from .market_data_manager import MarketDataManager
from .positional_eligibility import load as load_eligibility
from .positional_momentum import MomentumError, report as momentum_report
from .market_scanner import trading_day
from .strategy_contracts import CANDIDATES


def is_month_end(day, *, root=".", now=None):
    """Completed NSE trading session immediately preceding the next month."""
    from datetime import timedelta
    cursor = day + timedelta(days=1)
    while cursor.month == day.month:
        valid, _ = trading_day(cursor, now=now, root=root)
        if valid:
            return False
        cursor += timedelta(days=1)
    return True


def screen(symbols, *, root, now, as_of, paper_snapshot,
           manager=None, history_fetcher=None):
    clock = now.astimezone(IST)
    if clock.time().hour < 17:
        raise MomentumError("MONTHLY_SCAN_REQUIRES_FINAL_EOD")
    if not is_month_end(as_of, root=root, now=clock):
        return {"status": "WAIT_MONTH_END", "as_of": as_of.isoformat(),
                "strategy": "POS_MOMENTUM", "orders_possible": False,
                "entry_ready": False, "paper_only": True}
    if not isinstance(paper_snapshot, dict) or (
            paper_snapshot.get("active_strategy_version") != CANDIDATES["positional"]):
        raise MomentumError("POS_MOMENTUM_NOT_ACTIVE")
    if not symbols or not isinstance(symbols, (tuple, list)):
        raise MomentumError("NIFTY500_CONSTITUENTS_REQUIRED")
    feeder = manager if manager is not None else MarketDataManager(now=clock)
    fetch = history_fetcher if history_fetcher is not None else feeder.fetch_daily_history
    flags = load_eligibility(root, as_of, symbols, now=clock)
    index_doc = fetch("^NIFTY500", as_of)
    if not isinstance(index_doc, dict) or index_doc.get("provider") != "UPSTOX":
        raise MomentumError("NIFTY500_BENCHMARK_SOURCE_UNVERIFIED")
    index_bars = index_doc["bars"]
    histories = {}
    missing = {}
    for ticker in symbols:
        try:
            doc = fetch(ticker, as_of)
            if (not isinstance(doc, dict) or
                    doc.get("provider") not in ("UPSTOX", "FYERS", "NSE")):
                raise MomentumError("NONBROKER_DAILY_HISTORY_UNVERIFIED")
            histories[ticker] = doc["bars"]
        except (KeyError, TypeError, ValueError, OSError, IndexError) as exc:
            missing[ticker] = type(exc).__name__
    # No guessed/mixed source days. An incomplete symbol cannot be allowed as
    # a new entry, but its missing data remains visible in the rejection funnel.
    # The scoring stage labels incomplete stocks as excluded.
    for ticker in symbols:
        if ticker not in histories:
            flags.pop(ticker, None)
    # Every constituent must have a dated eligibility record, including
    # those deliberately excluded by surveillance. Otherwise the survivor
    # set could be scored as though excluded stocks never existed.
    missing_eligibility = sorted(set(symbols) - set(flags))
    original = paper_snapshot.get("position_records")
    if not isinstance(original, list):
        raise MomentumError("VERSIONED_POSITIONS_SNAPSHOT_REQUIRED")
    positions = []
    for position in original:
        name = position["ticker"]
        if name not in histories:
            doc = fetch(name, as_of)
            if (not isinstance(doc, dict) or
                    doc.get("provider") not in ("UPSTOX", "FYERS", "NSE")):
                raise MomentumError("HELD_MARK_PROVIDER_UNVERIFIED")
            histories[name] = doc["bars"]
        close = histories[name][-1]
        if close["date"] != as_of.isoformat():
            raise MomentumError("HELD_POSITION_MARK_NOT_AS_OF")
        sector = position.get("sector") or (flags.get(name) or {}).get("sector")
        if not isinstance(sector, str) or len(sector) < 2:
            raise MomentumError("HELD_SECTOR_UNVERIFIED")
        positions.append({**position, "sector": sector,
                          "verified_close": float(close["close"])})
    result = momentum_report(as_of, symbols, histories, index_bars, flags,
                             positions, paper_snapshot["cash"], clock,
                             reserved_cash=paper_snapshot.get("reserved_cash", 0))
    result["missing_history"] = missing
    result["verified_history_count"] = len(histories) - len(
        [name for name in histories if name not in symbols])
    invalid_members = set(missing) | set(missing_eligibility)
    result["missing_eligibility"] = missing_eligibility
    result["universe_coverage"] = {
        "total": len(symbols), "valid": len(symbols) - len(invalid_members),
        "excluded": len(invalid_members), "complete": not invalid_members,
        "paper_staging_eligible": not invalid_members,
    }
    # New orders require full member coverage; missing observations never
    # become a positive score or quiet eligibility pass.
    if invalid_members:
        result["status"] = "INCOMPLETE_UNIVERSE_RESEARCH_ONLY"
        result["proposals"] = [row for row in result["proposals"]
                               if row["change_shares"] < 0]
    return result
