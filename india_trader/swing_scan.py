"""Completed-EOD swing screening via the existing India data providers.

The original vendored strategy owns all signals, ranking, regime and sizing.
This adapter only validates/stitches history and emits NON-EXECUTABLE research
proposals. No paper ledger, AI, live broker or alternative dashboard is used.
"""
from __future__ import annotations

import argparse
from datetime import date, datetime, time, timedelta
import json
import math
import sys
from typing import Callable

import pandas as pd

from .core import IST, DataError, symbol as canonical_symbol
from .market_data_manager import MarketDataManager
from vendor.momentum_swing_india.backend import strategy as upstream
from vendor.momentum_swing_india.backend.position_sizing import SizingConfig, size_position

HISTORY_MIN = 260
INDEX_MIN = 200
MAX_SYMBOLS = 3000
MAX_BARS = 800
LATEST_MAX_AGE_DAYS = 7
OVERLAP_TOLERANCE = 0.02
BENCHMARK = "^NSEI"
EOD_SAFE_TIME = time(18, 0)


class SwingDataError(DataError):
    """Fail-closed source, history or data quality rejection."""


def _clock(now=None) -> datetime:
    value = now if now is not None else datetime.now(IST)
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise SwingDataError("CLOCK_MUST_BE_TIMEZONE_AWARE")
    return value.astimezone(IST)


def _cutoff(now: datetime, as_of=None) -> date:
    latest_complete = now.date() if now.time() >= EOD_SAFE_TIME else now.date() - timedelta(days=1)
    if as_of is None:
        return latest_complete
    try:
        requested = as_of if isinstance(as_of, date) and not isinstance(as_of, datetime) else date.fromisoformat(as_of)
    except (TypeError, ValueError) as exc:
        raise SwingDataError("INVALID_AS_OF") from exc
    if requested > latest_complete:
        raise SwingDataError("SESSION_NOT_YET_FINAL")
    return requested


def _number(value, key, allow_zero=False) -> float:
    if isinstance(value, bool) or value is None:
        raise SwingDataError("INVALID_" + key.upper())
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise SwingDataError("INVALID_" + key.upper()) from exc
    if not math.isfinite(result) or (result < 0 if allow_zero else result <= 0):
        raise SwingDataError("INVALID_" + key.upper())
    return result


