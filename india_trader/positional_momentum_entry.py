"""Stage 2 target-free, value-capped positional morning paper sizing."""
from __future__ import annotations
from decimal import Decimal, ROUND_FLOOR
from datetime import datetime

from .auto_paper_broker import dec, money
from .stage5_paper_fee_bridge import anticipated_fees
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
    # The broker models prices in paise. Compare both sides at that same
    # currency precision; a rounded fill must not be rejected against an
    # unrounded sub-paisa limit calculated from the identical 10-bps price.
    maximum = min(money(ask * Decimal("1.001")),
                  money(ltp * Decimal("1.002")))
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
        fee = dec(anticipated_fees(
            state, "positional", PROFILE, "BUY", plan["ticker"],
            qty, maximum, datetime.fromisoformat(quote["time"]),
            state["overnight_cost_schedule"])["total_inr"])
        reserve_unit = money(expected + (fee + Decimal("2")) / qty + Decimal(".01"))
        reserve = money(qty * reserve_unit)
        stop = money(expected * Decimal(".8"))
        initial_risk = money(qty * (expected - stop) + fee + Decimal("1"))
        if reserve <= available and reserve <= room:
            return qty, (reserve_unit, reserve, initial_risk, maximum), "READY"
        qty -= 1
    return 0, None, "POS_MOMENTUM_CASH_OR_CONCENTRATION_LIMIT"



