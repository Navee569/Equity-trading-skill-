"""F02 policy schema and persisted-ledger migration regression contracts.

Codex will execute these fixtures. No cloud VM or production ledger is used.
"""
from copy import deepcopy
from datetime import datetime
import json
from pathlib import Path

import pytest

from india_trader.auto_paper_broker import LocalPaperBroker
from india_trader.core import IST
from india_trader.gemini_costs_stage5 import POLICY
from india_trader.overnight_paper import (
    DELIVERY_SCHEDULE, RISK_POLICY, _policy, initialize, _load,
)
from india_trader.paper_lifecycle import _blank
from india_trader.paper_accounting import reconcile
from india_trader.policy_migration_f02 import (
    MIGRATION, REGISTRY, PolicyMigrationError, financial_fingerprint,
    migrate_file, migrate_policy_metadata, validate_registry,
)
from india_trader.strategy_contracts import (
    CANDIDATES, LEGACY, ContractError, contract, migrate_ledger,
    promote_new_order_cost_identity, stamp, summary,
)

AT = datetime(2026,11,16,10,20,tzinfo=IST)


def make_state(horizon="swing",candidate=True):
    state=_blank({"initial_capital_inr":100000})
    if horizon!="intraday":
        state.update({
            "account_kind":"OVERNIGHT_PAPER",
            "overnight_strategy":horizon,
            "portfolio_id":"overnight-"+horizon,
            "overnight_cost_schedule":deepcopy(DELIVERY_SCHEDULE),
            "overnight_risk_policy":deepcopy(RISK_POLICY),
            "overnight_batches":[],"weekly_reviews":0,
            "last_settlement_session":None,
        })
    state["active_strategy_version"]=(
        CANDIDATES[horizon] if candidate else LEGACY[horizon])
    state["active_policy_versions"]=contract(
        horizon,state["active_strategy_version"])
    migrate_ledger(state,horizon)
    assert reconcile(state)["status"]=="BALANCED"
    return state


@pytest.mark.parametrize("horizon",["intraday","swing","positional"])
def test_v1_history_remains_exact_after_explicit_policy_schema_upgrade(horizon):
    state=make_state(horizon)
    old=deepcopy(state)
    fingerprint=financial_fingerprint(state)
    migrated,changed=migrate_policy_metadata(
        state,horizon=horizon,now=AT)
    assert changed
    assert migrated is state
    assert financial_fingerprint(state)==fingerprint
    for key in ("orders","events","positions","trades",
                "initial_capital_inr","cash_inr","realized_pnl_inr"):
        assert state[key]==old[key]
    assert state["contract_schema_version"]==1
    assert state["paper_policy_schema_version"]==2
    assert state["active_policy_versions"]["cost_policy_version"]==POLICY
    assert state[REGISTRY]["legacy_contract"]==contract(
        horizon,LEGACY[horizon])
    assert validate_registry(state,horizon)
    assert summary(state)["active_contract"]["cost_policy_version"]==POLICY
    assert reconcile(state)==reconcile(old)
    snapshot=deepcopy(state)
    assert migrate_policy_metadata(state,horizon=horizon,now=AT)[1] is False
    migrate_ledger(state,horizon)
    assert state==snapshot


@pytest.mark.parametrize("horizon",["intraday","swing","positional"])
def test_legacy_only_account_keeps_original_active_fee_identity(horizon):
    state=make_state(horizon,candidate=False)
    migrate_policy_metadata(state,horizon=horizon,now=AT)
    assert state["active_policy_versions"]==contract(
        horizon,LEGACY[horizon])
    assert summary(state)["active_contract"]["cost_policy_version"]==(
        contract(horizon,LEGACY[horizon])["cost_policy_version"])


def test_new_candidate_buy_after_upgrade_has_exact_effective_fee_provenance():
    state=make_state("swing")
    migrate_policy_metadata(state,now=AT)
    broker=LocalPaperBroker(state,{})
    order=broker.submit({
        "id":"SWINGE|candidate-new", "ticker":"TEST.NS",
        "side":"BUY","quantity":10,"reserved_inr":1000,
        "source_strategy":"swing","strategy_version":CANDIDATES["swing"],
        "execution_model":"NEXT_SESSION_INTRADAY_PAPER",
        "signal_id":"candidate-1",
    },AT)
    assert order["contract_schema_version"]==2
    assert order["cost_policy_version"]==POLICY
    assert order["stage5_execution_fee_policy"]==POLICY
    assert state["events"][-1]["contract_schema_version"]==2
    assert state["events"][-1]["cost_policy_version"]==POLICY
    assert state["events"][-1]["kind"]=="SUBMITTED"
    assert state["active_policy_versions"]["cost_policy_version"]==POLICY
    assert state["cash_inr"]==100000


