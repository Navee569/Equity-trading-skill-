"""F01: one Stage-5 Upstox fee calculator for new Gemini PAPER orders.

This is an additive execution-fee *marker*, not a migration of stored
strategy/cost policy contracts (F02). The old ledger schedule, historical
charges, fills, positions, and pre-upgrade pending orders are never repriced.
All use of the new formula delegates to gemini_costs_stage5._calc, exactly
the same calculation used by chronological replay and fee reconciliation.
"""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from .gemini_costs_stage5 import (
    POLICY, SCHEDULE, D, rup, _calc, _checked_schedule, _time,
    CostEvidenceError,
)
from .strategy_contracts import uses_stage5_profile, CANDIDATES, horizon_for_ledger

EFFECTIVE = date(2026, 3, 1)
EVENT_FIELD = "stage5_execution_fee_policy"


def _paper(state):
    if (not isinstance(state, dict) or state.get("mode") != "PAPER_ONLY" or
            state.get("orders_possible") is not False or
            not isinstance(state.get("events"), list)):
        raise CostEvidenceError("STAGE5_REQUIRES_INTACT_PAPER_LEDGER")


def mark_new_order(state, order, when):
    """Pin policy once at SUBMISSION, never change an existing pending order.

    Unmarked orders from before this feature preserve the ledger's historical
    schedule on every later partial fill. A later SELL is a distinct order and
    can use the current policy without rewriting the position's BUY fees.
    """
    horizon = horizon_for_ledger(state)
    if EVENT_FIELD in order:
        raise CostEvidenceError("EXTERNALLY_SUPPLIED_EFFECTIVE_FEE_MARKER")
    # Leave the legacy submit contract byte-for-byte identical: this F01
    # safety check is intentionally scoped to new Gemini orders only.
    if not uses_stage5_profile(horizon, order.get("strategy_version")):
        return order
    _paper(state)
    timestamp = when.isoformat() if isinstance(when, datetime) else when
    at = _time(timestamp)
    if at.date() >= EFFECTIVE:
        order[EVENT_FIELD] = POLICY
    return order


def _prior(state, *, order_id, ticker, side, product, when):
    """Gather only posted fills under the same account's ledger lock.

    DP is a demat-account/scrip/day charge: any previously booked DP for the
    same scrip on this account, even under the old cost version, blocks a
    second DP estimate. It is not a per-order, per-fill charge.
    """
    prior_notional = Decimal(0)
    dp_paid = False
    for row in state["events"]:
        if not isinstance(row, dict) or row.get("kind") != "SIMULATED_FILL":
            continue
        if row.get("order_id") == order_id and order_id is not None:
            if row.get(EVENT_FIELD) != POLICY:
                raise CostEvidenceError("FEE_MODEL_CHANGED_WITHIN_EXISTING_ORDER")
            if row.get("ticker") != ticker:
                raise CostEvidenceError("FEE_ORDER_TICKER_CHANGED")
            prior_at = _time(row.get("at"))
            if prior_at > when:
                raise CostEvidenceError("FUTURE_BOOKED_FILL_IN_PAPER_LEDGER")
            quantity = row.get("quantity")
            if type(quantity) is not int or quantity <= 0:
                raise CostEvidenceError("INVALID_PREVIOUS_PARTIAL_FILL")
            gross = rup(D(quantity) * D(row.get("fill_price_inr")))
            if abs(gross - D(row.get("notional_inr"))) > Decimal(".01"):
                raise CostEvidenceError("PRIOR_NOTIONAL_DOES_NOT_RECONCILE")
            prior_notional += gross
        if product == "D" and side == "SELL" and row.get("ticker") == ticker:
            recorded = _time(row.get("at"))
            if recorded > when:
                if order_id is not None:
                    raise CostEvidenceError("FUTURE_DELIVERY_SELL_IN_PAPER_LEDGER")
                # A broker quote used for a PREVIEW may predate another
                # same-day fill already saved in the ledger. Charging the
                # full DP is a safe overestimate; never reject a protective
                # order or silently assume a future quote timestamp.
                continue
            if recorded.date() == when.date():
                amounts = row.get("charges")
                if not isinstance(amounts, dict):
                    # An old legacy SELL may predate component-level charge
                    # telemetry. Never refuse an otherwise safe protective
                    # SELL for this reason: assume no DP was paid and charge
                    # the full current DP conservatively. It remains a paper
                    # estimate, not a claim of contract-note reconciliation.
                    continue
                dp = D(amounts.get("dp_inr", 0))
                if dp < 0:
                    raise CostEvidenceError("NEGATIVE_HISTORICAL_DP_CHARGE")
                dp_paid = dp_paid or dp > 0
    return prior_notional, dp_paid


