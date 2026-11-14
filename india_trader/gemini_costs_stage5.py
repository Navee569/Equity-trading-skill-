"""Stage 5 independent, versioned Upstox NSE cash fee model.

Research/paper comparison only. Existing ledgers are never repriced or mutated.
Published 2026 tariffs are estimates until account contract-note reconciliation.
"""
from __future__ import annotations

from datetime import datetime, date
from decimal import Decimal, ROUND_HALF_UP
from copy import deepcopy
import hashlib
import json

from .core import IST

POLICY = "upstox-nse-cash-2026-03-v1"
PROVENANCE = "https://upstox.com/brokerage-charges/"
# Upstox does not publish a mutually consistent IPFT calculation on every
# price page. Explicitly model zero pending a dated contract-note reconciliation.
SCHEDULE = {
    "policy": POLICY, "effective_from": "2026-03-01",
    "exchange_bps": "0.307", "sebi_bps": "0.01",
    "ipft_bps": "0", "gst_pct": "18", "dp_sell_inr": "20",
    "brokerage_cap_inr": "20",
    "intraday_brokerage_bps": "10",
    "delivery_brokerage_pct_cap": "2.5",
    "intraday_stt_sell_bps": "2.5",
    "delivery_stt_bps": "10",
    "intraday_stamp_buy_bps": "0.3",
    "delivery_stamp_buy_bps": "1.5",
    "source": PROVENANCE, "contract_note_reconciled": False,
}
REQUIRED = frozenset(("fill_id", "order_id", "ticker", "product", "side",
                      "timestamp", "quantity", "price_inr"))


class CostEvidenceError(ValueError):
    pass


def D(value):
    try:
        if isinstance(value, bool):
            raise ValueError()
        result = Decimal(str(value))
        if not result.is_finite():
            raise ValueError()
        return result
    except (ValueError, TypeError, ArithmeticError) as exc:
        raise CostEvidenceError("NON_FINITE_COST_INPUT") from exc


def rup(value):
    return D(value).quantize(Decimal(".01"), rounding=ROUND_HALF_UP)


def _time(stamp):
    try:
        result = datetime.fromisoformat(stamp)
        if result.tzinfo is None or result.utcoffset() is None:
            raise ValueError()
        return result.astimezone(IST)
    except (ValueError, TypeError) as exc:
        raise CostEvidenceError("NAIVE_OR_INVALID_FILL_TIMESTAMP") from exc


def _checked_schedule(schedule):
    if not isinstance(schedule, dict) or schedule.get("policy") != POLICY:
        raise CostEvidenceError("UNRECOGNIZED_COST_POLICY")
    if schedule.get("source") != PROVENANCE or schedule.get("effective_from") != "2026-03-01":
        raise CostEvidenceError("MISSING_COST_SOURCE_PROVENANCE")
    for key in ("exchange_bps", "sebi_bps", "ipft_bps", "gst_pct",
                "dp_sell_inr", "brokerage_cap_inr", "intraday_brokerage_bps",
                "delivery_brokerage_pct_cap", "intraday_stt_sell_bps",
                "delivery_stt_bps", "intraday_stamp_buy_bps",
                "delivery_stamp_buy_bps"):
        if not 0 <= D(schedule.get(key)) <= 100:
            raise CostEvidenceError("INVALID_TARIFF_FIELD_" + key)
    return schedule


def _checked_fill(row, *, counterfactual=False):
    if not isinstance(row, dict) or set(row) != REQUIRED:
        raise CostEvidenceError("INVALID_FILL_SCHEMA")
    stamp = _time(row["timestamp"])
    if stamp.date() < date(2026, 3, 1) and not counterfactual:
        raise CostEvidenceError("TARIFF_NOT_EFFECTIVE_FOR_HISTORICAL_FILL")
    if row["product"] not in ("I", "D") or row["side"] not in ("BUY", "SELL"):
        raise CostEvidenceError("UNSUPPORTED_MARKET_OR_PRODUCT")
    if not all(isinstance(row[k], str) and 1 <= len(row[k]) <= 120 for k in
               ("fill_id", "order_id", "ticker")):
        raise CostEvidenceError("BAD_ORDER_OR_SYMBOL_ID")
    if type(row["quantity"]) is not int or row["quantity"] <= 0 or D(row["price_inr"]) <= 0:
        raise CostEvidenceError("INVALID_QUANTITY_OR_PRICE")
    if not row["ticker"].endswith(".NS"):
        raise CostEvidenceError("NOT_NSE_EQUITY")
    return stamp


def _prior(history, fill):
    for prior in history:
        if prior["fill_id"] == fill["fill_id"]:
            if any(prior[k] != fill[k] for k in REQUIRED):
                raise CostEvidenceError("CONFLICTING_DUPLICATE_FILL_ID")
            return "DUPLICATE", Decimal(0), False
    related = [r for r in history if r["order_id"] == fill["order_id"]]
    if any(r["side"] != fill["side"] or r["product"] != fill["product"] or
           r["ticker"] != fill["ticker"] for r in related):
        raise CostEvidenceError("ORDER_ID_REUSED_WITH_DIFFERENT_IDENTITY")
    prior_notional = sum((D(r["quantity"])*D(r["price_inr"]) for r in related), Decimal(0))
    day = _time(fill["timestamp"]).date()
    dp_paid = any(r["product"] == "D" and r["side"] == "SELL" and
                  r["ticker"] == fill["ticker"] and
                  _time(r["timestamp"]).date() == day for r in history)
    return "NEW", prior_notional, dp_paid