def test_new_exit_from_old_candidate_holding_records_both_cost_identities():
    state=make_state("swing")
    holding={
        "ticker":"TEST.NS","quantity":10,
        "signal_id":"old-candidate-holding",
        "strategy_version":CANDIDATES["swing"],
        "cost_basis_inr":1000,
    }
    stamp(holding,"swing")
    old=deepcopy(holding)
    state["positions"].append(holding)
    # This unit checks the metadata at order SUBMIT. Prior journal fills
    # are deliberately not simulated; accounting coverage is separate.
    migrate_policy_metadata(state,now=AT)
    order=LocalPaperBroker(state,{}).submit({
        "id":"SWINGM|terminal-new","ticker":"TEST.NS",
        "side":"SELL","quantity":5,"reserved_inr":0,
        "source_strategy":"swing","signal_id":"old-candidate-holding",
        "reason":"SWING_CATASTROPHE",
    },AT)
    assert holding==old
    assert holding["contract_schema_version"]==1
    assert holding["cost_policy_version"]=="delivery-cost-gemini-v1"
    assert order["contract_schema_version"]==2
    assert order["cost_policy_version"]==POLICY
    assert order["holding_entry_cost_policy_version"]==(
        holding["cost_policy_version"])
    assert state["events"][-1]["cost_policy_version"]==POLICY
    assert state["events"][-1]["strategy_version"]==holding["strategy_version"]


def test_old_f01_candidate_event_and_order_remain_v1_after_upgrade():
    state=make_state("positional")
    old_order={
        "id":"pre-f02","ticker":"TEST.NS","side":"BUY",
        "strategy_version":CANDIDATES["positional"],
        "quantity":5,"filled_quantity":0,
        "status":"PENDING","reserved_inr":0,
    }
    stamp(old_order,"positional")
    old_order["stage5_execution_fee_policy"]=POLICY
    old_event={"kind":"SUBMITTED","ticker":"TEST.NS",
               "order_id":"pre-f02"}
    stamp(old_event,"positional",source=old_order)
    state["orders"].append(old_order)
    state["events"].append(old_event)
    old_pair=deepcopy((old_order,old_event))
    migrate_policy_metadata(state,now=AT)
    migrate_ledger(state,"positional")
    assert (state["orders"][0],state["events"][0])==old_pair
    assert state["orders"][0]["cost_policy_version"]=="delivery-cost-legacy-v1"
    assert state["orders"][0]["contract_schema_version"]==1
    assert state["orders"][0]["stage5_execution_fee_policy"]==POLICY


def test_legacy_holding_new_sell_stays_legacy_not_silently_gemini():
    state=make_state("swing",candidate=False)
    position={"ticker":"TEST.NS","signal_id":"old","quantity":10}
    stamp(position,"swing")
    state["positions"].append(position)
    original=deepcopy(position)
    migrate_policy_metadata(state,now=AT)
    broker=LocalPaperBroker(state,{})
    exit_order=broker.submit({
        "id":"old-sell","ticker":"TEST.NS","side":"SELL",
        "quantity":3,"reserved_inr":0,"signal_id":"old",
        "source_strategy":"swing","reason":"STOP_OR_TRAIL",
    },AT)
    assert exit_order["contract_schema_version"]==1
    assert exit_order["cost_policy_version"]=="delivery-cost-legacy-v1"
    assert "stage5_execution_fee_policy" not in exit_order
    assert position==original


def test_unknown_v2_tariff_and_mismatched_legacy_contract_fail_closed():
    order={"strategy_version":CANDIDATES["swing"],
           "contract_schema_version":2,
           "cost_policy_version":"delivery-cost-gemini-v1"}
    with pytest.raises(ContractError,match="V2_REQUIRES"):
        stamp(order,"swing")
    with pytest.raises(ContractError,match="UNSUPPORTED_CANDIDATE"):
        contract("swing",LEGACY["swing"],execution_fee_policy=POLICY)
    state=make_state("swing")
    migrate_policy_metadata(state,now=AT)
    state[REGISTRY]["candidate_tariff_schedule_sha256"]="0"*64
    with pytest.raises(PolicyMigrationError,match="REGISTRY_CHANGED"):
        validate_registry(state,"swing")
    with pytest.raises(PolicyMigrationError):
        migrate_ledger(state,"swing")


