"""Completed EOD structural/risk-off decisions for POS_MOMENTUM positions.

This never runs normal stop checks on live quote ticks. Future paper fills
require fresh next-session evidence and separate OMS confirmation.
"""
from __future__ import annotations
from datetime import datetime
from decimal import Decimal
from .positional_momentum import PROFILE, _bars, index_regime


class PositionalEODError(ValueError):
    pass


def structural_reason(position, daily_bars, as_of, *, member=True,
                      surveillance=None):
    if position.get("strategy_version") != PROFILE:
        return None
    if not member:
        return "EOD_MEMBERSHIP_EXIT"
    if surveillance is not None and (
            surveillance.get("asm_stage", 0) >= 1 or
            surveillance.get("gsm_stage", 0) > 0 or
            surveillance.get("t2t") is True):
        return "EOD_SURVEILLANCE_EXIT"
    frame = _bars(daily_bars, as_of, minimum=203)
    close = [row["close"] for row in frame]
    entry = Decimal(str(position.get("initial_fill_inr",
                                     position.get("average_cost_inr"))))
    if entry <= 0:
        raise PositionalEODError("MISSING_INITIAL_FILL_ANCHOR")
    if Decimal(str(close[-1])) <= entry * Decimal(".80"):
        return "EOD_STRUCTURAL_STOP"
    # Require three *post-entry*, completed daily closes. The lookback must
    # end on the inspected session, not use today's SMA for past closes.
    try:
        opened = datetime.fromisoformat(position["opened_at"]).date()
    except (KeyError, ValueError, TypeError) as exc:
        raise PositionalEODError("OPENED_AT_REQUIRED_FOR_THREE_CLOSE_EXIT") from exc
    if opened <= frame[-3]["date"] and all(
            close[-1-offset] <
            sum(close[len(close)-200-offset:len(close)-offset]) / 200
            for offset in (0, 1, 2)):
        return "EOD_STRUCTURAL_STOP"
    return None


