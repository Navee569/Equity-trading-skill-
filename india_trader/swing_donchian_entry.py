"""Stage 3 Donchian swing next-session BUY paper sizing.

No live broker calls, no artificial T1/T2, no release of pending sale cash.
All limits apply to already-held positions AND not-yet-filled BUY intents.
"""
from __future__ import annotations

from datetime import time, datetime
from decimal import Decimal, ROUND_FLOOR

from .auto_paper_broker import dec, money
from .stage5_paper_fee_bridge import anticipated_fees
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
            if initial <= 0:
                raise DonchianEntryError("HELD_DONCHIAN_INITIAL_RISK_UNVERIFIED")
            open_nominal_risk += initial * held["quantity"]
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
    pending_risk = Decimal(0)
    for item in pending:
        initial = dec(item.get("initial_risk_per_share_inr", 0))
        if initial <= 0:
            raise DonchianEntryError("PENDING_DONCHIAN_INITIAL_RISK_UNVERIFIED")
        pending_risk += initial * (item["quantity"] - item["filled_quantity"])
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
        charge = dec(anticipated_fees(
            state, "swing", CANDIDATES["swing"], "BUY", plan["ticker"],
            qty, maximum, datetime.fromisoformat(quote["time"]),
            fees)["total_inr"])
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


