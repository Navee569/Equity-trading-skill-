"""Stage 2 target-free, value-capped positional morning paper sizing."""
from __future__ import annotations
from decimal import Decimal, ROUND_FLOOR

from .auto_paper_broker import dec, money
from .paper_costs import fill_charges
from .positional_momentum import PROFILE, slots_for
from .strategy_contracts import contract


class MorningEntryError(ValueError):
    pass


def window_ok(now, bounds, side):
    # Ordinary Indian cash session is 09:15 to 15:30. The new profile does
    # not open positions on an unverified special session, but may process
    # protective SELLs during the verified continuous session.
    if not bounds or not bounds[0] <= now.time() < bounds[1]:
        return False
    # Session watcher restricts NORMAL NSE cash trading to the continuous
    # 15:15 CAS-safe cutoff. Some verified calendar sources report 15:30.
    # Both are normal; an observed SPECIAL session is never a new BUY day.
    normal = (bounds[0].strftime("%H:%M") == "09:15" and
              bounds[1].strftime("%H:%M") in ("15:15", "15:30"))
    if side == "SELL" and not normal:
        # Sell a pre-authorized EOD risk reduction during a verified special
        # continuous window; do not widen new BUY permission.
        return True
    if side == "BUY" and not normal:
        return False
    return "10:00" <= now.time().strftime("%H:%M") < "11:00"