def decisions(as_of, positions, daily_bars, benchmark, members,
              *, surveillance=None, cash_inr):
    """Stage exits/reductions by actual EOD mark VALUE, not holding count.

    For risk-off first discard structurally invalidated names; then keep
    strongest r6 leaders up to 40% of total equity. Any missing EOD price or
    benchmark blocks the risk-cap decision, not silently defaults to RISK-ON.
    """
    index = index_regime(benchmark, as_of)
    holdings = {}
    for p in positions:
        if p.get("strategy_version") != PROFILE:
            continue
        ticker = p["ticker"]
        if ticker not in daily_bars:
            raise PositionalEODError("OPEN_MOMENTUM_HOLDING_HAS_NO_DAILY_BARS")
        rows = daily_bars[ticker]
        frame = _bars(rows, as_of, minimum=260)
        closes = [row["close"] for row in frame]
        holdings[ticker] = {"position": p, "close": Decimal(str(frame[-1]["close"])),
                            "rows": rows, "r6": closes[-22] / closes[-127] - 1}
    marks = {}
    for p in positions:
        ticker = p["ticker"]
        if ticker not in daily_bars:
            raise PositionalEODError("OPEN_HOLDING_HAS_NO_DAILY_MARK")
        marks[ticker] = Decimal(str(_bars(daily_bars[ticker], as_of, minimum=1)[-1]["close"]))
    equity = Decimal(str(cash_inr)) + sum(
        marks[p["ticker"]] * p["quantity"] for p in positions)
    if equity <= 0:
        raise PositionalEODError("INVALID_POS_MOMENTUM_EQUITY")
    out = {}
    for ticker, item in holdings.items():
        reason = structural_reason(
            item["position"], item["rows"], as_of, member=ticker in members,
            surveillance=(surveillance or {}).get(ticker))
        if reason:
            out[ticker] = {"ticker": ticker, "side": "SELL",
                           "quantity": item["position"]["quantity"],
                           "source_action": reason}
    if index["state"] == "RISK-OFF":
        cap = equity * Decimal(".40")
        # Legacy holdings are left under their frozen strategy rules, but
        # consume shared actual exposure against the 40% new-sleeve gate.
        legacy_value = sum((marks[p["ticker"]] * p["quantity"]
                            for p in positions if p.get("strategy_version") != PROFILE),
                           Decimal(0))
        available = max(Decimal(0), cap - legacy_value)
        for ticker in sorted(holdings, key=lambda t: (-holdings[t]["r6"], t)):
            if ticker in out:
                continue
            p = holdings[ticker]["position"]
            mark = holdings[ticker]["close"]
            allowed_qty = max(0, int(available // mark))
            new_qty = min(p["quantity"], allowed_qty)
            available -= mark * new_qty
            if new_qty < p["quantity"]:
                out[ticker] = {"ticker": ticker, "side": "SELL",
                               "quantity": p["quantity"] - new_qty,
                               "source_action": "EOD_REGIME_TRIM"}
    return {"regime": index, "exits": sorted(
                out.values(), key=lambda item: item["ticker"]),
            "equity_inr": float(equity),
            "risk_off_exposure_cap_inr": float(equity * Decimal(".40")),
            "as_of": as_of.isoformat(), "paper_only": True}


def verified_daily_decisions(root, state, manager, as_of, now):
    """Require fresh broker-index history and each holding's verified EOD."""
    from .nifty500_universe import current_nifty500_master
    if not hasattr(manager, "fetch_daily_history"):
        raise PositionalEODError("DAILY_HISTORY_PROVIDER_REQUIRED")
    try:
        benchmark = manager.fetch_daily_history("^NIFTY500", as_of)
        if benchmark.get("provider") != "UPSTOX":
            raise PositionalEODError("NIFTY500_BENCHMARK_NOT_VERIFIED")
        members = current_nifty500_master(root, now=now)
        histories = {}
        for position in state["positions"]:
            ticker = position["ticker"]
            doc = manager.fetch_daily_history(ticker, as_of)
            if doc.get("provider") not in ("UPSTOX", "FYERS", "NSE"):
                raise PositionalEODError("NONBROKER_CANDLE_CANNOT_AUTHORIZE_EOD_EXIT")
            histories[ticker] = doc["bars"]
        from .positional_eligibility import load as load_eligibility, EligibilityError
        try:
            surveillance = load_eligibility(root, as_of, members, now=now)
        except EligibilityError:
            surveillance = {}
        result = decisions(
            as_of, state["positions"], histories, benchmark["bars"], members,
            surveillance=surveillance, cash_inr=state["cash_inr"])
        result["surveillance_missing_tickers"] = sorted(
            p["ticker"] for p in state["positions"]
            if p.get("strategy_version") == PROFILE and
            p["ticker"] in members and p["ticker"] not in surveillance)
        return result
    except (KeyError, TypeError, ValueError, OSError) as exc:
        if isinstance(exc, PositionalEODError):
            raise
        raise PositionalEODError("VERIFIED_MOMENTUM_EOD_DATA_UNAVAILABLE") from exc


def enqueue_risk_exits(state, broker, plan, when):
    """Atomic ledger caller stages independent SELL intents; no old batch changed."""
    from .positional_momentum_entry import terminal_exit
    from .strategy_contracts import CANDIDATES
    result = {"queued": [], "pending": [], "blocked": []}
    for action in plan["exits"]:
        pos = broker.position(action["ticker"])
        if pos is None or pos.get("strategy_version") != CANDIDATES["positional"]:
            result["blocked"].append({
                "ticker": action["ticker"], "reason": "HOLDING_NO_LONGER_MATCHES"})
            continue
        try:
            order = terminal_exit(
                state, pos, when, broker, action["source_action"],
                quantity=action["quantity"], evidence_date=plan["as_of"])
            if order["status"] in ("PENDING", "PARTIAL"):
                result["queued"].append(order["id"])
            else:
                result["pending"].append(order["id"])
            if action["source_action"] in (
                    "EOD_STRUCTURAL_STOP", "EOD_MEMBERSHIP_EXIT",
                    "EOD_SURVEILLANCE_EXIT") and (
                    action["quantity"] == pos["quantity"]):
                broker.invalidate_overnight_entry(
                    pos["ticker"], pos["signal_id"], when, order)
        except (ValueError, TypeError, KeyError) as exc:
            result["blocked"].append({"ticker": action["ticker"],
                                      "reason": type(exc).__name__})
    return result
