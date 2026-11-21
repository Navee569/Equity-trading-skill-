"""Stage 3 read-only adapter: verified Donchian swing daily research."""
from __future__ import annotations

from datetime import datetime, time
from decimal import Decimal
from .core import IST
from .market_data_manager import MarketDataManager
from .positional_eligibility import load as load_eligibility
from .positional_momentum import _bars
from .strategy_contracts import CANDIDATES
from .swing_donchian import DonchianError, screen as pure_screen


def screen(symbols, *, root, now, as_of, paper_snapshot,
           manager=None, history_fetcher=None, max_signals=30):
    at = now.astimezone(IST)
    if at < datetime.combine(as_of, time(18, 0), IST):
        raise DonchianError("SWING_DONCHIAN_REQUIRES_COMPLETED_EOD")
    if (not isinstance(paper_snapshot, dict) or
            paper_snapshot.get("active_strategy_version") !=
            CANDIDATES["swing"] or
            not isinstance(paper_snapshot.get("position_records"), list)):
        raise DonchianError("VERSIONED_SWING_LEDGER_REQUIRED")
    if not isinstance(symbols, (list, tuple)) or len(set(symbols)) != len(symbols):
        raise DonchianError("INVALID_NIFTY500_SOURCE_MEMBERS")
    feed = manager if manager is not None else MarketDataManager(now=at, root=root)
    fetch = history_fetcher or feed.fetch_daily_history
    if history_fetcher is None and isinstance(feed, MarketDataManager):
        from functools import partial
        fetch = partial(feed.fetch_daily_history, allow_short_history=True)
    eligibility = load_eligibility(root, as_of, symbols, now=at)
    from .swing_entry_session import first_session
    from .swing_nse_events import collect as collect_scheduled
    # Final signal authorization requires known scheduled financial results
    # and ex-capital events. This is a NEW query for every EOD run, not a
    # calendar fabricated from company names or historic filings.
    entry_day = first_session(as_of, now=at, root=root)
    scheduled = collect_scheduled(
        root, as_of, symbols, entry_day=entry_day, now=at)
    if set(scheduled["stocks"]) != set(symbols):
        raise DonchianError("COMPLETE_NSE_EVENT_MEMBERSHIP_REQUIRED")
    eligibility = {ticker: {
        **eligibility.get(ticker, {}),
        "nse_future_event_clear": scheduled["stocks"][ticker]["clear"],
    } for ticker in symbols}
    benchmark = fetch("^NIFTY500", as_of)
    vix = fetch("^INDIAVIX", as_of)
    if (benchmark.get("provider") != "UPSTOX" or
            vix.get("provider") != "UPSTOX"):
        raise DonchianError("VERIFIED_NIFTY500_AND_VIX_REQUIRED")
    histories, missing, providers = {}, {}, {}
    for ticker in symbols:
        try:
            doc = fetch(ticker, as_of)
            if not isinstance(doc, dict) or doc.get("provider") not in (
                    "UPSTOX", "FYERS", "NSE"):
                raise DonchianError("VERIFIED_BROKER_OR_EXCHANGE_HISTORY_REQUIRED")
            _bars(doc["bars"], as_of, minimum=1)
            histories[ticker] = doc["bars"]
            providers[ticker] = doc["provider"]
        except (ValueError, TypeError, OSError, KeyError, IndexError) as exc:
            missing[ticker] = type(exc).__name__
    positions = paper_snapshot["position_records"]
    held = set()
    cash = Decimal(str(paper_snapshot["cash"]))
    if not cash.is_finite() or cash < 0:
        raise DonchianError("SWING_CASH_UNVERIFIED")
    for pos in positions:
        ticker = pos["ticker"]
        held.add(ticker)
        if ticker in histories:
            bars = histories[ticker]
        else:
            doc = fetch(ticker, as_of)
            if not isinstance(doc, dict) or doc.get("provider") not in (
                    "UPSTOX", "FYERS", "NSE"):
                raise DonchianError("HELD_PAPER_MARK_NOT_BROKER_VERIFIED")
            bars = doc["bars"]
        mark = _bars(bars, as_of, minimum=1)[-1]["close"]
        cash += Decimal(str(mark)) * pos["quantity"]
    flag_gaps = set(symbols) - set(eligibility)
    result = pure_screen(
        as_of, list(symbols), histories, benchmark["bars"], vix["bars"],
        eligibility, held, cash, at, max_signals=max_signals,
        drawdown_paused=bool(paper_snapshot.get("swing_drawdown_paused")))
    if flag_gaps:
        result["status"] = "INCOMPLETE_UNIVERSE_RESEARCH_ONLY"
        result["signals"] = []
        result["universe_coverage"] = {
            "total": len(symbols), "valid": len(symbols) - len(set(missing) | flag_gaps),
            "excluded": len(set(missing) | flag_gaps), "complete": False,
            "paper_staging_eligible": False,
        }
    from .positional_sector_recovery import quality
    result["eligibility_evidence"] = quality(eligibility)
    result["missing_daily_history"] = missing
    result["missing_eligibility"] = sorted(flag_gaps)
    result["scheduled_event_proof"] = {
        "as_of": as_of.isoformat(),
        "entry_day": scheduled["entry_day"],
        "captured_at": scheduled["captured_at"],
        "sources": scheduled["sources"],
        "blocked_tickers": sorted(
            ticker for ticker, item in scheduled["stocks"].items()
            if not item["clear"]),
        "paper_only": True,
    }
    for ticker, meta in result["source_quality"].items():
        meta['evidence_block_reasons'] = [key for key in (
            'adjusted_prices_verified', 'surveillance_verified',
            'circuit_history_verified') if eligibility[ticker].get(key) is not True]
        history = histories.get(ticker, [])
        listing_day = eligibility[ticker].get('official_listing_date')
        meta['official_listing_date'] = listing_day
        meta['history_observations'] = len(history)
        meta['history_length_status'] = (
            'VERIFIED_LISTING_AGE_BELOW_260_SESSIONS'
            if len(history) < 260 and history and listing_day == history[0].get('date')
            else 'SUFFICIENT' if len(history) >= 260 else 'HISTORY_COVERAGE_UNVERIFIED')
        meta['adjusted_history_provider'] = eligibility[ticker].get('price_history_provider')
        meta['price_history_sha256'] = eligibility[ticker].get('price_history_sha256')
        meta["sector_verified"] = (isinstance(eligibility[ticker].get("sector"), str)
                                   and len(eligibility[ticker]["sector"].strip()) >= 2)
        meta["sector_recovered_at"] = eligibility[ticker].get("sector_recovered_at")
        meta["sector_profile_sha256"] = eligibility[ticker].get("sector_profile_sha256")
        meta["nse_future_event_clear"] = scheduled["stocks"][ticker]["clear"]
        meta["nse_board_calendar_sha256"] = (
            scheduled["sources"]["board"]["sha256"])
        meta["nse_event_calendar_sha256"] = (
            scheduled["sources"]["calendar"]["sha256"])
    for ticker, provider in providers.items():
        if ticker in result["source_quality"]:
            result["source_quality"][ticker]["provider"] = provider
    return result
