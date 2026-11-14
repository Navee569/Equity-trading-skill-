"""Stage 5 fee-audit fixtures; Codex will execute."""
from copy import deepcopy
from india_trader.gemini_stage5_fee_audit import compare_ledgers
from india_trader.strategy_contracts import LEGACY


def account(horizon):
    return {"mode":"PAPER_ONLY","orders_possible":False,
            "account_kind":"INTRADAY_PAPER" if horizon=="intraday" else "OVERNIGHT_PAPER",
            "overnight_strategy":horizon if horizon!="intraday" else None,
            "orders":[],"events":[]}


def add(state,order_id,side,day):
    horizon=state.get("overnight_strategy") or "intraday"
    state["orders"].append({"id":order_id,"ticker":"MOCK.NS","side":side,
                            "strategy_version":LEGACY[horizon]})
    state["events"].append({
        "kind":"SIMULATED_FILL","order_id":order_id,"ticker":"MOCK.NS",
        "quantity":100,"fill_price_inr":100.0,
        "at":day+"T09:30:00+05:30","fee_inr":2.0})


def test_unmodified_ledgers_and_cross_strategy_dp_once_day():
    accounts={key:account(key) for key in ("intraday","swing","positional")}
    add(accounts["swing"],"s1","SELL","2026-11-12")
    add(accounts["positional"],"p1","SELL","2026-11-12")
    before=deepcopy(accounts)
    result=compare_ledgers(accounts)
    assert accounts==before
    assert result["fill_count"]==2
    assert result["historical_ledger_policy_preserved"]
    assert result["counterfactual_total_fees_inr"]>result["historical_total_fees_inr"]
    assert not result["account_contract_note_verified"]
    assert result["by_horizon"]["swing"]["fills"]==1


def test_repeatable_independent_fee_comparison():
    accounts={key:account(key) for key in ("intraday","swing","positional")}
    add(accounts["intraday"],"intra1","BUY","2026-11-12")
    assert compare_ledgers(accounts)==compare_ledgers(deepcopy(accounts))
