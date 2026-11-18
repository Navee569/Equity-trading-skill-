"""Stage 5 fee-book invariants. Codex executes; not executed at authorship."""
from datetime import datetime
from copy import deepcopy
import pytest

from india_trader.gemini_costs_stage5 import (
    apply_fill, reconcile_contract_note, CostEvidenceError, SCHEDULE, POLICY)


def fill(fid, oid, side, product="D", date="2026-11-13", qty=100, price="100"):
    return {"fill_id":fid, "order_id":oid, "ticker":"TEST.NS",
            "product":product, "side":side,
            "timestamp":date+"T09:21:00+05:30",
            "quantity":qty, "price_inr":price}


def test_delivery_brokerage_per_order_across_partial_fills():
    history, first, created = apply_fill([], fill("a","buy","BUY",qty=10))
    assert created and first["brokerage_inr"] == 20
    history, second, created = apply_fill(history, fill("b","buy","BUY",qty=10))
    assert created and second["brokerage_inr"] == 0
    assert sum(row["charges"]["brokerage_inr"] for row in history) == 20


def test_delivery_dp_once_per_scrip_per_day_across_different_orders():
    history, one, _ = apply_fill([], fill("a","sell1","SELL"))
    history, two, _ = apply_fill(history, fill("b","sell2","SELL"))
    assert one["dp_inr"] == 20
    assert two["dp_inr"] == 0
    assert one["gst_inr"] >= 3.60


def test_sell_other_day_dp_again():
    history, first, _ = apply_fill([], fill("a","sell1","SELL"))
    history, second, _ = apply_fill(history, fill("b","sell2","SELL",
                                                   date="2026-11-14"))
    assert first["dp_inr"] == second["dp_inr"] == 20


def test_intraday_no_buy_stt_or_dp():
    history, buy, _ = apply_fill([], fill("a","buy","BUY","I"))
    history, sell, _ = apply_fill(history, fill("b","sell","SELL","I"))
    assert buy["stt_inr"] == 0
    assert buy["dp_inr"] == sell["dp_inr"] == 0
    assert sell["stt_inr"] > 0


def test_duplicate_idempotent_conflicting_fails():
    source = fill("a","buy","BUY")
    history, charges, _ = apply_fill([], source)
    unchanged, same_charges, created = apply_fill(history, source)
    assert unchanged == history and same_charges == charges and not created
    different = {**source, "price_inr":"101"}
    with pytest.raises(CostEvidenceError):
        apply_fill(history, different)


def test_history_before_tariff_requires_explicit_counterfactual():
    old = fill("a","buy","BUY", date="2019-07-03")
    with pytest.raises(CostEvidenceError):
        apply_fill([], old)
    history, charges, _ = apply_fill([], old, counterfactual=True)
    assert history[0]["cost_scenario"] == "RETROSPECTIVE_2026_TARIFF"
    assert charges["total_inr"] > 0


def test_2026_note_comparison_does_not_auto_switch_policy():
    history, charges, _ = apply_fill([], fill("a","buy","BUY"))
    note = reconcile_contract_note(history, {"total_fees_inr":charges["total_inr"]})
    assert note["status"] == "TOTAL_ONLY_COMPONENTS_UNVERIFIED"
    actual = {k:v for k,v in charges.items() if k != "total_inr"}
    matched = reconcile_contract_note(history, {
        "total_fees_inr":charges["total_inr"], "components":actual})
    assert matched["status"] == "MATCH" and matched["cost_policy_version"] == POLICY
    assert matched["account_specific_tariff_verified"] is True
    # Two wrong item amounts can exactly cancel. They must not earn MATCH.
    offset={**actual,
            "brokerage_inr":actual["brokerage_inr"]+1,
            "stt_inr":actual["stt_inr"]-1}
    if offset["stt_inr"] >= 0:
        wrong_parts=reconcile_contract_note(history, {
            "total_fees_inr":charges["total_inr"],"components":offset})
        assert wrong_parts["status"] == "MISMATCH"
    wrong = reconcile_contract_note(history, {"total_fees_inr":0})
    assert wrong["status"] == "MISMATCH"
    assert SCHEDULE["contract_note_reconciled"] is False


def test_crossing_tariff_boundary_preserves_historical_counterfactual():
    old = fill("old","old-buy","BUY",date="2026-02-27")
    history, older, _ = apply_fill([],old,counterfactual=True)
    newer = fill("new","new-buy","BUY",date="2026-03-03")
    crossed, recent, _ = apply_fill(history,newer)
    assert len(crossed)==2
    assert crossed[0]["cost_scenario"]=="RETROSPECTIVE_2026_TARIFF"
    assert crossed[1]["cost_scenario"]=="2026_PUBLIC_TARIFF_ESTIMATE"
    assert crossed[0]["charges"] == older
    assert crossed[1]["charges"] == recent


def test_earlier_fill_cannot_use_a_future_delivery_dp_charge():
    later = {**fill("late", "sell-late", "SELL"), "timestamp":"2026-11-13T11:00:00+05:30"}
    earlier = {**fill("early", "sell-early", "SELL"), "timestamp":"2026-11-13T10:00:00+05:30"}
    history, _, _ = apply_fill([], later)
    original = deepcopy(history)
    with pytest.raises(CostEvidenceError, match="NONCHRONOLOGICAL_FEE_FILL"):
        apply_fill(history, earlier)
    assert history == original
    # Idempotent replay of an earlier, already-booked ID remains supported.
    history, _, _ = apply_fill([], earlier)
    history, _, _ = apply_fill(history, later)
    unchanged, _, created = apply_fill(history, earlier)
    assert not created and unchanged == history


def test_post_effective_counterfactual_option_is_retryable():
    source = fill("a", "buy", "BUY")
    history, charges, _ = apply_fill([], source, counterfactual=True)
    assert history[0]["cost_scenario"] == "2026_PUBLIC_TARIFF_ESTIMATE"
    repeated, repeated_charges, created = apply_fill(history, source, counterfactual=True)
    assert repeated == history and repeated_charges == charges and not created