def test_partial_migration_is_rejected_not_silently_reconstructed():
    state=make_state("swing")
    state["paper_policy_schema_version"]=2
    with pytest.raises(PolicyMigrationError,match="INCOMPLETE"):
        validate_registry(state,"swing")
    with pytest.raises(PolicyMigrationError):
        migrate_ledger(state,"swing")


def test_historical_risk_and_delivery_tariff_equality_remain_pinned():
    state=make_state("positional")
    migrate_policy_metadata(state,now=AT)
    assert _policy(state)==RISK_POLICY
    original_fingerprint=financial_fingerprint(state)
    state["overnight_cost_schedule"]["dp_sell_inr"]=999
    with pytest.raises(ValueError,match="OVERNIGHT_ASSUMPTIONS_CHANGED"):
        _policy(state)
    assert financial_fingerprint(state)!=original_fingerprint


def test_explicit_cli_dry_run_then_atomic_apply_and_no_reset(tmp_path):
    initialize(tmp_path,"swing",100000,now=AT)
    ledger=(Path(tmp_path)/"trader/state/overnight/swing/ledger.json")
    before=ledger.read_bytes()
    dry=migrate_file(tmp_path,"swing",apply=False,now=AT)
    assert dry["status"]=="DRY_RUN"
    assert not dry["ledger_written"]
    assert ledger.read_bytes()==before
    applied=migrate_file(tmp_path,"swing",apply=True,now=AT)
    assert applied["status"]=="APPLIED"
    assert applied["before_financial_sha256"]==applied["after_financial_sha256"]
    assert applied["ledger_written"]
    persisted=json.loads(ledger.read_text(encoding="utf8"))
    assert persisted["paper_policy_schema_version"]==2
    assert persisted["initial_capital_inr"]==100000
    assert persisted["cash_inr"]==100000
    assert persisted["overnight_cost_schedule"]==DELIVERY_SCHEDULE
    assert persisted[MIGRATION]["from_schema"]==1
    assert _load(ledger,"swing")["paper_policy_schema_version"]==2
    after=ledger.read_bytes()
    again=migrate_file(tmp_path,"swing",apply=True,now=AT)
    assert again["status"]=="ALREADY_MIGRATED"
    assert ledger.read_bytes()==after
    assert reconcile(_load(ledger,"swing"))["cash_inr"]==100000


def test_f02_migration_refuses_nonpaper_and_unknown_schema():
    state=make_state("intraday")
    state["orders_possible"]=True
    with pytest.raises(PolicyMigrationError,match="NON_PAPER"):
        migrate_policy_metadata(state,now=AT)
    state["orders_possible"]=False
    state["paper_policy_schema_version"]=300
    with pytest.raises(PolicyMigrationError,match="UNKNOWN_PERSISTED"):
        migrate_policy_metadata(state,now=AT)


def test_preexisting_unversioned_historical_rows_remain_unstamped_on_disk(tmp_path):
    """F02 does not write Stage-1 read-side backfills into old saved journals."""
    initialize(tmp_path,"swing",100000,now=AT)
    ledger=Path(tmp_path)/"trader/state/overnight/swing/ledger.json"
    original=json.loads(ledger.read_text(encoding="utf8"))
    original["orders"].append({
        "id":"old-cancelled","ticker":"TEST.NS","side":"BUY",
        "quantity":1,"filled_quantity":0,"status":"CANCELLED",
        "reserved_inr":0.0,
    })
    original["events"].append({
        "kind":"SUBMITTED","order_id":"old-cancelled",
        "ticker":"TEST.NS","at":AT.isoformat(),
    })
    ledger.write_text(json.dumps(original),encoding="utf8")
    assert reconcile(original)["status"]=="BALANCED"
    report=migrate_file(tmp_path,"swing",apply=True,now=AT)
    assert report["status"]=="APPLIED"
    after=json.loads(ledger.read_text(encoding="utf8"))
    assert after["orders"]==original["orders"]
    assert after["events"]==original["events"]
    assert after["positions"]==original["positions"]
    assert after["trades"]==original["trades"]
    loaded=_load(ledger,"swing")
    assert loaded["orders"][0]["strategy_version"]==LEGACY["swing"]