def fill_room(state, broker, order, now, quote, price, requested, *,
              session_root=".", fee_budget=0):
    """Re-authorize every Donchian partial BUY before any paper ledger mutation.

    Old research is never irrevocable permission to spend a future sector,
    stop-risk or portfolio slot. Legacy holdings are counted, never changed.
    Unknown portfolio marks conservatively block a new BUY, not SELLs.
    """
    from datetime import datetime
    from .core import IST
    from .market_session_runtime import current_window
    from .market_scanner import session as nse_session

    if (state.get("mode") != "PAPER_ONLY" or
            state.get("orders_possible") is not False or
            state.get("account_kind") != "OVERNIGHT_PAPER" or
            state.get("overnight_strategy") != "swing" or
            state.get("active_strategy_version") != CANDIDATES["swing"] or
            state.get("swing_drawdown_paused") is True or
            order.get("strategy_version") != CANDIDATES["swing"] or
            order.get("source_strategy") != "swing" or
            order.get("execution_model") != "NEXT_SESSION_INTRADAY_PAPER" or
            order.get("side") != "BUY" or
            type(requested) is not int or requested < 1):
        raise DonchianEntryError("UNTRUSTED_DONCHIAN_PARTIAL_FILL")
    if now.tzinfo is None or now.utcoffset() is None:
        raise DonchianEntryError("SWING_FILL_CLOCK_UNVERIFIED")
    clock = now.astimezone(IST)
    if not window_ok(
            clock, nse_session(clock.date(), now=clock, root=session_root)):
        raise DonchianEntryError("SWING_FILL_OUTSIDE_09_20_09_25")
    witness = current_window(clock.date(), root=session_root, now=clock)
    if not isinstance(witness, dict) or witness.get("kind") != "NORMAL":
        raise DonchianEntryError("SWING_FILL_REQUIRES_FRESH_NORMAL_PROOF")
    if state.get("swing_drawdown_last_as_of") != order.get("source_date"):
        raise DonchianEntryError("SWING_FILL_LATEST_EOD_DRAWDOWN_AUDIT_REQUIRED")
    from datetime import datetime
    older_candidates = []
    for position in state.get("positions", ()):
        if position.get("strategy_version") != CANDIDATES["swing"]:
            continue
        try:
            opened = datetime.fromisoformat(position["opened_at"])
            if opened.tzinfo is None or opened.utcoffset() is None:
                raise ValueError("NAIVE_OPEN_TIME")
        except (KeyError, TypeError, ValueError) as exc:
            raise DonchianEntryError("SWING_FILL_HELD_ENTRY_TIME_UNVERIFIED") from exc
        if opened.astimezone(IST).date() < clock.date():
            older_candidates.append(position["ticker"])
    if older_candidates:
        guard = state.get("swing_corporate_preopen")
        if (not isinstance(guard, dict) or
                guard.get("date") != clock.date().isoformat() or
                guard.get("status") != "VERIFIED"):
            raise DonchianEntryError("SWING_FILL_PREOPEN_CORPORATE_AUDIT_REQUIRED")
    from .swing_nse_events import check as check_scheduled
    book = state.get("swing_event_proof")
    if (not isinstance(book, dict) or
            not isinstance(order.get("source_date"), str) or
            book.get("as_of") != order["source_date"]):
        raise DonchianEntryError("SWING_FILL_EVENT_SOURCE_DATE_MISMATCH")
    try:
        event_clear, _ = check_scheduled(
            book, order["ticker"], clock.date(),
            max_age_seconds=300, now=clock)
    except ValueError as exc:
        raise DonchianEntryError("SWING_FILL_FRESH_EVENT_PROOF_REQUIRED") from exc
    if not event_clear:
        raise DonchianEntryError("SWING_FILL_EARNINGS_OR_EX_ACTION_BLACKOUT")
    if (quote.get("ticker") != order.get("ticker") or
            quote.get("provider") not in ("UPSTOX", "FYERS")):
        raise DonchianEntryError("SWING_FILL_QUOTE_IDENTITY_INVALID")
    sector = order.get("sector")
    if not isinstance(sector, str) or len(sector.strip()) < 2:
        raise DonchianEntryError("SWING_FILL_SECTOR_UNVERIFIED")
    px, fee = dec(price), dec(fee_budget)
    if px <= 0 or fee < 0:
        raise DonchianEntryError("INVALID_SWING_FILL_PRICE_OR_CHARGES")
    atr = dec(order.get("initial_atr14"))
    if atr <= 0 or 2 * atr / px > Decimal(".10"):
        raise DonchianEntryError("SWING_FILL_2ATR_STOP_OUTSIDE_LIMIT")
    marks = state.get("last_marks")
    if not isinstance(marks, dict):
        raise DonchianEntryError("SWING_FILL_LIVE_MARK_SET_REQUIRED")
    held_value = sector_value = held_risk = own_value = own_risk = Decimal(0)
    held_names, sector_names = set(), set()
    for pos in state["positions"]:
        name = pos["ticker"]
        if name in held_names:
            raise DonchianEntryError("SWING_DUPLICATE_HELD_TICKER")
        held_names.add(name)
        if type(pos.get("quantity")) is not int or pos["quantity"] < 1:
            raise DonchianEntryError("SWING_INVALID_HELD_QUANTITY")
        if not isinstance(pos.get("sector"), str) or len(pos["sector"].strip()) < 2:
            raise DonchianEntryError("SWING_HELD_SECTOR_UNVERIFIED")
        stamp = marks.get(name)
        if not isinstance(stamp, dict) or (
                stamp.get("mark_kind") != "LIVE_INTRADAY_BROKER" or
                stamp.get("provider") not in ("UPSTOX", "FYERS")):
            raise DonchianEntryError("SWING_FILL_LIVE_MARK_REQUIRED")
        try:
            seen = datetime.fromisoformat(stamp["at"])
            if seen.tzinfo is None or seen.utcoffset() is None:
                raise ValueError("NAIVE_SWING_MARK")
            seen = seen.astimezone(IST)
        except (ValueError, TypeError, KeyError) as exc:
            raise DonchianEntryError("SWING_MARK_TIMESTAMP_INVALID") from exc
        age = (clock - seen).total_seconds()
        if not 0 <= age <= 180 or seen.date() != clock.date():
            raise DonchianEntryError("SWING_MARK_STALE")
        marked = dec(stamp["price_inr"])
        if marked <= 0:
            raise DonchianEntryError("SWING_MARK_PRICE_INVALID")
        if name == order["ticker"]:
            if (pos.get("strategy_version") != CANDIDATES["swing"] or
                    pos.get("signal_id") != order.get("signal_id")):
                raise DonchianEntryError("SWING_REENTRY_VERSION_CONFLICT")
            marked = max(marked, px)
        value = marked * pos["quantity"]
        held_value += value
        if name == order["ticker"]:
            own_value = value
        if pos["sector"] == sector:
            sector_value += value
            sector_names.add(name)
        # Risk is based on the latest documented defensive stop, *not*
        # assumed flat because the position was already opened.
        entry = dec(pos.get("average_cost_inr"))
        existing_stop = dec(pos.get(
            "trailing_stop_inr", pos.get("stop_inr")))
        risk = max(Decimal(0), entry - existing_stop) * pos["quantity"]
        held_risk += risk
        if name == order["ticker"]:
            own_risk = max(risk, 2 * atr * pos["quantity"])

    cash = dec(state["cash_inr"])
    equity = cash + held_value - fee
    if equity <= 0:
        raise DonchianEntryError("SWING_POST_FEE_EQUITY_INVALID")
    pending_value = pending_sector = pending_risk = Decimal(0)
    pending_names = set()
    for pending in broker.pending(side="BUY"):
        if pending.get("id") == order["id"]:
            continue
        if (pending.get("source_strategy") != "swing" or
                pending.get("strategy_version") != CANDIDATES["swing"] or
                not isinstance(pending.get("sector"), str)):
            raise DonchianEntryError("SWING_UNVERIFIED_PENDING_BUY")
        remaining = pending["quantity"] - pending["filled_quantity"]
        if type(remaining) is not int or remaining < 1:
            raise DonchianEntryError("SWING_BAD_PENDING_QUANTITY")
        pending_names.add(pending["ticker"])
        pending_value += dec(pending["max_fill_price_inr"]) * remaining
        pending_risk += dec(pending["initial_risk_per_share_inr"]) * remaining
        if pending["sector"] == sector:
            sector_names.add(pending["ticker"])
            pending_sector += dec(pending["max_fill_price_inr"]) * remaining
    if len(held_names | pending_names | {order["ticker"]}) > MAX_HOLDINGS:
        return 0, "SWING_FILL_FIVE_SLOTS_EXCEEDED"
    if len(sector_names | {order["ticker"]}) > 2:
        return 0, "SWING_FILL_TWO_SECTOR_NAMES_EXCEEDED"
    per_nominal = 2 * atr
    per_stress = 5 * atr
    # Monetary exposure and risk allowances have different per-share units.
    shares = min(
        int(max(Decimal(0),
                (Decimal(".985") * equity - held_value - pending_value) / px)
            .to_integral_value(rounding=ROUND_FLOOR)),
        int(max(Decimal(0),
                (Decimal(".40") * equity - sector_value - pending_sector) / px)
            .to_integral_value(rounding=ROUND_FLOOR)),
        int(max(Decimal(0),
                (Decimal(".20") * equity - own_value) / px)
            .to_integral_value(rounding=ROUND_FLOOR)),
        int(max(Decimal(0),
                (Decimal(".05") * equity - held_risk - pending_risk) / per_nominal)
            .to_integral_value(rounding=ROUND_FLOOR)),
        int(max(Decimal(0),
                (Decimal(".01") * equity - own_risk) / per_nominal)
            .to_integral_value(rounding=ROUND_FLOOR)),
        int(max(Decimal(0),
                (Decimal(".025") * equity - own_risk * Decimal("2.5")) / per_stress)
            .to_integral_value(rounding=ROUND_FLOOR)),
    )
    if shares < 1:
        return 0, "SWING_FILL_EXPOSURE_OR_STOP_RISK_CAP"
    return min(requested, shares), "READY"