def sizing(state, broker, plan, quote, current=None):
    """Do not spend pending sale proceeds; actual sector/value caps and fees."""
    from .overnight_paper import _policy
    if plan.get("strategy_version") != PROFILE:
        raise MorningEntryError("INVALID_POS_MOMENTUM_CONTRACT")
    if state.get("active_strategy_version") != PROFILE:
        raise MorningEntryError("POS_MOMENTUM_NOT_ACTIVE")
    if not isinstance(plan.get("sector"), str) or len(plan["sector"]) < 2:
        raise MorningEntryError("SECTOR_REQUIRED")
    if current and current.get("strategy_version") != PROFILE:
        raise MorningEntryError("MIXED_POSITION_STRATEGIES")
    from .swing_entry_session import _entry_spread_ok
    if not _entry_spread_ok(quote):
        raise MorningEntryError("POSITIONAL_SPREAD_UNVERIFIED")
    bid, ask, ltp = (dec(quote[k]) for k in ("bid", "ask", "price"))
    if bid <= 0 or ask < bid or ltp <= 0:
        raise MorningEntryError("INVALID_LEVEL1")
    policy = _policy(state)
    reference = dec(plan["reference_close"])
    if (reference <= 0 or
            abs(ltp / reference - 1) * 100 >
            dec(policy["max_gap_pct"])):
        raise MorningEntryError("POSITIONAL_NEXT_SESSION_GAP_TOO_WIDE")
    maximum = min(ask * Decimal("1.001"), ltp * Decimal("1.002"))
    expected = money(ask * (1 + dec(policy["slippage_bps_per_side"]) / 10000))
    if expected > maximum or maximum <= 0:
        raise MorningEntryError("NO_MARKETABLE_LIMIT_WITHIN_SLIPPAGE_CAP")
    available = dec(broker.available_cash())
    holdings = state["positions"]
    known = state.get("last_marks", {})
    held_value = Decimal(0)
    held_marks = {}
    sector_value = Decimal(0)
    sector_count = 0
    for p in holdings:
        stamp = known.get(p["ticker"], {})
        eod = (stamp.get("as_of") == plan["source_date"] and
               stamp.get("mark_kind") == "COMPLETED_EOD_BROKER_DAILY")
        live = (stamp.get("mark_kind") == "LIVE_INTRADAY_BROKER" and
                str(stamp.get("at", ""))[:10] == str(quote["time"])[:10] and
                stamp.get("provider") in ("UPSTOX", "FYERS"))
        if not (eod or live):
            raise MorningEntryError("EXPOSURE_MARK_UNAVAILABLE")
        quote_value = dec(stamp["price_inr"])
        if quote_value <= 0:
            raise MorningEntryError("INVALID_MARK_FOR_RISK_SIZING")
        value = quote_value * p["quantity"]
        held_marks[p["ticker"]] = value
        held_value += value
        if p.get("sector") == plan["sector"]:
            sector_value += value
            sector_count += 1
    equity = dec(state["cash_inr"]) + held_value
    positions = len(holdings)
    slots = slots_for(equity)
    # Pending BUYs already reserve a future portfolio slot. Without this
    # gate a series of separate orders could each pass the 5/10/15-slot
    # check before their fills and collectively exceed the portfolio limit.
    pending_buys = broker.pending(side="BUY")
    pending_new_tickers = {
        o["ticker"] for o in pending_buys
        if o.get("status") in ("PENDING", "PARTIAL")
        and o.get("ticker") not in held_marks
        and o.get("ticker") != plan["ticker"]
    }
    if current is None and positions + len(pending_new_tickers) >= slots:
        raise MorningEntryError("MAX_MOMENTUM_SLOTS_INCLUDING_PENDING")
    if current is None and sector_count >= 2:
        raise MorningEntryError("MAX_TWO_SECTOR_POSITIONS")
    own_value = (held_marks[current["ticker"]] if current
                 else Decimal(0))
    pending_value = sum((dec(o["max_fill_price_inr"]) *
                         (o["quantity"] - o["filled_quantity"])
                         for o in pending_buys), Decimal(0))
    same_sector_pending = sum(1 for o in pending_buys
                              if o.get("sector") == plan["sector"] and
                              o.get("ticker") != plan["ticker"])
    if current is None and sector_count + same_sector_pending >= 2:
        raise MorningEntryError("PENDING_SECTOR_RESERVATIONS")
    pending_sector_value = sum((dec(o["max_fill_price_inr"]) *
                                (o["quantity"] - o["filled_quantity"])
                                for o in pending_buys
                                if o.get("sector") == plan["sector"]), Decimal(0))
    room = min(
        equity * Decimal(".985") - held_value - pending_value,
        equity * Decimal(".40") - sector_value - pending_sector_value,
        min(equity * Decimal(".20"), equity / slots) - own_value,
        available - equity * Decimal(".015"),
    )
    allowed = max(0, int((room / maximum).to_integral_value(rounding=ROUND_FLOOR)))
    requested = plan["quantity"]
    if type(requested) is not int or requested < 1:
        raise MorningEntryError("INVALID_TARGET_QUANTITY")
    qty = min(requested, allowed)
    while qty > 0:
        fee = dec(fill_charges(state["overnight_cost_schedule"], "BUY",
                               money(expected * qty))["total_inr"])
        reserve_unit = money(expected + (fee + Decimal("2")) / qty + Decimal(".01"))
        reserve = money(qty * reserve_unit)
        stop = money(expected * Decimal(".8"))
        initial_risk = money(qty * (expected - stop) + fee + Decimal("1"))
        if reserve <= available and reserve <= room:
            return qty, (reserve_unit, reserve, initial_risk, maximum), "READY"
        qty -= 1
    return 0, None, "POS_MOMENTUM_CASH_OR_CONCENTRATION_LIMIT"


