"""Read-only weekly positional signals using exact pinned Clenow source.

No second data provider, paper ledger, broker, AI client, or dashboard.
The upstream weekly rank/action functions are called directly, but their
same-close "actions" are translated into NEXT-SESSION NON-EXECUTABLE proposals.
"""
from __future__ import annotations

import argparse
import copy
from datetime import date, datetime
import json
import math
import sys

import pandas as pd

from . import swing_scan
from .core import DataError
from .market_data_manager import MarketDataManager
from vendor.clenow import nse_momentum_clenow as clenow
from vendor.clenow import paper_trade as source_paper

MAX_POSITIONS = 30
STRATEGY = "CLENOW_POSITIONAL_NSE"
UPSTREAM_COMMIT = "c3f9e226abe8ef868f12cb70e1ab737df58d7aac"


class PositionalDataError(DataError):
    """A proposed position is unsafe to publish without further review."""


def _finite(value, label, *, zero=False):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise PositionalDataError("INVALID_" + label.upper())
    amount = float(value)
    if not math.isfinite(amount) or amount < 0 or (not zero and amount == 0):
        raise PositionalDataError("INVALID_" + label.upper())
    return amount


def _symbols(raw):
    if raw is None:
        raw = clenow.NIFTY_UNIVERSE
    try:
        return swing_scan._universe(raw)
    except (ValueError, TypeError, DataError) as exc:
        raise PositionalDataError("INVALID_NSE_UNIVERSE") from exc


def _paper_snapshot(snapshot, tickers, capital):
    """Validate and copy a *read-only* portfolio view; never persist it."""
    if snapshot is None:
        snapshot = {"cash": capital, "positions": {}, "week_count": 0}
    if not isinstance(snapshot, dict) or not {"cash", "positions", "week_count"} <= set(snapshot):
        raise PositionalDataError("INVALID_PAPER_SNAPSHOT")
    cash = _finite(snapshot["cash"], "cash", zero=True)
    positions = snapshot["positions"]
    week_count = snapshot["week_count"]
    if not isinstance(positions, dict) or len(positions) > MAX_POSITIONS:
        raise PositionalDataError("INVALID_PAPER_POSITIONS")
    if isinstance(week_count, bool) or not isinstance(week_count, int) or (
            not 0 <= week_count <= 1_000_000):
        raise PositionalDataError("INVALID_WEEK_COUNT")
    result = {}
    for t, pos in positions.items():
        if t not in tickers or not isinstance(pos, dict):
            raise PositionalDataError("UNAVAILABLE_HELD_SYMBOL")
        qty = pos.get("shares")
        if type(qty) is not int or qty < 1:
            raise PositionalDataError("ONLY_WHOLE_SHARES_IN_SNAPSHOT")
        entry = _finite(pos.get("entry_price"), "entry_price")
        result[t] = {"shares": qty, "entry_price": entry}
    return {"cash": cash, "positions": result, "week_count": week_count}


def _source_dataframe(frame):
    """Clenow uses title-case OHLCV; Step 5 validates date/values first."""
    if not isinstance(frame, pd.DataFrame) or list(frame.columns) != [
            "open", "high", "low", "close", "volume"]:
        raise PositionalDataError("BAD_DAILY_FRAME")
    return frame.rename(columns={"open": "Open", "high": "High", "low": "Low",
                                 "close": "Close", "volume": "Volume"}).copy()


