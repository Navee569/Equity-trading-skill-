"""F01 authored regression fixtures; execution/QA remains delegated to Codex.

Pure paper-only tests. They never contact Upstox, run a worker, access
deployment state, or overwrite an account ledger.
"""
from datetime import datetime, timedelta

import pytest

from india_trader.auto_paper_broker import LocalPaperBroker
from india_trader.core import IST
from india_trader.gemini_costs_stage5 import (
    POLICY, CostEvidenceError, apply_fill,
)
from india_trader.overnight_paper import DELIVERY_SCHEDULE
from india_trader.paper_costs import fill_charges
from india_trader.stage5_paper_fee_bridge import (
    EVENT_FIELD, anticipated_fees, executed_order_fees,
)
from india_trader.strategy_contracts import CANDIDATES, LEGACY

AT = datetime(2026, 11, 16, 10, 30, tzinfo=IST)


def state(horizon):
    doc = {
        "mode": "PAPER_ONLY", "orders_possible": False, "events": [],
        "orders": [], "positions": [], "cash_inr": 100000.0,
        "active_strategy_version": CANDIDATES[horizon],
    }
    if horizon != "intraday":
        doc.update({"account_kind": "OVERNIGHT_PAPER",
                    "overnight_strategy": horizon,
                    "portfolio_id": "overnight-" + horizon})
    return doc


def submitted(horizon, side, ticker="TEST.NS", oid="paper-1"):
    return {
        "id": oid, "ticker": ticker, "side": side, "quantity": 10,
        "reserved_inr": 0.0 if side == "SELL" else 2000.0,
        "strategy_version": CANDIDATES[horizon],
        "source_strategy": horizon,
        "execution_model": ("INTRADAY_ORB_GEMINI_PAPER" if horizon == "intraday"
                            else "NEXT_SESSION_INTRADAY_PAPER"),
    }


def post(doc, order, qty, price, at=AT):
    """Create a synthetic, internally reconciled Stage-5 paper fill event."""
    parts = executed_order_fees(
        doc, order, qty, price, at, DELIVERY_SCHEDULE,
        prior_brokerage=0, prior_notional=0, first_fill=False)
    doc["events"].append({
        "kind": "SIMULATED_FILL", "order_id": order["id"],
        "ticker": order["ticker"], "side": order["side"],
        "at": at.isoformat(), "quantity": qty,
        "fill_price_inr": float(price),
        "notional_inr": float(qty * price), "charges": parts,
        EVENT_FIELD: POLICY,
    })
    return parts


def test_new_candidate_order_marker_is_pinned_at_submission():
    doc = state("intraday")
    broker = LocalPaperBroker(doc, {})
    order = broker.submit(submitted("intraday", "BUY"), AT)
    assert order[EVENT_FIELD] == POLICY
    assert doc["orders"][-1][EVENT_FIELD] == POLICY
    assert doc["active_strategy_version"] == CANDIDATES["intraday"]
    assert doc["cash_inr"] == 100000.0


def test_legacy_order_does_not_get_new_fee_marker():
    doc = state("intraday")
    doc["active_strategy_version"] = LEGACY["intraday"]
    order = submitted("intraday", "BUY")
    order["strategy_version"] = LEGACY["intraday"]
    booked = LocalPaperBroker(doc, {}).submit(order, AT)
    assert EVENT_FIELD not in booked


def test_pre_effective_date_order_does_not_claim_new_tariff():
    doc = state("intraday")
    old = datetime(2026, 2, 27, 10, 30, tzinfo=IST)
    booked = LocalPaperBroker(doc, {}).submit(
        submitted("intraday", "BUY"), old)
    assert EVENT_FIELD not in booked


def test_pre_upgrade_pending_candidate_order_preserves_old_charges():
    doc = state("positional")
    order = submitted("positional", "BUY")
    # A pre-existing pending candidate has NO new marker.
    original = fill_charges(DELIVERY_SCHEDULE, "BUY", 1000)
    charged = executed_order_fees(
        doc, order, 10, 100, AT, DELIVERY_SCHEDULE)
    assert charged == original
    assert EVENT_FIELD not in order


