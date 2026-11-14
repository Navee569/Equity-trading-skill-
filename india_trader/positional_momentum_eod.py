"""Completed EOD structural/risk-off decisions for POS_MOMENTUM positions.

This never runs normal stop checks on live quote ticks. Future paper fills
require fresh next-session evidence and separate OMS confirmation.
"""
from __future__ import annotations
from decimal import Decimal, ROUND_CEILING
from .positional_momentum import PROFILE, _bars, index_regime, stock_metrics


class PositionalEODError(ValueError):
    pass


def structural_reason(position, daily_bars, as_of, *, member=True,
                      surveillance=None):
    if position.get("strategy_version") != PROFILE:
        return None
    if not member:
        return "EOD_MEMBERSHIP_EXIT"
    if surveillance is not None and (
            surveillance.get("asm_stage", 0) >= 2 or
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
    # Actual last 3 completed closes each checked against its OWN 200-SMA.
    if all(close[-lag] < sum(close[-lag-199:len(close)-lag+1] if lag > 1
                            else close[-200:]) / 200
           for lag in (3, 2, 1)):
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
        holdings[ticker] = {"position": p, "close": Decimal(str(frame[-1]["close"])),
                            "rows": rows, "r6": stock_metrics(rows, as_of)["r6"]}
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