def _brokerage(total, product, schedule):
    cap = D(schedule["brokerage_cap_inr"])
    if product == "I":
        return min(cap, rup(total*D(schedule["intraday_brokerage_bps"])/10000))
    # Ordinary Upstox delivery: Rs 20 per executed order, subject to 2.5%
    # small-order cap. Promotions/account tariffs require a separate version.
    return min(cap, rup(total*D(schedule["delivery_brokerage_pct_cap"])/100))


def _calc(fill, preceding_notional, dp_paid, schedule):
    gross = rup(D(fill["quantity"])*D(fill["price_inr"]))
    total = rup(preceding_notional + gross)
    brokerage = rup(_brokerage(total, fill["product"], schedule) -
                    _brokerage(preceding_notional, fill["product"], schedule))
    stt_bps = (D(schedule["delivery_stt_bps"]) if fill["product"] == "D" else
               D(schedule["intraday_stt_sell_bps"]) if fill["side"] == "SELL" else Decimal(0))
    stamp_bps = (D(schedule["delivery_stamp_buy_bps"]) if fill["product"] == "D" else
                 D(schedule["intraday_stamp_buy_bps"])) if fill["side"] == "BUY" else Decimal(0)
    exchange = rup(gross*D(schedule["exchange_bps"])/10000)
    sebi = rup(gross*D(schedule["sebi_bps"])/10000)
    ipft = rup(gross*D(schedule["ipft_bps"])/10000)
    dp = D(schedule["dp_sell_inr"]) if (
        fill["product"] == "D" and fill["side"] == "SELL" and not dp_paid) else Decimal(0)
    gst = rup((brokerage + exchange + dp + ipft)*D(schedule["gst_pct"])/100)
    parts = {"brokerage_inr": brokerage, "stt_inr": rup(gross*stt_bps/10000),
             "exchange_inr": exchange, "sebi_inr": sebi, "ipft_inr": ipft,
             "stamp_inr": rup(gross*stamp_bps/10000), "dp_inr": rup(dp),
             "gst_inr": gst}
    parts["total_inr"] = rup(sum(parts.values(), Decimal(0)))
    return {k: float(v) for k, v in parts.items()}


def apply_fill(history, fill, schedule=None, *, counterfactual=False):
    """Idempotent, side-effect-free fee-book replay.

    Returned rows include each immutable input fill plus its fee model identity.
    Caller atomically persists updated rows in its *independent* paper book.
    Never rewrite earlier ledger events or a historical contract-note version.
    """
    schedule = _checked_schedule(SCHEDULE if schedule is None else schedule)
    _checked_fill(fill, counterfactual=counterfactual)
    if not isinstance(history, list):
        raise CostEvidenceError("INVALID_FEE_HISTORY")
    for item in history:
        # Each fill keeps its own historically dated tariff scenario.
        # A study spanning March 2026 must not reprice or reject earlier
        # counterfactual records because the next fill is post-effective.
        original_date = _time(item["timestamp"]).date()
        historical = original_date < date(2026, 3, 1)
        _checked_fill({k: item[k] for k in REQUIRED}, counterfactual=historical)
        expected_scenario = ("RETROSPECTIVE_2026_TARIFF" if historical
                             else "2026_PUBLIC_TARIFF_ESTIMATE")
        if (item.get("cost_policy_version") != POLICY or
                item.get("cost_scenario") != expected_scenario):
            raise CostEvidenceError("MIXED_OR_MISDATED_COST_POLICY_WITHIN_FEE_BOOK")
    kind, previous, dp_paid = _prior(history, fill)
    if kind == "DUPLICATE":
        existing = next(r for r in history if r["fill_id"] == fill["fill_id"])
        return deepcopy(history), deepcopy(existing["charges"]), False
    charges = _calc(fill, previous, dp_paid, schedule)
    doc = {**deepcopy(fill), "cost_policy_version": POLICY,
           "cost_scenario": ("RETROSPECTIVE_2026_TARIFF" if counterfactual
                             else "2026_PUBLIC_TARIFF_ESTIMATE"), "charges": charges}
    return deepcopy(history) + [doc], charges, True


def book_digest(history):
    return hashlib.sha256(json.dumps(history, sort_keys=True, separators=(",", ":"),
                                     allow_nan=False).encode("utf-8")).hexdigest()


def reconcile_contract_note(book, actual, tolerance_inr="0.01"):
    """Explicit audit only; no automatic account switch on estimated fees."""
    if not isinstance(actual, dict) or not isinstance(book, list):
        raise CostEvidenceError("INVALID_CONTRACT_NOTE_COMPARISON")
    predicted = rup(sum((D(r["charges"]["total_inr"]) for r in book), Decimal(0)))
    observed = rup(actual.get("total_fees_inr"))
    difference = rup(predicted - observed)
    return {"status": "MATCH" if abs(difference) <= D(tolerance_inr) else "MISMATCH",
            "predicted_inr": float(predicted), "observed_inr": float(observed),
            "difference_inr": float(difference), "fee_book_sha256": book_digest(book),
            "cost_policy_version": POLICY, "source": PROVENANCE}