def fill_room(state, broker, order, now, quote, price, requested, *,
              session_root=".", fee_budget=0):
    """Re-admit EACH candidate BUY partial fill against current marked risk.

    Order submission is not a durable permission to consume a sector/slot
    budget. This gate is called under the already-held paper ledger lock,
    immediately before any cash, share, fee, or event mutation. It returns
    the whole-share quantity still permitted at this instant. Existing
    legacy positions are counted but never relabelled or liquidated.
    """
    from datetime import datetime
    from .core import IST
    from .market_scanner import session as exchange_session

    if (state.get("account_kind") != "OVERNIGHT_PAPER" or
            state.get("overnight_strategy") != "positional" or
            state.get("mode") != "PAPER_ONLY" or
            state.get("orders_possible") is not False or
            state.get("active_strategy_version") != PROFILE or
            order.get("source_strategy") != "positional" or
            order.get("strategy_version") != PROFILE or
            order.get("execution_model") != "NEXT_SESSION_INTRADAY_PAPER"):
        raise MorningEntryError("UNTRUSTED_MOMENTUM_FILL_CONTRACT")
    if (order.get("side") != "BUY" or
            type(requested) is not int or requested < 1 or
            not isinstance(order.get("sector"), str) or
            len(order["sector"].strip()) < 2):
        raise MorningEntryError("INVALID_MOMENTUM_FILL_REQUEST")
    if now.tzinfo is None or now.utcoffset() is None:
        raise MorningEntryError("MOMENTUM_FILL_CLOCK_UNVERIFIED")
    clock = now.astimezone(IST)
    from .market_session_runtime import current_window
    witness = current_window(clock.date(), root=session_root, now=clock)
    if (not isinstance(witness, dict) or witness.get("kind") != "NORMAL"):
        raise MorningEntryError("MOMENTUM_FILL_REQUIRES_FRESH_NORMAL_PROOF")
    if not window_ok(clock, exchange_session(
            clock.date(), now=clock, root=session_root), "BUY"):
        raise MorningEntryError("MOMENTUM_FILL_OUTSIDE_VERIFIED_MORNING_WINDOW")
    if quote.get("ticker") != order.get("ticker") or quote.get(
            "provider") not in ("UPSTOX", "FYERS"):
        raise MorningEntryError("MOMENTUM_FILL_QUOTE_IDENTITY_INVALID")
    executable = dec(price)
    if executable <= 0:
        raise MorningEntryError("MOMENTUM_FILL_PRICE_INVALID")

    # A stale last mark is not proof that current portfolio concentration
    # is acceptable. Require a fresh intraday mark for existing positions;
    # no estimate based on yesterday's potentially stale close.
    marks = state.get("last_marks", {})
    if not isinstance(marks, dict):
        raise MorningEntryError("MOMENTUM_MARKS_UNAVAILABLE")
    by_ticker = {}
    cash = dec(state["cash_inr"])
    projected_fee = dec(fee_budget)
    if projected_fee < 0 or projected_fee > cash:
        raise MorningEntryError("INVALID_PROJECTED_MOMENTUM_CHARGES")
    total_held = Decimal(0)
    sector_held = Decimal(0)
    own_held = Decimal(0)
    sector_names = set()
    for position in state["positions"]:
        ticker = position["ticker"]
        if ticker in by_ticker:
            raise MorningEntryError("DUPLICATE_HELD_MOMENTUM_TICKER")
        qty = position.get("quantity")
        if type(qty) is not int or qty < 1:
            raise MorningEntryError("MOMENTUM_HOLDING_QUANTITY_INVALID")
        sector = position.get("sector")
        if not isinstance(sector, str) or len(sector.strip()) < 2:
            raise MorningEntryError("MOMENTUM_HELD_SECTOR_UNVERIFIED")
        stamp = marks.get(ticker)
        if not isinstance(stamp, dict) or (
                stamp.get("mark_kind") != "LIVE_INTRADAY_BROKER" or
                stamp.get("provider") not in ("UPSTOX", "FYERS")):
            raise MorningEntryError("FILL_TIME_LIVE_EXPOSURE_MARK_REQUIRED")
        try:
            timestamp = datetime.fromisoformat(stamp["at"])
            if timestamp.tzinfo is None or timestamp.utcoffset() is None:
                raise ValueError("NAIVE_MARK_TIME")
            observed = timestamp.astimezone(IST)
        except (KeyError, ValueError, TypeError, AttributeError) as exc:
            raise MorningEntryError("FILL_TIME_EXPOSURE_MARK_TIME_INVALID") from exc
        age = (clock - observed).total_seconds()
        if not 0 <= age <= 180 or observed.date() != clock.date():
            raise MorningEntryError("FILL_TIME_EXPOSURE_MARK_STALE")
        marked = dec(stamp["price_inr"])
        if marked <= 0:
            raise MorningEntryError("FILL_TIME_EXPOSURE_MARK_PRICE_INVALID")
        # Value our own already-held shares at the latest executable BUY
        # price to avoid understating an intra-session upside move.
        if ticker == order["ticker"]:
            marked = max(marked, executable)
        value = marked * qty
        by_ticker[ticker] = position
        total_held += value
        if sector == order["sector"]:
            sector_held += value
            sector_names.add(ticker)
        if ticker == order["ticker"]:
            if position.get("strategy_version") != PROFILE or (
                    position.get("signal_id") != order.get("signal_id")):
                raise MorningEntryError("CROSS_VERSION_MOMENTUM_FILL")
            own_held = value

    # The booked fee will reduce cash and therefore the denominator of
    # every hard percentage limit. Evaluate that post-fill equity now.
    equity = cash + total_held - projected_fee
    slots = slots_for(equity)
    others = [p for p in broker.pending(side="BUY")
              if p.get("id") != order["id"]]
    other_tickers = set()
    other_notional = Decimal(0)
    other_sector_notional = Decimal(0)
    for pending in others:
        # All pending entries consume capacity until filled or cancelled.
        if (pending.get("source_strategy") != "positional" or
                pending.get("strategy_version") != PROFILE or
                not isinstance(pending.get("sector"), str) or
                len(pending["sector"].strip()) < 2):
            raise MorningEntryError("UNVERIFIED_PENDING_FILL_RESERVATIONS")
        outstanding = pending["quantity"] - pending["filled_quantity"]
        if type(outstanding) is not int or outstanding < 1:
            raise MorningEntryError("INVALID_PENDING_FILL_REMAINDER")
        upper = dec(pending["max_fill_price_inr"])
        if upper <= 0:
            raise MorningEntryError("INVALID_PENDING_FILL_PRICE")
        reserved_value = upper * outstanding
        other_notional += reserved_value
        other_tickers.add(pending["ticker"])
        if pending["sector"] == order["sector"]:
            other_sector_notional += reserved_value
            sector_names.add(pending["ticker"])

    future_names = set(by_ticker) | other_tickers | {order["ticker"]}
    if len(future_names) > slots:
        return 0, "FILL_TIME_PORTFOLIO_SLOTS_EXCEEDED"
    if len(sector_names | {order["ticker"]}) > 2:
        return 0, "FILL_TIME_SECTOR_NAME_LIMIT"
    # Pending SELLS do not release any capacity; only actual fills do.
    remaining = min(
        equity * Decimal(".985") - total_held - other_notional,
        equity * Decimal(".40") - sector_held - other_sector_notional,
        min(equity * Decimal(".20"), equity / slots) - own_held,
    )
    # Do not count the current order's still-unfilled reservation as an
    # independent second position. Future partials are rechecked anew.
    count = max(0, int((remaining / executable).to_integral_value(
        rounding=ROUND_FLOOR)))
    if count < 1:
        return 0, "FILL_TIME_CONCENTRATION_CAP"
    return min(requested, count), "READY"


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
        "strategy_version": PROFILE,
        "source_strategy": "positional", "reason": reason,
        "strategy_version": PROFILE,
        "risk_fingerprint": order_id,
        "execution_model": "MARKET_HOURS_PAPER_DEPTH",
        "trigger_evidence_kind": "COMPLETED_EOD_ONLY",
        "trigger_evidence_at": evidence_date or now.date().isoformat(),
    }, now)