def test_entry_preview_equals_actual_and_chronological_replay_fee():
    doc = state("swing")
    order = submitted("swing", "BUY")
    order[EVENT_FIELD] = POLICY
    expected = anticipated_fees(
        doc, "swing", CANDIDATES["swing"], "BUY", "TEST.NS",
        10, 100, AT, DELIVERY_SCHEDULE)
    actually = post(doc, order, 10, 100)
    archived = {
        "fill_id": "1", "order_id": order["id"], "ticker": "TEST.NS",
        "product": "D", "side": "BUY", "timestamp": AT.isoformat(),
        "quantity": 10, "price_inr": "100",
    }
    book, replay_fee, _ = apply_fill([], archived)
    assert actually == replay_fee == expected
    assert book[0]["cost_policy_version"] == POLICY
    assert len(doc["events"]) == 1


def test_partial_fills_charge_incremental_brokerage_not_new_order_fee():
    doc = state("positional")
    order = submitted("positional", "BUY")
    order[EVENT_FIELD] = POLICY
    first = post(doc, order, 10, 100)
    second = post(doc, order, 3, 100, AT + timedelta(seconds=1))
    assert first["brokerage_inr"] == 20
    assert second["brokerage_inr"] == 0
    assert first["total_inr"] > second["total_inr"]
    assert doc["events"][0]["charges"] == first


def test_delivery_dp_is_once_per_ticker_day_across_distinct_orders():
    doc = state("swing")
    first = submitted("swing", "SELL", oid="s1")
    second = submitted("swing", "SELL", oid="s2")
    first[EVENT_FIELD] = second[EVENT_FIELD] = POLICY
    a = post(doc, first, 10, 100)
    b = post(doc, second, 10, 100, AT + timedelta(minutes=2))
    assert a["dp_inr"] == 20
    assert b["dp_inr"] == 0
    c = post(doc, second, 10, 100, AT + timedelta(days=1))
    assert c["dp_inr"] == 20


def test_legacy_delivery_dp_is_not_double_counted_or_mutated():
    doc = state("positional")
    old = fill_charges(DELIVERY_SCHEDULE, "SELL", 1000)
    original = {"kind": "SIMULATED_FILL", "order_id": "legacy-sell",
                "ticker": "TEST.NS", "at": AT.isoformat(),
                "quantity": 10, "fill_price_inr": 100.0,
                "notional_inr": 1000.0, "charges": old}
    doc["events"].append(original.copy())
    candidate = submitted("positional", "SELL", oid="new-sell")
    candidate[EVENT_FIELD] = POLICY
    computed = post(doc, candidate, 10, 100)
    assert computed["dp_inr"] == 0
    assert doc["events"][0] == original


def test_different_order_ids_same_symbol_do_not_share_brokerage_cap():
    doc = state("intraday")
    a = submitted("intraday", "BUY", oid="first")
    b = submitted("intraday", "BUY", oid="second")
    a[EVENT_FIELD] = b[EVENT_FIELD] = POLICY
    one = post(doc, a, 100, 100)
    two = post(doc, b, 100, 100, AT + timedelta(seconds=1))
    assert one["brokerage_inr"] == two["brokerage_inr"] == 10


def test_unknown_policy_marker_fails_closed_without_ledger_write():
    doc = state("intraday")
    order = submitted("intraday", "BUY")
    order[EVENT_FIELD] = "unknown-cost-policy"
    with pytest.raises(CostEvidenceError, match="UNKNOWN_EFFECTIVE"):
        executed_order_fees(doc, order, 10, 100, AT, DELIVERY_SCHEDULE)
    assert doc["events"] == []


def test_mixed_legacy_and_stage5_fills_same_order_fail_closed():
    doc = state("swing")
    doc["events"].append({
        "kind": "SIMULATED_FILL", "order_id": "mixed",
        "ticker": "TEST.NS", "at": AT.isoformat(),
        "quantity": 10, "fill_price_inr": 100.0,
        "notional_inr": 1000.0, "charges": {},
    })
    order = submitted("swing", "BUY", oid="mixed")
    order[EVENT_FIELD] = POLICY
    with pytest.raises(CostEvidenceError, match="FEE_MODEL_CHANGED_WITHIN"):
        post(doc, order, 1, 100)
    assert len(doc["events"]) == 1