def _integer_proposals(raw_actions, sig, state):
    """Make whole-share, next-session plans only, *never* same-close fills."""
    out = []
    skipped = []
    allowed = {"SELL", "BUY", "RESIZE", "NOTE"}
    for raw in raw_actions:
        if not isinstance(raw, dict) or raw.get("action") not in allowed:
            raise PositionalDataError("INVALID_UPSTREAM_ACTION")
        action = raw["action"]
        if action == "NOTE":
            out.append({"action": "NOTE", "reason": str(raw.get("reason", "INDEX_REGIME_OFF")),
                        "mode": "PAPER_RESEARCH_ONLY", "orders_possible": False})
            continue
        ticker = raw.get("ticker")
        if ticker not in sig["prices"]:
            raise PositionalDataError("UPSTREAM_ACTION_PRICE_UNAVAILABLE")
        original_price = _finite(raw.get("price"), "suggested_price")
        if abs(original_price / sig["prices"][ticker] - 1) > 1e-9:
            raise PositionalDataError("UPSTREAM_ACTION_PRICE_MISMATCH")
        held = state["positions"].get(ticker, {}).get("shares", 0)
        if action == "SELL":
            if held <= 0:
                raise PositionalDataError("INVALID_SELL_WITHOUT_HOLDING")
            target, delta = 0, -held
        else:
            target_float = _finite(raw.get("target_shares"), "target_shares", zero=True)
            # Explicitly correct upstream fractional-share proposals without
            # modifying upstream signal/ranking formulas.
            target = math.floor(target_float)
            if action == "BUY" and held != 0:
                raise PositionalDataError("BUY_ALREADY_HELD")
            if action == "RESIZE" and held == 0:
                raise PositionalDataError("RESIZE_NOT_HELD")
            delta = target - held
            if delta == 0:
                skipped.append({"ticker": ticker, "reason": "NO_WHOLE_SHARE_CHANGE"})
                continue
            if action == "BUY" and target == 0:
                skipped.append({"ticker": ticker, "reason": "ZERO_WHOLE_SHARE_SIZE"})
                continue
            if action == "BUY":
                trend = sig.get("sma_by_ticker", {}).get(ticker)
                if (not isinstance(trend, (int, float)) or
                        not math.isfinite(float(trend)) or original_price <= float(trend)):
                    # Upstream BUY selection lacks its documented trend gate.
                    skipped.append({"ticker": ticker, "reason": "BELOW_OR_INVALID_TREND_SMA"})
                    continue
        out.append({
            "action": action, "ticker": ticker,
            "reason": str(raw.get("reason", "")),
            "reference_close": original_price,
            "held_shares": held, "target_shares": target, "change_shares": delta,
            "mode": "PAPER_RESEARCH_ONLY", "orders_possible": False,
            "entry_ready": False, "price_is_not_an_execution_price": True,
            "next_session_validation_required": True,
            "cost_and_cash_approval_pending": True,
        })
    out.sort(key=lambda row: ({"SELL": 0, "RESIZE": 1, "BUY": 2, "NOTE": 3}[row["action"]],
                              row.get("ticker") or ""))
    return out, skipped