def modeled_fees(state, horizon, side, ticker, quantity, price, when,
                 *, order_id=None):
    """Preview or post EXACT Stage-5 components; no state mutation.

    Pass a stable order_id only for an already submitted Stage-5 order.
    A new order's estimate has no preceding brokerage, while partial fills
    of that order accumulate notional before applying the brokerage cap.
    """
    _paper(state)
    if (horizon not in CANDIDATES or side not in ("BUY", "SELL") or
            not isinstance(ticker, str) or not ticker.endswith(".NS") or
            type(quantity) is not int or quantity < 1):
        raise CostEvidenceError("INVALID_STAGE5_PAPER_FILL_IDENTITY")
    if order_id is not None and (not isinstance(order_id, str) or not order_id):
        raise CostEvidenceError("INVALID_STAGE5_PAPER_ORDER_ID")
    observed = _time(when.isoformat() if isinstance(when, datetime) else when)
    if observed.date() < EFFECTIVE:
        raise CostEvidenceError("UPSTOX_TARIFF_NOT_EFFECTIVE_AT_FILL_TIME")
    if D(price) <= 0:
        raise CostEvidenceError("NONPOSITIVE_STAGE5_PAPER_PRICE")
    _checked_schedule(SCHEDULE)
    product = "I" if horizon == "intraday" else "D"
    # F02 will handle contract identity migration; the actual fill's marker
    # is authoritative for new Stage-5 fees, not an old policy name.
    preceding, dp_paid = _prior(
        state, order_id=order_id, ticker=ticker,
        side=side, product=product, when=observed)
    pseudo = {"ticker": ticker, "side": side, "product": product,
              "quantity": quantity, "price_inr": str(rup(price))}
    return _calc(pseudo, preceding, dp_paid, SCHEDULE)


def executed_order_fees(state, order, quantity, price, when, legacy_schedule,
                        *, prior_brokerage=0, prior_notional=0, first_fill=True,
                        fallback_bps=None, fallback_fixed=None):
    """Select immutable order-level schedule for an ACTUAL simulated fill."""
    marker = order.get(EVENT_FIELD)
    if marker is not None and marker != POLICY:
        raise CostEvidenceError("UNKNOWN_EFFECTIVE_PAPER_FEE_POLICY")
    if marker == POLICY:
        horizon = horizon_for_ledger(state)
        if not uses_stage5_profile(horizon, order.get("strategy_version")):
            raise CostEvidenceError("NEW_FEE_POLICY_ON_LEGACY_STRATEGY")
        return modeled_fees(
            state, horizon, order["side"], order["ticker"],
            quantity, price, when, order_id=order["id"])
    gross = rup(D(price) * D(quantity))
    if legacy_schedule is not None:
        from .paper_costs import fill_charges
        return fill_charges(legacy_schedule, order["side"], gross,
                            prior_brokerage, first_fill, prior_notional)
    if fallback_bps is None or fallback_fixed is None:
        raise CostEvidenceError("MISSING_LEGACY_PAPER_COST_SCHEDULE")
    fee = rup(gross * D(fallback_bps) / 10000 + D(fallback_fixed))
    return {"other_inr": float(fee), "total_inr": float(fee)}


def anticipated_fees(state, horizon, version, side, ticker, quantity, price,
                     when, legacy_schedule, *, order_id=None,
                     existing_order=None):
    """One cost model for fresh orders AND previously pending exit estimates.

    An older unmarked SELL continues its original schedule, including its
    previous per-order partial-fill brokerage. A marked Stage5 SELL charges
    only the remaining incremental brokerage/DP amounts. No order/ledger
    is ever mutated by a preview.
    """
    at = _time(when.isoformat() if isinstance(when, datetime) else when)
    if existing_order is not None:
        if (not isinstance(existing_order, dict) or
                existing_order.get("ticker") != ticker or
                existing_order.get("side") != side or
                existing_order.get("strategy_version") != version or
                existing_order.get("status") not in ("PENDING", "PARTIAL") or
                not isinstance(existing_order.get("id"), str)):
            raise CostEvidenceError("PENDING_ORDER_AND_EXIT_ESTIMATE_MISMATCH")
        marker = existing_order.get(EVENT_FIELD)
        if marker not in (None, POLICY):
            raise CostEvidenceError("UNKNOWN_PENDING_ORDER_FEE_POLICY")
        if marker == POLICY:
            return modeled_fees(state, horizon, side, ticker, quantity, price,
                                at, order_id=existing_order["id"])
        if legacy_schedule is None:
            raise CostEvidenceError("OLD_PENDING_ORDER_COST_SCHEDULE_MISSING")
        from .paper_costs import fill_charges
        history = [e for e in state.get("events", [])
                   if isinstance(e, dict) and e.get("kind") == "SIMULATED_FILL"
                   and e.get("order_id") == existing_order["id"]]
        prior_brokerage = sum((D(e.get("charges", {}).get("brokerage_inr", 0))
                              for e in history), Decimal(0))
        prior_notional = sum((D(e["notional_inr"]) for e in history),
                             Decimal(0))
        return fill_charges(
            legacy_schedule, side, rup(D(price)*D(quantity)),
            prior_brokerage, not history, prior_notional)
    if order_id is not None:
        raise CostEvidenceError("ORDER_ID_REQUIRES_VERIFIED_PENDING_ORDER")
    if uses_stage5_profile(horizon, version) and at.date() >= EFFECTIVE:
        return modeled_fees(state, horizon, side, ticker, quantity, price, at)
    if legacy_schedule is None:
        raise CostEvidenceError("LEGACY_FEE_SCHEDULE_REQUIRED")
    from .paper_costs import fill_charges
    return fill_charges(legacy_schedule, side, rup(D(price)*D(quantity)))