@pytest.mark.parametrize("holding_seconds",[90,180])
def test_actual_paper_broker_buy_sell_and_accounting_use_stage5_costs(holding_seconds):
    """True submit -> fill -> portfolio P&L, mocking only strategy eligibility."""
    from unittest.mock import patch
    from india_trader.paper_lifecycle import _blank
    from india_trader.paper_accounting import reconcile

    ledger = _blank({"initial_capital_inr": 100000})
    ledger.update({
        "account_kind": "OVERNIGHT_PAPER",
        "overnight_strategy": "positional",
        "portfolio_id": "overnight-positional",
        "active_strategy_version": CANDIDATES["positional"],
    })
    settings = {
        "flat_by_ist": "OVERNIGHT_HOLD",
        "max_volume_participation_pct": 10,
        "slippage_bps_per_side": 0,
        "cost_schedule": DELIVERY_SCHEDULE,
    }
    broker = LocalPaperBroker(ledger, settings)
    buy = {
        **submitted("positional", "BUY", oid="stage5-buy"),
        "instrument_id": "NSE:TEST-EQ", "sector": "TEST_SECTOR",
        "signal_id": "stage5-signal", "reason": "MOMENTUM_BUY",
        "reserve_per_share_inr": 150.0,
        "max_fill_price_inr": 105.0, "risk_cap_inr": 5000.0,
        "stop_inr": 80.0, "target_inr": None,
        "source_date": "2026-11-13",
    }
    # A separate Stage-2 test suite proves the independent fill-time caps.
    # Here, only that eligibility check is mocked, never broker or fee logic.
    buy = broker.submit(buy, AT)
    assert buy[EVENT_FIELD] == POLICY
    with patch("india_trader.positional_momentum_entry.fill_room",
               return_value=(10, "READY")):
        bought = broker.fill(
            buy, AT, {"ticker": "TEST.NS", "provider": "UPSTOX",
                      "time": AT.isoformat(), "price": 100.0},
            10000, AT.isoformat())
    assert bought is not None
    assert bought["charges"]["brokerage_inr"] == 20
    # F04 source: the actual broker journals executable pre-fill
    # reservation evidence together with the BUY's cash posting.
    from hashlib import sha256
    import json
    buy_fill = next(event for event in ledger["events"]
                    if event.get("kind") == "SIMULATED_FILL"
                    and event.get("order_id") == buy["id"])
    snap = buy_fill["stage5_reservation_snapshot"]
    assert snap["order_id"] == buy["id"]
    assert snap["as_of"] == AT.isoformat()
    assert snap["source"] == "PAPER_LEDGER_ATOMIC_PRE_FILL"
    assert snap["other_orders_reserved_inr"] == 0
    assert snap["cash_before_inr"] == 100000.0
    assert snap["own_remaining_after_fill_inr"] == 0
    assert buy_fill["stage5_reservation_snapshot_sha256"] == sha256(
        json.dumps(snap, sort_keys=True, separators=(",", ":"),
                   allow_nan=False).encode("utf8")).hexdigest()
    original_entry_fee = bought["fee_inr"]
    assert ledger["positions"][0]["quantity"] == 10

    sell_clock = AT + timedelta(seconds=holding_seconds)
    sell = broker.submit({
        "id": "stage5-sell", "ticker": "TEST.NS", "side": "SELL",
        "quantity": 10, "reserved_inr": 0.0,
        "signal_id": "stage5-signal", "source_strategy": "positional",
        "reason": "EOD_STRUCTURAL_STOP",
        "instrument_id": "NSE:TEST-EQ", "risk_fingerprint": "exit1",
    }, sell_clock)
    assert sell[EVENT_FIELD] == POLICY
    sold = broker.fill(
        sell, sell_clock,
        {"ticker": "TEST.NS", "provider": "UPSTOX",
         "time": sell_clock.isoformat(), "price": 110.0},
        10000, sell_clock.isoformat())
    assert sold is not None
    assert sold["charges"]["dp_inr"] == 20
    assert sold["charges"]["brokerage_inr"] == 20
    assert not ledger["positions"]
    assert ledger["trades"][0]["net_pnl_inr"] == round(
        100 - original_entry_fee - sold["fee_inr"], 2)
    # F08: the actual closed-trade journal (not a manually edited snapshot)
    # now retains the original acquisition timestamp and precise SELL time.
    closed=ledger["trades"][0]
    assert closed["opened_at"]==AT.isoformat()
    assert closed["source_strategy"]=="positional"
    assert closed["exit_order_id"]==sell["id"]
    assert closed["holding_duration_seconds"]==holding_seconds
    assert closed["holding_duration_verified"] is True
    assert closed["remaining_shares_after_exit"]==0
    assert closed["reason"]=="EOD_STRUCTURAL_STOP"
    assert ledger["events"][-1][EVENT_FIELD] == POLICY
    assert reconcile(ledger)["cash_inr"] == ledger["cash_inr"]