def terminal_exit(state, position, now, broker, reason="EOD_STRUCTURAL_STOP",
                  *, quantity=None, evidence_date=None):
    """Queue EOD-authorized SELL, never a tick-derived structural stop."""
    if position.get("strategy_version") != PROFILE:
        raise MorningEntryError("NOT_A_MOMENTUM_HOLDING")
    qty = position["quantity"] if quantity is None else quantity
    if type(qty) is not int or not 1 <= qty <= position["quantity"]:
        raise MorningEntryError("INVALID_EOD_SELL_QUANTITY")
    if broker.pending(position["ticker"], "SELL"):
        pending = broker.pending(position["ticker"], "SELL")[0]
        if (pending.get("source_strategy") != "positional" or
                pending.get("strategy_version") != PROFILE):
            raise MorningEntryError("CROSS_VERSION_PENDING_SELL_CONFLICT")
        terminal = {"EOD_STRUCTURAL_STOP", "EOD_MEMBERSHIP_EXIT",
                    "EOD_SURVEILLANCE_EXIT"}
        if reason in terminal and pending.get("reason") == "EOD_REGIME_TRIM":
            # A newly confirmed full structural exit outranks a partially
            # completed previous risk-off reduction. Cancel the remainder
            # first and submit against only shares actually still held.
            broker.cancel(pending, now, "STRUCTURAL_EOD_EXIT_SUPERSEDES_TRIM")
        elif pending.get("reason") in terminal:
            return pending  # never downgrade an outstanding terminal exit
        elif pending.get("reason") == reason:
            remaining = pending["quantity"] - pending["filled_quantity"]
            if remaining >= qty:
                return pending
            # Verified daily risk has increased. Cancel only the still
            # unfilled remainder; an already recorded partial fill stays
            # immutable and the next order covers only still-held shares.
            if reason in ("EOD_REGIME_TRIM", "EOD_SECTOR_TRIM"):
                broker.cancel(pending, now, "LATER_EOD_RISK_SUPERSEDES_REMAINDER")
            else:
                raise MorningEntryError("CONFLICTING_INCOMPLETE_EOD_SELL")
        elif (pending.get("reason") in ("EOD_REGIME_TRIM", "EOD_SECTOR_TRIM")
              and reason in ("EOD_REGIME_TRIM", "EOD_SECTOR_TRIM")):
            broker.cancel(pending, now, "LATER_EOD_RISK_POLICY_SUPERSEDES_REMAINDER")
        elif (reason in ("EOD_STRUCTURAL_STOP", "EOD_MEMBERSHIP_EXIT",
                        "EOD_SURVEILLANCE_EXIT") and
              (pending.get("reason") in ("EOD_REGIME_TRIM", "EOD_SECTOR_TRIM")
               or str(pending.get("reason", "")).startswith("POSITIONAL_MONTHLY_"))):
            # A full mandatory exit must supersede a smaller risk-off trim
            # or old monthly rebalance SELL, including after partial fills.
            broker.cancel(pending, now, "TERMINAL_EOD_EXIT_OVERRIDES_PARTIAL_SELL")
        elif (pending.get("reason") in (
                "EOD_STRUCTURAL_STOP", "EOD_MEMBERSHIP_EXIT",
                "EOD_SURVEILLANCE_EXIT") and
              reason in ("EOD_REGIME_TRIM", "EOD_SECTOR_TRIM")):
            return pending  # an active full exit already dominates a trim
        else:
            raise MorningEntryError("CONFLICTING_INCOMPLETE_EOD_SELL")
    if reason in ("EOD_REGIME_TRIM", "EOD_SECTOR_TRIM") and not evidence_date:
        raise MorningEntryError("DATED_RISK_OFF_EOD_PROOF_REQUIRED")
    # A daily risk-off reduction may recur after partial fills or renewed
    # equity drift. Its intent must be unique per proven EOD session, while
    # full structural exits remain one-way for the life of this holding.
    event_key = (reason + "|" + evidence_date if reason in ("EOD_REGIME_TRIM", "EOD_SECTOR_TRIM")
                 else reason)
    order_id = ("POSITIONALM|" + position["signal_id"] + "|" +
                event_key + "|" + position["opened_at"])
    if any(o.get("id") == order_id for o in state["orders"]):
        raise MorningEntryError("TERMINAL_EXIT_ALREADY_RECORDED")
    return broker.submit({
        "id": order_id, "ticker": position["ticker"],
        "instrument_id": position["instrument_id"],
        "signal_id": position["signal_id"], "side": "SELL",
        "quantity": qty, "reserved_inr": 0.0,
        "source_strategy": "positional", "reason": reason,
        "risk_fingerprint": order_id,
        "execution_model": "MARKET_HOURS_PAPER_DEPTH",
        "trigger_evidence_kind": "COMPLETED_EOD_ONLY",
        "trigger_evidence_at": evidence_date or now.date().isoformat(),
    }, now)
