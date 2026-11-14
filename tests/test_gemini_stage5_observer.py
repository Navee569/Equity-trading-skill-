"""Read-only parallel paper snapshot monitor fixtures; Codex to execute."""
from copy import deepcopy
import pytest

from india_trader.gemini_stage5_observer import observe, ObservationError
from india_trader.strategy_contracts import LEGACY, CANDIDATES


def _account(profile, capital):
    return {"mode":"PAPER_ONLY","orders_possible":False,
            "active_strategy_version":profile,
            "initial_capital_inr":capital, "cash_inr":capital,
            "positions":[], "trades":[], "last_marks":{}}


def _record():
    allocations={"intraday":30000,"swing":35000,"positional":35000}
    snapshots={}
    for label, versions in (("baseline",LEGACY),("gemini",CANDIDATES)):
        snapshots[label]={h:_account(versions[h], allocations[h])
                          for h in allocations}
    return {"mode":"PAPER_ONLY","capital_inr":100000,
            "captured_at":"2026-11-14T19:00:00+05:30",
            "sleeves_inr":allocations,
            "observations":[
                {"as_of":"2026-11-12T18:30:00+05:30",
                 "profiles":deepcopy(snapshots)},
                {"as_of":"2026-11-13T18:30:00+05:30",
                 "profiles":deepcopy(snapshots)},
            ]}


def test_observation_does_not_mutate_accounts_or_conflate_capital():
    data=_record()
    original=deepcopy(data)
    result=observe(data)
    assert data==original
    assert result["capital_per_profile_inr"]==100000
    assert result["shared_live_capital_claim"] is False
    assert result["observations"]==2
    assert not result["sample_progress"]["gemini"]["intraday"]["sample_gate_met"]
    assert not result["sample_progress"]["gemini"]["positional"]["sample_gate_met"]


def test_no_missing_snapshots_fabricated():
    assert observe(None)["status"]=="WAITING_FOR_PARALLEL_PAPER_OBSERVATIONS"
    empty=_record()
    empty["observations"]=[]
    assert observe(empty)["status"]=="WAITING_FOR_PARALLEL_PAPER_OBSERVATIONS"


def test_reject_capital_double_count():
    doc=_record()
    doc["sleeves_inr"]["positional"]=50000
    with pytest.raises(ObservationError,match="UNALLOCATED_OR_DOUBLE_SPENT"):
        observe(doc)


def test_reject_active_strategy_version_mismatch():
    doc=_record()
    doc["observations"][0]["profiles"]["gemini"]["swing"][
        "active_strategy_version"]=LEGACY["swing"]
    with pytest.raises(ObservationError,match="PAPER_OR_STRATEGY_VERSION"):
        observe(doc)


def test_reject_future_dated_snapshots():
    doc=_record()
    doc["observations"][1]["as_of"]="2026-11-15T18:00:00+05:30"
    with pytest.raises(ObservationError,match="FUTURE_DATED"):
        observe(doc)


def test_positional_gate_uses_distinct_monthly_rebalances_not_closed_trade_count():
    doc=_record()
    doc["monthly_rebalances"]={
        "baseline":["2026-09","2026-10","2026-11"],
        "gemini":["2026-09","2026-10","2026-11"]}
    result=observe(doc)
    assert result["sample_progress"]["gemini"]["positional"]["sample_gate_met"]
    assert result["sample_progress"]["gemini"]["positional"]["count"]==3


def test_candidate_sample_does_not_count_legacy_closes_after_switch():
    doc=_record()
    account=doc["observations"][-1]["profiles"]["gemini"]["swing"]
    account["trades"]=[
        {"ticker":"OLD.NS","net_pnl_inr":-400,
         "closed_at":"2026-11-13T10:00:00+05:30",
         "strategy_version":LEGACY["swing"]},
        {"ticker":"NEW.NS","net_pnl_inr":130,
         "closed_at":"2026-11-13T10:05:00+05:30",
         "strategy_version":CANDIDATES["swing"]},
    ]
    result=observe(doc)["profiles"]["gemini"]["swing"]
    assert result["closed_trades"]==1
    assert result["closed_net_pnl_inr"]==130
    assert result["historical_all_versions_net_pnl_inr"]==-270
    assert result["legacy_closed_trades_excluded_from_candidate_sample"]==1
