"""Stage 3 Donchian swing next-session BUY paper sizing.

No live broker calls, no artificial T1/T2, no release of pending sale cash.
All limits apply to already-held positions AND not-yet-filled BUY intents.
"""
from __future__ import annotations

from datetime import time
from decimal import Decimal, ROUND_FLOOR

from .auto_paper_broker import dec, money
from .paper_costs import fill_charges
from .strategy_contracts import CANDIDATES
from .swing_donchian import MAX_HOLDINGS


class DonchianEntryError(ValueError):
    pass


def window_ok(now, bounds):
    return bool(
        bounds and bounds[0] == time(9, 15) and
        bounds[1] in (time(15, 15), time(15, 30)) and
        time(9, 20) <= now.time() < time(9, 25) and
        bounds[0] <= now.time() < bounds[1])


def sizing(state, broker, plan, quote):
    """Conservative order-level cash, sector, fee, position and catastrophe gate."""
    from .overnight_paper import _policy
    from .swing_entry_session import _entry_spread_ok
    profile = CANDIDATES["swing"]
    if (state.get("active_strategy_version") != profile or
            state.get("swing_drawdown_paused") is True or
            plan.get("strategy_version") != profile):
        raise DonchianEntryError("DONCHIAN_NOT_ACTIVE_OR_DRAWDOWN_PAUSED")
    if (not isinstance(plan.get("sector"), str) or len(plan["sector"]) < 2 or
            not isinstance(plan.get("source_date"), str)):
        raise DonchianEntryError("SECTOR_OR_SOURCE_DATE_UNVERIFIED")
    # A documented reset requires a fresh, completed EOD equity baseline.
    if state.get("swing_drawdown_last_as_of") != plan["source_date"]:
        raise DonchianEntryError("LATEST_EOD_SWING_DRAWDOWN_AUDIT_REQUIRED")
    if not _entry_spread_ok(quote):
        raise DonchianEntryError("SWING_SPREAD_TOO_WIDE")
    bid, ask, ltp = (dec(quote[key]) for key in ("bid", "ask", "price"))
    ref, atr = dec(plan["reference_close"]), dec(plan["atr14"])
    if (min(bid, ask, ltp, ref, atr) <= 0 or ask < bid or
            not ref * Decimal(".99") <= ask <= ref * Decimal("1.015")):
        raise DonchianEntryError("NEXT_SESSION_OPENING_GAP_OUTSIDE_1_PCT_1_5_PCT")
    slip = dec(_policy(state)["slippage_bps_per_side"]) / Decimal("10000")
    expected = money(ask * (1 + slip))
    maximum = money(ref * Decimal("1.015"))
    if expected > maximum:
        raise DonchianEntryError("OPENING_ASK_SLIPPAGE_NOT_MARKETABLE")
    # Quote marks must be from the same current session or completed source
    # EOD. Using unmarked historical entry cost underprices concentration.
    portfolio = state["positions"]
    marks = state.get("last_marks") or {}
    invested, sector_value, sector_count = Decimal(0), Decimal(0), 0
    open_nominal_risk = Decimal(0)
    for held in portfolio:
        ticker = held["ticker"]
        observation = marks.get(ticker) or {}
        eod = (observation.get("as_of") == plan["source_date"] and
               observation.get("mark_kind") == "COMPLETED_EOD_BROKER_DAILY")
        intraday = (observation.get("mark_kind") == "LIVE_INTRADAY_BROKER" and
                    str(observation.get("at", ""))[:10] == str(quote["time"])[:10]
                    and observation.get("provider") in ("UPSTOX", "FYERS"))
        if not eod and not intraday:
            raise DonchianEntryError("MARKED_PORTFOLIO_EXPOSURE_REQUIRED")
        price = dec(observation["price_inr"])
        if price <= 0:
            raise DonchianEntryError("INVALID_PORTFOLIO_MARK")
        notional = price * held["quantity"]
        invested += notional
        if not isinstance(held.get("sector"), str) or len(held["sector"]) < 2:
            raise DonchianEntryError("EXISTING_POSITION_SECTOR_UNVERIFIED")
        if held.get("sector") == plan["sector"]:
            sector_count += 1
            sector_value += notional
        if held.get("strategy_version") == profile:
            initial = dec(held.get("initial_risk_inr", 0))
            open_nominal_risk += max(Decimal(0), initial) * held["quantity"]
        else:
            # Reserve worst-case nominal stock-risk for legacy positions:
            # missing legacy bounds cannot authorize a new candidate BUY.
            historical = dec(held.get("stop_inr", 0))
            if historical <= 0:
                raise DonchianEntryError("LEGACY_STOP_RISK_UNVERIFIED")
            open_nominal_risk += (
                max(Decimal(0), dec(held["average_cost_inr"]) - historical)
                * held["quantity"])
    cash = dec(state["cash_inr"])
    equity = cash + invested
    if equity <= 0:
        raise DonchianEntryError("SWING_EQUITY_INVALID")
    pending = broker.pending(side="BUY")
    pending_tickers = {o["ticker"] for o in pending if o.get("status") in (
        "PENDING", "PARTIAL") and o["ticker"] not in {p["ticker"] for p in portfolio}}
    if (len(portfolio) + len(pending_tickers) >= MAX_HOLDINGS or
            broker.position(plan["ticker"]) is not None or
            broker.pending(plan["ticker"], "BUY")):
        raise DonchianEntryError("SWING_MAX_FIVE_POSITIONS_OR_DUPLICATE")
    pending_sector_count = sum(1 for o in pending if
                               o.get("sector") == plan["sector"])
    if sector_count + pending_sector_count >= 2:
        raise DonchianEntryError("SWING_SECTOR_TWO_POSITION_LIMIT")
    pending_exposure = sum((
        dec(o["max_fill_price_inr"]) *
        (o["quantity"] - o["filled_quantity"]) for o in pending), Decimal(0))
    pending_sector_value = sum((
        dec(o["max_fill_price_inr"]) *
        (o["quantity"] - o["filled_quantity"]) for o in pending
        if o.get("sector") == plan["sector"]), Decimal(0))
    pending_risk = sum((
        dec(o.get("initial_risk_per_share_inr", 0)) *
        (o["quantity"] - o["filled_quantity"]) for o in pending), Decimal(0))
    remaining_cash = dec(broker.available_cash())
    risk_per_share = money(2 * atr)
    catastrophe_risk_per_share = money(Decimal("2.5") * risk_per_share)
    if (risk_per_share <= 0 or
            risk_per_share / expected > Decimal(".10")):
        raise DonchianEntryError("DONCHIAN_2ATR_INITIAL_RISK_GT_10_PERCENT")
    available_risk = min(
        equity * Decimal(".01"),
        equity * Decimal(".05") - open_nominal_risk - pending_risk)
    # The extended 2.5R catastrophe can exceed the nominal 1% budget.
    # Reserve an independent stress allowance: do NOT advertise 1% as
    # a guaranteed maximum loss across overnight gaps.
    stress_cap = equity * Decimal(".025")
    room = min(
        equity * Decimal(".20"),
        equity * Decimal(".985") - invested - pending_exposure,
        equity * Decimal(".40") - sector_value - pending_sector_value,
        remaining_cash - equity * Decimal(".015"))
    qty = int(max(Decimal(0), min(
        available_risk / risk_per_share,
        stress_cap / catastrophe_risk_per_share,
        room / maximum)).to_integral_value(rounding=ROUND_FLOOR))
    # The new profile trades at most one paper order per qualified source.
    qty = min(qty, 250_000)
    if qty <= 0:
        return 0, None, "SWING_CASH_SECTOR_OR_RISK_LIMIT"
    if Decimal("75000") <= equity <= Decimal("150000") and (
            maximum * qty < Decimal("15000")):
        return 0, None, "ILLUSTRATIVE_15K_TICKET_NOT_FEASIBLE"
    fees = state["overnight_cost_schedule"]
    while qty:
        gross = money(expected * qty)
        charge = dec(fill_charges(fees, "BUY", gross)["total_inr"])
        per_unit = money(expected + (charge + Decimal("2")) / qty +
                         Decimal(".01"))
        reservation = money(per_unit * qty)
        nominal_risk = money(risk_per_share * qty + charge)
        catastrophe = money(catastrophe_risk_per_share * qty + charge)
        if (reservation <= remaining_cash and reservation <= room and
                nominal_risk <= available_risk and catastrophe <= stress_cap):
            return qty, {
                "reserve_unit": float(per_unit),
                "reserve_total": float(reservation),
                "max_fill_price": float(maximum),
                "risk_cap": float(nominal_risk),
                "initial_risk_per_share": float(risk_per_share),
                "catastrophe_risk_estimate": float(catastrophe),
                "expected_fill": float(expected),
            }, "READY"
        qty -= 1
    return 0, None, "SWING_FEES_OR_RESERVATION_UNAVAILABLE"
