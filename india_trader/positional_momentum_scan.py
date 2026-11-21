"""Read-only month-end data adapter for POS_MOMENTUM.

Source requirements are deliberately explicit and fail closed. The existing
Clenow adapter remains available to positions opened under its own profile.
"""
from __future__ import annotations
from datetime import datetime
from pathlib import Path
from hashlib import sha256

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
        valid, reason = trading_day(cursor, now=now, root=root)
        if valid:
            return False
        if "not verified" in str(reason).lower() or (
                "unverified" in str(reason).lower()):
            # Unknown future exchange holidays/sessions are NOT evidence
            # that this was the final month-end trading day.
            raise MomentumError("MONTH_END_CALENDAR_UNVERIFIED")
        cursor += timedelta(days=1)
    return True


def recoverable_completed_month_end(completed_day, *, now, root="."):
    """Return the latest actionable completed month-end for a cached scan.

    Universe jobs run 00:30-08:45, *after* the previous day's final EOD.
    Their wall-clock hour need not be >=18, only the research source day
    must have truly completed. Recover the prior month on one of the first
    three subsequent completed NSE trading sessions; never scan an unended
    source day, invent an exchange holiday, or recover beyond the bound.
    """
    from datetime import date, datetime, time, timedelta
    if not isinstance(completed_day, date) or isinstance(completed_day, datetime):
        raise MomentumError("INVALID_RECOVERY_SOURCE_SESSION")
    at = now.astimezone(IST)
    if at < datetime.combine(completed_day, time(18, 0), IST):
        return None
    if not trading_day(completed_day, now=at, root=root)[0]:
        return None
    if is_month_end(completed_day, root=root, now=at):
        return completed_day
    first = completed_day.replace(day=1)
    prior = first - timedelta(days=1)
    if (completed_day - prior).days > 15:
        return None
    count = 0
    cursor = first
    while cursor <= completed_day:
        if trading_day(cursor, now=at, root=root)[0]:
            count += 1
        cursor += timedelta(days=1)
    if not 1 <= count <= 3:
        return None
    for _ in range(15):
        if trading_day(prior, now=at, root=root)[0]:
            return prior
        prior -= timedelta(days=1)
        if prior.month == first.month:
            return None
    return None


def recoverable_month_end(now, *, root="."):
    """Resolve a bounded missed month-end research session after a restart.

    Run only after today's completed verified session. A missed EOD may be
    researched on one of the next month's first three verified sessions,
    with any eventual fill still restricted to a *later* session. Source
    membership and dated eligibility must independently match that earlier
    month-end; current constituents are never silently asserted historical.
    """
    from datetime import date, time, timedelta
    at = now.astimezone(IST)
    if at.time() < time(18, 0):
        return None
    today = at.date()
    if not trading_day(today, now=at, root=root)[0]:
        return None
    if is_month_end(today, root=root, now=at):
        return today
    first = today.replace(day=1)
    prior = first - timedelta(days=1)
    elapsed = 0
    cursor = first
    while cursor <= today:
        if trading_day(cursor, now=at, root=root)[0]:
            elapsed += 1
        cursor += timedelta(days=1)
    if elapsed > 3 or elapsed == 0 or (today - prior).days > 15:
        return None
    while prior.month == (first - timedelta(days=1)).month:
        if trading_day(prior, now=at, root=root)[0]:
            return prior
        prior -= timedelta(days=1)
    return None


def screen(symbols, *, root, now, as_of, paper_snapshot,
           manager=None, history_fetcher=None):
    clock = now.astimezone(IST)
    from datetime import time
    # Current execution may run after midnight. Compare against the actual
    # source session's final EOD timestamp, not the current wall-clock hour.
    if clock < datetime.combine(as_of, time(18, 0), IST):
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
    # A 400-member survivor subset is not a legitimate monthly Nifty500
    # cross-sectional ranking. The *whole current published* official EQ
    # master must be the source of the requested universe, even if all its
    # members later fail a stock-specific trading eligibility restriction.
    from .nifty500_universe import current_nifty500_master
    official = current_nifty500_master(root, now=clock)
    if (len(symbols) != len(official) or
            len(symbols) != len(set(symbols)) or
            set(symbols) != set(official)):
        raise MomentumError("FULL_OFFICIAL_NIFTY500_MEMBER_SET_REQUIRED")
    universe_sha256 = sha256(
        chr(10).join(sorted(official)).encode("utf8")).hexdigest()
    feeder = manager if manager is not None else MarketDataManager(now=clock, root=root)
    fetch = history_fetcher if history_fetcher is not None else feeder.fetch_daily_history
    if history_fetcher is None and isinstance(feeder, MarketDataManager):
        from functools import partial
        fetch = partial(feeder.fetch_daily_history, allow_short_history=True)
    flags = load_eligibility(root, as_of, symbols, now=clock)
    index_doc = fetch("^NIFTY500", as_of)
    if not isinstance(index_doc, dict) or index_doc.get("provider") != "UPSTOX":
        raise MomentumError("NIFTY500_BENCHMARK_SOURCE_UNVERIFIED")
    index_bars = index_doc["bars"]
    histories = {}
    history_providers = {}
    missing = {}
    for ticker in symbols:
        try:
            doc = fetch(ticker, as_of)
            if (not isinstance(doc, dict) or
                    doc.get("provider") not in ("UPSTOX", "FYERS", "NSE")):
                raise MomentumError("NONBROKER_DAILY_HISTORY_UNVERIFIED")
            histories[ticker] = doc["bars"]
            history_providers[ticker] = doc["provider"]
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
    for ticker, metadata in result.get("source_quality", {}).items():
        if ticker in history_providers and isinstance(metadata, dict):
            metadata["provider"] = history_providers[ticker]
            metadata['evidence_block_reasons'] = [key for key in (
                'adjusted_prices_verified', 'surveillance_verified',
                'circuit_history_verified') if flags[ticker].get(key) is not True]
            metadata['adjusted_history_provider'] = flags[ticker].get('price_history_provider')
    result["missing_history"] = missing
    result["verified_history_count"] = len(histories) - len(
        [name for name in histories if name not in symbols])
    invalid_members = set(missing) | set(missing_eligibility)
    result["missing_eligibility"] = missing_eligibility
    result["universe_coverage"] = {
        "total": len(symbols), "valid": len(symbols) - len(invalid_members),
        "excluded": len(invalid_members), "complete": not invalid_members,
        "paper_staging_eligible": not invalid_members,
        "universe_sha256": universe_sha256,
    }
    # New orders require full member coverage; missing observations never
    # become a positive score or quiet eligibility pass.
    if invalid_members:
        result["status"] = "INCOMPLETE_UNIVERSE_RESEARCH_ONLY"
        result["proposals"] = [row for row in result["proposals"]
                               if row["change_shares"] < 0]
    return result