@pytest.mark.parametrize("horizon,activate",[
    ("swing","activate_swing_donchian"),
    ("positional","activate_positional_momentum"),
])
def test_legacy_account_activation_after_schema2_upgrade_uses_new_cost_identity(
        tmp_path,horizon,activate):
    from india_trader import overnight_paper
    initialize(tmp_path,horizon,100000,now=AT)
    migrate_file(tmp_path,horizon,apply=True,now=AT)
    activated=getattr(overnight_paper,activate)(tmp_path,now=AT)
    assert activated["paper_only"] is True
    ledger=Path(tmp_path)/"trader/state/overnight"/horizon/"ledger.json"
    reloaded=_load(ledger,horizon)
    assert reloaded["active_strategy_version"]==CANDIDATES[horizon]
    assert reloaded["active_policy_versions"]["cost_policy_version"]==POLICY
    assert reloaded["overnight_cost_schedule"]==DELIVERY_SCHEDULE
    assert validate_registry(reloaded,horizon)


def test_incorrect_v1_active_policy_is_not_silently_replaced():
    state=make_state("swing")
    state["active_policy_versions"]["cost_policy_version"]="MISMATCH"
    before=deepcopy(state)
    with pytest.raises(PolicyMigrationError,match="PREMIGRATION_ACTIVE"):
        migrate_policy_metadata(state,now=AT)
    assert state==before


def test_explicit_intraday_cli_migrates_only_policy_metadata(tmp_path):
    from india_trader.paper_lifecycle import _save, _state
    target=Path(tmp_path)/"trader/state/paper-lifecycle.json"
    original=_blank({"initial_capital_inr":30000})
    original["active_strategy_version"]=CANDIDATES["intraday"]
    original["active_policy_versions"]=contract(
        "intraday",CANDIDATES["intraday"])
    _save(target,original)
    financial_before=financial_fingerprint(original)
    report=migrate_file(tmp_path,"intraday",apply=True,now=AT)
    assert report["status"]=="APPLIED"
    stored=json.loads(target.read_text(encoding="utf8"))
    assert financial_fingerprint(stored)==financial_before
    assert stored["paper_policy_schema_version"]==2
    assert stored["active_policy_versions"]["cost_policy_version"]==POLICY
    checked=_state(target,{"initial_capital_inr":30000})
    assert checked["initial_capital_inr"]==30000
    assert checked["cash_inr"]==30000
    assert checked["orders_possible"] is False
    assert validate_registry(checked,"intraday")


def test_migration_output_path_symlink_parent_refused(tmp_path):
    real=tmp_path/"real"
    real.mkdir()
    initialize(real,"swing",100000,now=AT)
    alias=tmp_path/"alias"
    try:
        alias.symlink_to(real,target_is_directory=True)
    except OSError as exc:
        if getattr(exc,"winerror",None)==1314:
            pytest.skip("Windows symlink creation privilege is unavailable")
        raise
    with pytest.raises(PolicyMigrationError,match="SYMLINK"):
        migrate_file(alias,"swing",apply=True,now=AT)


def test_new_protective_sell_from_old_staged_plan_on_v2_position():
    state=make_state("swing")
    migrate_policy_metadata(state,now=AT)
    position={"ticker":"TEST.NS","quantity":10,"signal_id":"live-new",
              "strategy_version":CANDIDATES["swing"],
              "contract_schema_version":2,
              "cost_policy_version":POLICY}
    stamp(position,"swing")
    state["positions"].append(position)
    original=deepcopy(position)
    staged={
        "id":"SWINGM|old-plan-new-sell","ticker":"TEST.NS",
        "side":"SELL","quantity":5,"reserved_inr":0,
        "signal_id":"live-new","source_strategy":"swing",
        "reason":"EOD_SWING_ATR_TRAIL_EXIT",
        "strategy_version":CANDIDATES["swing"],
    }
    stamp(staged,"swing")  # older, first-stage candidate plan contract
    assert staged["cost_policy_version"]=="delivery-cost-gemini-v1"
    effective=LocalPaperBroker(state,{}).submit(staged,AT)
    assert effective["source_planned_cost_policy_version"]==(
        "delivery-cost-gemini-v1")
    assert effective["cost_policy_version"]==POLICY
    assert effective["contract_schema_version"]==2
    assert effective["stage5_execution_fee_policy"]==POLICY
    assert state["events"][-1]["cost_policy_version"]==POLICY
    assert position==original