def screen_positional(symbols=None, *, manager=None, history_fetcher=None,
                      now=None, as_of=None, capital=500_000, paper_snapshot=None,
                      archive=None, root=None) -> dict:
    """Invoke the unchanged Clenow regression, ranking and weekly action code.

    Caller supplies any existing portfolio snapshot explicitly. The primary
    paper-account ledger will own persistent state in later integration steps.
    This function does not load/save Clenow's own state or call apply_actions.
    """
    now_ist = swing_scan._clock(now)
    cutoff = swing_scan._cutoff(now_ist, as_of)
    from .strategy_contracts import CANDIDATES, stamp
    if (isinstance(paper_snapshot, dict) and
            paper_snapshot.get("active_strategy_version") ==
            CANDIDATES["positional"]):
        from .positional_momentum_scan import screen as screen_monthly
        if symbols is None:
            raise PositionalDataError("CURRENT_NIFTY500_UNIVERSE_REQUIRED")
        tickers = _symbols(symbols)
        try:
            return screen_monthly(
                tickers, root=root or getattr(manager, "root", "."),
                now=now_ist, as_of=cutoff, paper_snapshot=paper_snapshot,
                manager=manager, history_fetcher=history_fetcher)
        except (ValueError, TypeError, KeyError, OSError) as exc:
            blocked = {"status": "BLOCKED", "mode": "PAPER_RESEARCH_ONLY",
                       "strategy": "POS_MOMENTUM",
                       "upstream_revision": "LOCAL_GEMINI_20261114_STAGE2",
                       "orders_possible": False, "entry_ready": False,
                       "backtest_ready": False, "paper_only": True,
                       "as_of": cutoff.isoformat(),
                       "generated_at": now_ist.isoformat(),
                       "benchmark": "NIFTY500", "regime": None,
                       "ranked": [], "proposals": [], "source_quality": {},
                       "reason": str(exc) if str(exc).replace("_", "").isupper()
                                 else "VERIFIED_MONTHLY_INPUTS_UNAVAILABLE",
                       "error_category": type(exc).__name__}
            stamp(blocked, "positional",
                  source={"strategy_version": CANDIDATES["positional"]})
            return blocked
    tickers = _symbols(symbols)
    amount = _finite(capital, "capital")
    if not 1_000 <= amount <= 100_000_000:
        raise PositionalDataError("INVALID_CAPITAL")
    state = _paper_snapshot(paper_snapshot, tickers, amount)
    manager = manager if manager is not None else MarketDataManager(now=now_ist)
    fetch = history_fetcher if history_fetcher is not None else getattr(manager, "fetch_daily_history", swing_scan.yahoo_daily_history)
    report = {
        "status": "BLOCKED", "mode": "PAPER_RESEARCH_ONLY",
        "strategy": STRATEGY, "upstream_revision": UPSTREAM_COMMIT,
        "orders_possible": False, "entry_ready": False, "ai_calls": 0,
        "as_of": None, "safe_cutoff": cutoff.isoformat(),
        "generated_at": now_ist.isoformat(), "benchmark": "^NSEI",
        "regime": None, "requested": len(tickers), "eligible": 0,
        "ranked": [], "proposals": [], "skipped": [],
        "source_quality": {}, "resize_due": bool(state["week_count"] % 2),
        "weekly_review_required": True,
        "corporate_actions_verified": False,
        "historically_point_in_time_verified": False,
        "backtest_ready": False, "research_archive": None,
    }
    from .strategy_contracts import stamp
    stamp(report, "positional")
    try:
        benchmark_history = fetch("^NSEI", cutoff)
        index = swing_scan._validated_rows(benchmark_history["bars"] if isinstance(benchmark_history, dict)
                                           else benchmark_history, cutoff)
        if len(index) < max(200, clenow.Config("","",[]).regime_ma):
            raise PositionalDataError("BENCHMARK_TOO_SHORT")
        latest = index.index[-1].date()
        report["as_of"] = latest.isoformat()
        report["benchmark_provider"] = (benchmark_history.get("provider", "YAHOO")
                                        if isinstance(benchmark_history, dict) else "YAHOO")
        if archive is not None:
            report["research_archive"] = archive.capture_screen_context(
                tickers, index, latest, observed_at=now_ist,
                universe_source="Clenow pinned static or caller NSE equity selection")
    except Exception as exc:
        report["reason"] = "BENCHMARK_UNAVAILABLE_OR_INVALID"
        report["benchmark_error_category"] = type(exc).__name__
        return report

    data = {"^NSEI": _source_dataframe(index)}
    for ticker in tickers:
        try:
            frame, quality = swing_scan._history_for(ticker, latest, manager, fetch)
            if frame.index[-1].date() != latest:
                raise PositionalDataError("EQUITY_BENCHMARK_DATE_MISMATCH")
            if archive is not None:
                receipt = archive.capture_daily(
                    ticker, frame, latest, quality, observed_at=now_ist)
                quality["research_snapshot_id"] = receipt["snapshot_id"]
                report["research_archive"]["stocks"][ticker] = receipt["snapshot_id"]
            data[ticker] = _source_dataframe(frame)
            report["source_quality"][ticker] = quality
        except Exception as exc:
            report["skipped"].append({
                "ticker": ticker,
                "reason": str(exc) if isinstance(exc, (swing_scan.SwingDataError,
                                                        PositionalDataError))
                else type(exc).__name__,
            })
    report["eligible"] = len(data) - 1
    if report["eligible"] == 0:
        report["status"] = "NO_ELIGIBLE_HISTORY"
        return report
    if set(state["positions"]) - set(data):
        report["reason"] = "MISSING_HELD_EQUITY_HISTORY"
        return report

    cfg = clenow.Config(start=str(index.index[0].date()), end=str(latest),
                        universe=tickers, initial_capital=amount)
    try:
        sig = source_paper.compute_signals(cfg, data)
        if sig.get("date") != str(latest):
            raise PositionalDataError("UPSTREAM_SIGNAL_DATE_MISMATCH")
        if not isinstance(sig.get("regime_ok"), bool) or not isinstance(sig.get("ranked"), list):
            raise PositionalDataError("INVALID_SOURCE_SIGNAL")
        raw = source_paper.generate_actions(copy.deepcopy(state), sig, cfg,
                                            do_resize=bool(state["week_count"] % 2))
        if not sig["regime_ok"] and any(x.get("action") in ("BUY", "RESIZE") for x in raw):
            raise PositionalDataError("RISK_OFF_BUY_ATTEMPT")
        proposals, rounding_skips = _integer_proposals(raw, sig, state)
        report["skipped"].extend(rounding_skips)
        report["ranked"] = [
            {"ticker": ticker, "momentum_score": float(score),
             "close": float(price), "trend_sma": float(sma), "rank": i}
            for i, (ticker, score, price, sma) in enumerate(sig["ranked"], start=1)
            if all(math.isfinite(float(v)) for v in (score, price, sma))
        ]
        report["ranked_top25"] = report["ranked"][:25]
        report["regime"] = {"state": "RISK-ON" if sig["regime_ok"] else "RISK-OFF",
                            "nifty_close": float(index["close"].iloc[-1])}
        for proposal in proposals:
            stamp(proposal, "positional", source=report)
        report["proposals"] = proposals
        report["status"] = "SCANNED" if sig["regime_ok"] else "RISK_OFF"
        return swing_scan._safe_json_numbers(report)
    except Exception as exc:
        report["reason"] = "SOURCE_SIGNAL_OR_ACTION_INVALID"
        report["source_error_category"] = type(exc).__name__
        report["proposals"] = []
        return report


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m india_trader positional-scan",
                                     description="Read-only weekly Clenow positional research")
    parser.add_argument("--symbols", help="Comma-separated NSE equity symbols")
    parser.add_argument("--as-of", help="Final EOD YYYY-MM-DD")
    parser.add_argument("--capital", type=float,
                        help="Research capital; omit when --overnight-root is used")
    parser.add_argument("--archive-dir", help="Opt-in immutable daily research snapshots; no orders")
    parser.add_argument("--overnight-root", help="Read existing isolated positional cash/holdings")
    args = parser.parse_args(argv)
    try:
        symbols = None if args.symbols is None else args.symbols.split(",")
        if args.archive_dir:
            from .research_history import ResearchArchive
            archive = ResearchArchive(args.archive_dir)
        else:
            archive = None
        if args.overnight_root is not None:
            if args.capital is not None:
                raise PositionalDataError("CAPITAL_IS_OWNED_BY_OVERNIGHT_ACCOUNT")
            from .overnight_paper import snapshot
            owned = snapshot(args.overnight_root, "positional")
            capital = owned["initial_capital_inr"]
        else:
            owned = None
            capital = 500_000 if args.capital is None else args.capital
        result = screen_positional(symbols, as_of=args.as_of, capital=capital,
                                   paper_snapshot=owned, archive=archive)
    except (DataError, ValueError, TypeError, OSError) as exc:
        print(json.dumps({"status": "REJECTED", "mode": "PAPER_RESEARCH_ONLY",
                          "orders_possible": False, "reason": str(exc)}, allow_nan=False))
        return 2
    print(json.dumps(result, sort_keys=True, allow_nan=False))
    return 0 if result["status"] in ("SCANNED", "RISK_OFF") else 2


if __name__ == "__main__":
    sys.exit(main())
