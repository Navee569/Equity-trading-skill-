"""Read-only parallel paper snapshot monitor fixtures; Codex to execute."""
from copy import deepcopy
import json
import os
import subprocess
from unittest.mock import patch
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


def test_observer_cli_creates_private_new_output_and_refuses_overwrite(tmp_path):
    from india_trader.gemini_stage5_observer import main
    from india_trader.private_files import PrivateFileError
    source=tmp_path/"capture.json"
    output=tmp_path/"summary.json"
    source.write_text("{}",encoding="utf8")
    with patch("india_trader.gemini_stage5_observer.observe",
               return_value={"mode":"PAPER_ONLY","orders_possible":False}):
        assert main(["--snapshots",str(source),"--output",str(output)])==0
        before=output.read_bytes()
        with pytest.raises(PrivateFileError):
            main(["--snapshots",str(source),"--output",str(output)])
    assert output.read_bytes()==before
    if os.name=="nt":
        acl=subprocess.run(["icacls",str(output)],capture_output=True,
                           text=True,check=True).stdout
        assert "(I)" not in acl
    else:
        assert output.stat().st_mode & 0o777 == 0o600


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


def test_positional_gate_cannot_be_faked_by_unproven_month_strings():
    doc=_record()
    doc["monthly_rebalances"]={
        "baseline":["2026-08","2026-09","2026-10"],
        "gemini":["2026-08","2026-09","2026-10"]}
    with pytest.raises(ObservationError,
                       match="MONTHLY_REBALANCE_SUMMARY_NOT_DERIVED"):
        observe(doc)


def test_positional_gate_counts_only_completed_source_batch_evidence():
    doc=_record()
    from india_trader.gemini_stage5_monthly_proof import validate
    months=["2026-08","2026-09","2026-10"]
    for label,vers in (("baseline",LEGACY),("gemini",CANDIDATES)):
        proof=[]
        for i,month in enumerate(months):
            raw_day=month+"-20"
            proof.append({
                "month":month,"batch_id":label+str(i)+"batch-provenance",
                "source_date":raw_day,
                "source_generated_at":raw_day+"T18:05:00+05:30",
                "settled_at":month+"-21T10:00:00+05:30",
                "settlement_session":month+"-21",
                "action_count":1,
                "status":"SETTLED",
                "strategy_version":vers["positional"],
                "source_review_type":(
                    "GEMINI_COMPLETED_MONTH_END_MOMENTUM"
                    if label=="gemini" else
                    "BASELINE_COMPLETED_CLENOW_WEEKLY_REVIEW_MONTH"),
            })
        doc["observations"][-1]["profiles"][label]["positional"][
            "monthly_review_evidence"]=proof
    doc["monthly_rebalances"]={
        "baseline":months,"gemini":months}
    result=observe(doc)
    assert result["sample_progress"]["gemini"]["positional"]["count"]==3
    assert result["sample_progress"]["gemini"]["positional"]["sample_gate_met"]
    assert result["sample_progress"]["baseline"]["positional"][
        "observation_basis"]=="BASELINE_DISTINCT_MONTHS_WITH_COMPLETED_WEEKLY_BATCH"


def test_new_trade_early_exit_and_partial_completion_are_distinguished():
    doc=_record()
    account=doc["observations"][-1]["profiles"]["gemini"]["swing"]
    initial="2026-11-13T10:00:00+05:30"
    account["trades"]=[
        {"ticker":"FAST.NS","opened_at":initial,
         "closed_at":"2026-11-13T10:01:00+05:30",
         "source_strategy":"swing","strategy_version":CANDIDATES["swing"],
         "holding_duration_verified":True,"holding_duration_seconds":60,
         "remaining_shares_after_exit":5,"net_pnl_inr":10,
         "reason":"EOD_EMERGENCY"},
        {"ticker":"FAST.NS","opened_at":initial,
         "closed_at":"2026-11-13T10:01:30+05:30",
         "source_strategy":"swing","strategy_version":CANDIDATES["swing"],
         "holding_duration_verified":True,"holding_duration_seconds":90,
         "remaining_shares_after_exit":0,"net_pnl_inr":20,
         "reason":"EOD_EMERGENCY"},
    ]
    result=observe(doc)
    swing=result["profiles"]["gemini"]["swing"]
    assert swing["closed_trades"]==2  # two source SELL rows
    assert swing["completed_flat_to_flat_trades_with_proof"]==1
    assert swing["net_expectancy_inr"] is None
    assert swing["suspicious_sub_two_minute_overnight_exits"]==[
        "FAST.NS","FAST.NS"]
    assert result["sample_progress"]["gemini"]["swing"]["count"]==1


def test_duration_claim_mismatch_rejected():
    doc=_record()
    doc["observations"][-1]["profiles"]["gemini"]["swing"]["trades"]=[
        {"ticker":"INCONSISTENT.NS","opened_at":
         "2026-11-13T10:00:00+05:30",
         "closed_at":"2026-11-13T10:01:00+05:30",
         "strategy_version":CANDIDATES["swing"],
         "source_strategy":"swing","holding_duration_seconds":5,
         "remaining_shares_after_exit":0,"net_pnl_inr":0}]
    with pytest.raises(ObservationError,match="HOLDING_DURATION_CONFLICT"):
        observe(doc)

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