def test_unmarked_existing_pending_sell_keeps_legacy_fee_estimate():
    doc = state("intraday")
    existing = submitted("intraday", "SELL", oid="legacy-pending-sell")
    existing["status"] = "PENDING"
    original = [dict(row) for row in doc["events"]]
    expected = fill_charges(DELIVERY_SCHEDULE, "SELL", 1000)
    quoted = anticipated_fees(
        doc, "intraday", CANDIDATES["intraday"], "SELL",
        "TEST.NS", 10, 100, AT, DELIVERY_SCHEDULE,
        existing_order=existing)
    assert quoted == expected
    assert doc["events"] == original


def test_stage5_pending_sell_quote_accounts_for_prior_brokerage_and_dp():
    doc = state("swing")
    existing = submitted("swing", "SELL", oid="partial-sell")
    existing["status"] = "PARTIAL"
    existing[EVENT_FIELD] = POLICY
    first = post(doc, existing, 10, 100)
    estimate = anticipated_fees(
        doc, "swing", CANDIDATES["swing"], "SELL", "TEST.NS",
        5, 100, AT + timedelta(seconds=1), DELIVERY_SCHEDULE,
        existing_order=existing)
    actual = post(doc, existing, 5, 100, AT + timedelta(seconds=1))
    assert first["dp_inr"] == 20
    assert estimate == actual
    assert actual["dp_inr"] == 0
    assert actual["brokerage_inr"] == 0


def test_missing_old_dp_components_never_block_new_protective_sell():
    doc = state("positional")
    old = {"kind": "SIMULATED_FILL", "order_id": "old-sell",
           "ticker": "TEST.NS", "at": AT.isoformat(),
           "quantity": 1, "fill_price_inr": 100,
           "notional_inr": 100, "fee_inr": 8.0}
    doc["events"].append(old.copy())
    candidate = submitted("positional", "SELL", oid="new-exit")
    candidate[EVENT_FIELD] = POLICY
    fee = executed_order_fees(
        doc, candidate, 10, 100, AT + timedelta(seconds=1),
        DELIVERY_SCHEDULE)
    assert fee["dp_inr"] == 20
    assert doc["events"] == [old]


def test_older_quote_preview_conservatively_includes_dp_not_future_fill():
    doc = state("positional")
    # Quote sampled just before an independently completed paper SELL was
    # posted. A preview must not treat the later event as earlier DP proof.
    doc["events"].append({
        "kind": "SIMULATED_FILL", "order_id": "completed",
        "ticker": "TEST.NS",
        "at": (AT + timedelta(seconds=2)).isoformat(),
        "quantity": 1, "fill_price_inr": 100,
        "notional_inr": 100,
        "charges": {"dp_inr": 20, "total_inr": 20},
    })
    quoted = anticipated_fees(
        doc, "positional", CANDIDATES["positional"], "SELL",
        "TEST.NS", 5, 100, AT, DELIVERY_SCHEDULE)
    assert quoted["dp_inr"] == 20
    assert len(doc["events"]) == 1