def _safe_json_numbers(value):
    """Never allow the upstream indicator's NaN or Infinity into JSON output."""
    if isinstance(value, dict):
        return {key: _safe_json_numbers(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_safe_json_numbers(item) for item in value]
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def _validated_rows(rows, cutoff: date, *, max_age=LATEST_MAX_AGE_DAYS,
                    max_bars=MAX_BARS) -> pd.DataFrame:
    """Reject all invalid/duplicate/nonchronological bars and stale histories."""
    if not isinstance(rows, list) or not rows or len(rows) > max_bars:
        raise SwingDataError("HISTORY_MISSING_OR_OVERSIZED")
    records = []
    last_day = None
    for item in rows:
        if not isinstance(item, dict) or not isinstance(item.get("date"), str):
            raise SwingDataError("INVALID_DAILY_BAR")
        try:
            day = date.fromisoformat(item["date"])
            if day.isoformat() != item["date"]:
                raise ValueError("noncanonical date")
        except ValueError as exc:
            raise SwingDataError("INVALID_DAILY_DATE") from exc
        if last_day is not None and day <= last_day:
            raise SwingDataError("DUPLICATE_OR_NONCHRONOLOGICAL_DATE")
        if last_day is not None and (day - last_day).days > 11:
            raise SwingDataError("UNREASONABLE_DAILY_HISTORY_GAP")
        last_day = day
        if day > cutoff:
            raise SwingDataError("UNFINISHED_OR_FUTURE_DAILY_BAR")
        prices = {key: _number(item.get(key), key) for key in ("open", "high", "low", "close")}
        volume = _number(item.get("volume"), "volume", allow_zero=True)
        if prices["high"] < max(prices["open"], prices["close"]) or (
                prices["low"] > min(prices["open"], prices["close"])) or (
                prices["low"] > prices["high"]):
            raise SwingDataError("INVALID_OHLC")
        records.append({"date": pd.Timestamp(day), **prices, "volume": volume})
    if (cutoff - last_day).days > max_age:
        raise SwingDataError("STALE_DAILY_BAR")
    frame = pd.DataFrame.from_records(records).set_index("date")
    if not frame.index.is_monotonic_increasing or frame.index.has_duplicates:
        raise SwingDataError("INVALID_DAILY_INDEX")
    return frame


def yahoo_daily_history(ticker: str, cutoff: date) -> list[dict]:
    """Reuse existing Indian scanner Yahoo HTTP, symbol and INR parsers."""
    from . import market_scanner
    raw = market_scanner.yahoo_get(market_scanner.chart_path(ticker, "2y", "1d"))
    data = market_scanner.parse_chart(raw, ticker)
    fields = ("t", "o", "h", "l", "c", "v")
    if not all(isinstance(data.get(k), list) for k in fields):
        raise SwingDataError("INVALID_YAHOO_DAILY_COLUMNS")
    n = len(data["t"])
    if not 1 <= n <= MAX_BARS or any(len(data[k]) != n for k in fields):
        raise SwingDataError("INVALID_YAHOO_DAILY_COLUMNS")
    records = []
    empty_sessions = 0
    for i, stamp in enumerate(data["t"]):
        if isinstance(stamp, bool) or not isinstance(stamp, (int, float)):
            raise SwingDataError("INVALID_YAHOO_TIMESTAMP")
        try:
            at = datetime.fromtimestamp(stamp, IST)
        except (ValueError, OSError, OverflowError) as exc:
            raise SwingDataError("INVALID_YAHOO_TIMESTAMP") from exc
        day = at.date()
        if day > cutoff:
            # Yahoo's live/current-day daily bar is not yet final before 18:00 IST.
            continue
        values = [data[k][i] for k in ("o", "h", "l", "c", "v")]
        if ticker == "^NSEI" and values[-1] is None and all(
                value is not None for value in values[:-1]):
            # An index is not traded as shares; Yahoo may omit its volume.
            # Zero records that absence without fabricating an OHLC value.
            values[-1] = 0
        if any(value is None for value in values):
            if day == cutoff:
                # Yahoo can publish a partial row for the latest completed
                # session. Keep only earlier complete history; the broker's
                # verified EOD row must supply this session for entry use.
                continue
            # Yahoo occasionally includes one old, entirely empty placeholder.
            # No price is inferred; a recent, partial, or second gap still blocks.
            if all(value is None for value in values) and (cutoff-day).days > 30 and empty_sessions == 0:
                empty_sessions += 1
                continue
            raise SwingDataError("MISSING_COMPLETED_YAHOO_BAR")
        records.append({"date": day.isoformat(), "open": values[0], "high": values[1],
                        "low": values[2], "close": values[3], "volume": values[4]})
    return records


def _history_for(ticker: str, cutoff: date, manager,
                 fetch_history: Callable[[str, date], list[dict]]) -> tuple[pd.DataFrame, dict]:
    recent = None
    provider = "YAHOO"
    primary_error = None
    try:
        result = manager.fetch_daily(ticker, end_day=cutoff)
        if not isinstance(result, dict) or result.get("provider") not in ("UPSTOX", "FYERS", "NSE", "YAHOO") or (
                result.get("entry_ready") is not False or result.get("orders_possible") is not False):
            raise SwingDataError("UNTRUSTED_PRIMARY_DAILY_RESULT")
        recent = _validated_rows(result["bars"], cutoff)
        provider = result["provider"]
    except Exception as exc:
        # An unexpected broker data/parser failure cannot interrupt screening.
        # No provider exception text is persisted or disclosed.
        primary_error = type(exc).__name__
    try:
        fetched_history = fetch_history(ticker, cutoff)
        history_provider = fetched_history.get("provider", "YAHOO") if isinstance(fetched_history, dict) else "YAHOO"
        historical = _validated_rows(
            fetched_history["bars"] if isinstance(fetched_history, dict) else fetched_history, cutoff)
    except Exception as exc:
        # Existing market_scanner.ScanError is not a DataError subclass.
        # Provider/parser exceptions must never escape the research boundary.
        raise SwingDataError("HISTORICAL_BACKFILL_UNAVAILABLE") from exc
    if recent is not None:
        common = recent.index.intersection(historical.index)
        if len(common) < 3:
            raise SwingDataError("INSUFFICIENT_SOURCE_OVERLAP")
        sampled = common[-20:]
        for field in ("open", "high", "low", "close"):
            delta = (recent.loc[sampled, field] / historical.loc[sampled, field] - 1).abs()
            if bool((delta > OVERLAP_TOLERANCE).any()):
                raise SwingDataError("CROSS_PROVIDER_PRICE_DISAGREEMENT")
        stitched = pd.concat([historical.loc[~historical.index.isin(recent.index)], recent]).sort_index()
    else:
        stitched = historical
    if len(stitched) < HISTORY_MIN:
        raise SwingDataError("INSUFFICIENT_260_SESSION_HISTORY")
    if stitched.index.has_duplicates or len(stitched) > MAX_BARS:
        raise SwingDataError("INVALID_STITCHED_HISTORY")
    return stitched, {"recent_provider": provider, "history_provider": history_provider,
                      "recent_bars": 0 if recent is None else len(recent),
                      "verified_overlap": 0 if recent is None else len(common),
                      "primary_error_category": primary_error,
                      "latest_date": stitched.index[-1].date().isoformat(),
                      "bars": len(stitched), "corporate_actions_verified": False}


def _universe(symbols) -> list[str]:
    if symbols is None:
        from vendor.momentum_swing_india.backend.universe import load_universe
        symbols = load_universe()  # Original static/overridden curated swing universe.
    if not isinstance(symbols, (tuple, list)) or not 1 <= len(symbols) <= MAX_SYMBOLS:
        raise SwingDataError("UNIVERSE_EMPTY_OR_TOO_LARGE")
    result, seen = [], set()
    for value in symbols:
        try:
            ticker = canonical_symbol(value, "NSE")
        except (ValueError, TypeError, AttributeError) as exc:
            raise SwingDataError("NON_NSE_EQUITY_IN_UNIVERSE") from exc
        if ticker in seen:
            raise SwingDataError("DUPLICATE_UNIVERSE_SYMBOL")
        seen.add(ticker)
        result.append(ticker)
    return result


def screen_swing(symbols=None, *, manager=None, history_fetcher=None, now=None,
                 as_of=None, capital=500_000, risk_pct=1.0, max_signals=30,
                 archive=None, held_tickers=None,
                 paper_snapshot=None, root=None,
                 history_refresher=None, history_cache_writer=None) -> dict:
    """End-of-day, long-only screen. All output is NON-EXECUTABLE research.

    One session of NSE index history is sufficient only if the original
    market-regime calculator has at least 200 completed sessions; 260 required
    for a stock's original score and evaluate() methods. The result is never
    passed to the existing ORB-only paper lifecycle or AI committee.
    """
    clock = _clock(now)
    cutoff = _cutoff(clock, as_of)
    tickers = _universe(symbols)
    from .strategy_contracts import CANDIDATES, PARTICIPATION
    if isinstance(paper_snapshot, dict) and paper_snapshot.get("active_strategy_version") == PARTICIPATION:
        from .participation_swing_runtime import collect
        try:
            return collect(tickers,root=root or getattr(manager,"root","."),now=clock,as_of=cutoff,paper_snapshot=paper_snapshot,manager=manager,history_fetcher=history_fetcher,history_refresher=history_refresher,history_cache_writer=history_cache_writer)
        except (ValueError,TypeError,KeyError,OSError,IndexError) as exc:
            from .strategy_contracts import stamp
            blocked={"status":"BLOCKED","mode":"PAPER_RESEARCH_ONLY","strategy":"FOUR_STOCK_PARTICIPATION_SWING","as_of":cutoff.isoformat(),"generated_at":clock.isoformat(),"signals":[],"ranked":0,"skipped":[],"source_quality":{},"regime":None,"orders_possible":False,"entry_ready":False,"backtest_ready":False,"paper_only":True,"reason":str(exc) if isinstance(exc,ValueError) and str(exc).replace("_","").isalnum() else "PARTICIPATION_SOURCE_UNAVAILABLE"}
            stamp(blocked,"swing",source={"strategy_version":PARTICIPATION})
            return blocked
    if (isinstance(paper_snapshot, dict) and
            paper_snapshot.get("active_strategy_version") == CANDIDATES["swing"]):
        from .swing_donchian_scan import screen as screen_donchian
        try:
            return screen_donchian(
                tickers, root=root or getattr(manager, "root", "."),
                now=clock, as_of=cutoff, paper_snapshot=paper_snapshot,
                manager=manager, history_fetcher=history_fetcher,
                max_signals=max_signals)
        except (ValueError, TypeError, KeyError, OSError, IndexError) as exc:
            from .strategy_contracts import stamp
            blocked = {"status": "BLOCKED", "mode": "PAPER_RESEARCH_ONLY",
                       "strategy": "SWING_DONCHIAN",
                       "upstream_revision": "LOCAL_GEMINI_20261114_STAGE3",
                       "as_of": cutoff.isoformat(), "generated_at": clock.isoformat(),
                       "signals": [], "ranked": 0, "skipped": [],
                       "source_quality": {}, "regime": None,
                       "orders_possible": False, "entry_ready": False,
                       "backtest_ready": False, "paper_only": True,
                       "reason": str(exc) if str(exc).replace("_", "").isupper()
                                 else "VERIFIED_SWING_INPUTS_UNAVAILABLE",
                       "error_category": type(exc).__name__}
            stamp(blocked, "swing",
                  source={"strategy_version": CANDIDATES["swing"]})
            return blocked
    if held_tickers is not None and not isinstance(held_tickers, (list, tuple, set, frozenset)):
        raise SwingDataError("INVALID_PAPER_HOLDINGS")
    held_list = [] if held_tickers is None else list(held_tickers)
    held = set(_universe(held_list)) if held_list else set()
    for label, value, floor, ceiling in (("capital", capital, 1_000, 100_000_000),
                                         ("risk_pct", risk_pct, 0.1, 1.5)):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not (
                math.isfinite(value) and floor <= value <= ceiling):
            raise SwingDataError("INVALID_" + label.upper())
    if type(max_signals) is not int or not 1 <= max_signals <= 30:
        raise SwingDataError("INVALID_MAX_SIGNALS")
    feed = manager if manager is not None else MarketDataManager(now=clock)
    fetch = history_fetcher if history_fetcher is not None else getattr(feed, "fetch_daily_history", yahoo_daily_history)
    result = {"mode": "PAPER_RESEARCH_ONLY", "strategy": "MOMENTUM_SWING_INDIA",
              "upstream_revision": "7e3443bc00fb8f0639406dcfcf4e4e39a08968bb",
              "status": "BLOCKED", "orders_possible": False, "entry_ready": False,
              "as_of": None, "safe_cutoff": cutoff.isoformat(), "generated_at": clock.isoformat(),
              "benchmark": BENCHMARK, "regime": None, "requested": len(tickers),
              "eligible": 0, "ranked": 0, "signals": [], "watchlist": [],
              "skipped": [], "source_quality": {}, "ai_calls": 0,
              "corporate_actions_verified": False,
              "historically_point_in_time_verified": False,
              "backtest_ready": False, "research_archive": None}
    from .strategy_contracts import stamp
    stamp(result, "swing")
    try:
        benchmark_history = fetch(BENCHMARK, cutoff)
        index = _validated_rows(benchmark_history["bars"] if isinstance(benchmark_history, dict)
                                else benchmark_history, cutoff)
        if len(index) < INDEX_MIN:
            raise SwingDataError("INSUFFICIENT_NIFTY_REGIME_HISTORY")
        benchmark_day = index.index[-1].date()
        regime = upstream.market_regime(index)
        if not isinstance(regime, dict) or regime.get("state") not in ("RISK-ON", "CAUTION", "RISK-OFF"):
            raise SwingDataError("INVALID_NIFTY_REGIME")
        result["as_of"] = benchmark_day.isoformat()
        result["benchmark_provider"] = (benchmark_history.get("provider", "YAHOO")
                                         if isinstance(benchmark_history, dict) else "YAHOO")
        result["regime"] = regime
        if archive is not None:
            result["research_archive"] = archive.capture_screen_context(
                tickers, index, benchmark_day, observed_at=clock,
                universe_source="Momentum Swing India pinned static or caller NSE equity selection")
    except Exception as exc:
        # Even third-party parser failures block the full screen safely.
        result["reason"] = "BENCHMARK_UNAVAILABLE_OR_INVALID"
        result["benchmark_error_category"] = type(exc).__name__
        # Persist provider names and failure categories, never credentials or
        # arbitrary exception messages from external feeds.
        attempts = getattr(exc, "attempts", None)
        if isinstance(attempts, list):
            result["benchmark_provider_attempts"] = [
                {key: row[key] for key in ("source", "status", "reason")
                 if isinstance(row.get(key), str)}
                for row in attempts[:5] if isinstance(row, dict)]
        return result
    candidates = []
    for ticker in tickers:
        try:
            frame, quality = _history_for(ticker, benchmark_day, feed, fetch)
            if frame.index[-1].date() != benchmark_day:
                raise SwingDataError("EOD_DATE_MISMATCH_WITH_NIFTY")
            if archive is not None:
                receipt = archive.capture_daily(
                    ticker, frame, benchmark_day, quality, observed_at=clock)
                quality["research_snapshot_id"] = receipt["snapshot_id"]
                result["research_archive"]["stocks"][ticker] = receipt["snapshot_id"]
            score = upstream.momentum_score(frame)
            if score is None or not math.isfinite(score):
                raise SwingDataError("MOMENTUM_UNAVAILABLE")
            candidates.append((ticker, float(score), frame))
            result["source_quality"][ticker] = quality
        except Exception as exc:
            # One bad stock must not poison the full batch or enable any order.
            reason = str(exc) if isinstance(exc, SwingDataError) else type(exc).__name__
            result["skipped"].append({"ticker": ticker, "reason": reason})
    result["eligible"] = len(candidates)
    candidates.sort(key=lambda item: (-item[1], item[0]))
    result["ranked"] = len(candidates)
    # Read-only full-universe ranking provenance. Report the true 1..25
    # sorted candidates, including those blocked later by entry gates.
    result["ranked_top25"] = [
        {"ticker": ticker, "rank": idx,
         "momentum_score": round(score,6)}
        for idx,(ticker,score,_) in enumerate(candidates[:25],1)]
    if not candidates:
        result["status"] = "NO_ELIGIBLE_HISTORY"
        return result
    top = candidates[:max(10, int(len(candidates) * upstream.PARAMS["mom_top_pct"]))]
    for rank, (ticker, score, frame) in enumerate(top, start=1):
        row = {"ticker": ticker, "momentum_rank": rank, "momentum_score": round(score, 6)}
        try:
            signal = upstream.evaluate(ticker, frame, score)
        except Exception:
            result["skipped"].append({"ticker": ticker, "reason": "SOURCE_EVALUATION_FAILED"})
            continue
        if signal is None:
            result["watchlist"].append(row)
            continue
        if ticker in held:
            result["watchlist"].append({**row, "blocked_by_existing_position": True})
            continue
        if regime["state"] == "RISK-OFF" or (
                regime["state"] == "CAUTION" and signal.setup != "BREAKOUT"):
            result["watchlist"].append({**row, "blocked_by_regime": True})
            continue
        if len(result["signals"]) >= max_signals:
            result["watchlist"].append({**row, "blocked_by_limit": True})
            continue
        effective_risk_pct = risk_pct / 100.0 * (0.5 if regime["state"] == "CAUTION" else 1.0)
        try:
            sized = size_position(signal.entry, signal.stop, signal.t1, signal.t2,
                                  SizingConfig(capital=float(capital), risk_pct=effective_risk_pct))
        except Exception:
            result["skipped"].append({"ticker": ticker, "reason": "SOURCE_SIZING_FAILED"})
            continue
        if sized["qty"] <= 0:
            result["watchlist"].append({**row, "blocked_by_zero_quantity": True})
            continue
        raw_signal = signal.to_dict()
        invalid_indicators = [key for key, val in raw_signal.items()
                              if isinstance(val, float) and not math.isfinite(val)]
        proposal = _safe_json_numbers(raw_signal)
        if invalid_indicators:
            proposal["nonfinite_source_fields"] = invalid_indicators
        proposal.update({"ticker": ticker, "momentum_rank": rank, "as_of": benchmark_day.isoformat(),
                         "source_quality": result["source_quality"][ticker],
                         "sizing": sized, "effective_risk_pct": round(effective_risk_pct * 100, 3),
                         "mode": "PAPER_RESEARCH_ONLY", "orders_possible": False,
                         "entry_ready": False, "requires_next_session_validation": True})
        stamp(proposal, "swing", source=result)
        result["signals"].append(proposal)
    result["status"] = "RISK_OFF" if regime["state"] == "RISK-OFF" else "SCANNED"
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m india_trader swing-scan",
                                     description="Completed-EOD swing research only; no orders or AI calls")
    parser.add_argument("--symbols", help="Comma-delimited NSE symbols; omit for original curated universe")
    parser.add_argument("--as-of", help="Completed session YYYY-MM-DD; default latest safe EOD")
    parser.add_argument("--capital", type=float,
                        help="Research capital; omit when --overnight-root is used")
    parser.add_argument("--risk-pct", type=float, default=1.0,
                        help="Percentage of capital at risk, 0.1–1.5")
    parser.add_argument("--max-signals", type=int, default=30)
    parser.add_argument("--archive-dir", help="Opt-in immutable daily research snapshots; no orders")
    parser.add_argument("--overnight-root", help="Read existing isolated swing account cash and holdings")
    args = parser.parse_args(argv)
    try:
        syms = None if args.symbols is None else args.symbols.split(",")
        if args.archive_dir:
            from .research_history import ResearchArchive
            archive = ResearchArchive(args.archive_dir)
        else:
            archive = None
        if args.overnight_root is not None:
            if args.capital is not None:
                raise SwingDataError("CAPITAL_IS_OWNED_BY_OVERNIGHT_ACCOUNT")
            from .overnight_paper import snapshot
            owned = snapshot(args.overnight_root, "swing")
            capital = owned["initial_capital_inr"]
            held_tickers = list(owned["positions"])
        else:
            capital = 500_000 if args.capital is None else args.capital
            held_tickers = None
        result = screen_swing(syms, as_of=args.as_of, capital=capital,
                              risk_pct=args.risk_pct, max_signals=args.max_signals,
                              archive=archive, held_tickers=held_tickers)
    except (SwingDataError, ValueError, OSError) as exc:
        print(json.dumps({"status": "REJECTED", "mode": "PAPER_RESEARCH_ONLY",
                          "orders_possible": False, "reason": str(exc)}, allow_nan=False))
        return 2
    print(json.dumps(result, sort_keys=True, allow_nan=False))
    return 0 if result["status"] in ("SCANNED", "RISK_OFF") else 2


if __name__ == "__main__":
    sys.exit(main())
