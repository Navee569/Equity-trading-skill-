"""F02: opt-in, idempotent migration of persisted PAPER policy metadata.

This module cannot send orders, change historical fills, reprice positions,
rewrite stops, or reset account capital. A schema-2 account carries a pinned
historical policy snapshot AND a distinct candidate execution-cost identity.
The existing legacy overnight schedule remains exactly as stored.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime
from hashlib import sha256
from pathlib import Path
import argparse
import json

from .core import IST
from .gemini_costs_stage5 import POLICY, PROVENANCE, SCHEDULE
from .strategy_contracts import CANDIDATES, LEGACY, contract, horizon_for_ledger

SCHEMA = 2
REGISTRY = "paper_policy_registry"
MIGRATION = "paper_policy_migration_f02"
MONEY_FIELDS = ("initial_capital_inr", "cash_inr", "realized_pnl_inr",
                "positions", "orders", "events", "trades",
                "overnight_cost_schedule", "overnight_risk_policy",
                "overnight_batches")


class PolicyMigrationError(ValueError):
    pass


def _hash(obj):
    return sha256(json.dumps(obj,sort_keys=True,separators=(",",":"),
                             allow_nan=False).encode("utf8")).hexdigest()


def financial_fingerprint(state):
    """Fingerprint actual account economics, excluding new policy metadata."""
    return _hash({k:state[k] for k in MONEY_FIELDS if k in state})


def _schedule_hash(horizon, state):
    if horizon == "intraday":
        # Intraday's original cost policy is in a distinct settings file,
        # not the ledger. Do not invent a baseline schedule fingerprint.
        return None
    actual=state.get("overnight_cost_schedule")
    if not isinstance(actual,dict):
        raise PolicyMigrationError("MISSING_PRESERVED_OVERNIGHT_TARIFF")
    return _hash(actual)


def _time(now):
    at=now or datetime.now(IST)
    if not isinstance(at,datetime) or at.tzinfo is None or at.utcoffset() is None:
        raise PolicyMigrationError("TIMEZONE_AWARE_MIGRATION_CLOCK_REQUIRED")
    return at.astimezone(IST).isoformat()


def _expected(horizon,state,migrated_at,baseline_hash):
    return {
        "schema": SCHEMA,
        "horizon": horizon,
        "legacy_strategy_version": LEGACY[horizon],
        "legacy_contract": contract(horizon,LEGACY[horizon]),
        "legacy_overnight_schedule_sha256": _schedule_hash(horizon,state),
        "new_candidate_execution_fee_policy": POLICY,
        "candidate_tariff_source": PROVENANCE,
        "candidate_tariff_schedule_sha256": _hash(SCHEDULE),
        "migrated_at": migrated_at,
        "financial_state_sha256_at_migration": baseline_hash,
    }


def validate_registry(state,horizon):
    """Reject version drift; never change state while validating old ledgers."""
    if state.get("paper_policy_schema_version",1)!=SCHEMA:
        if REGISTRY in state or MIGRATION in state:
            raise PolicyMigrationError("PARTIAL_POLICY_REGISTRY_MIGRATION")
        return False
    saved=state.get(REGISTRY)
    audit=state.get(MIGRATION)
    if not isinstance(saved,dict) or not isinstance(audit,dict):
        raise PolicyMigrationError("INCOMPLETE_VERSIONED_POLICY_REGISTRY")
    if not isinstance(saved.get("migrated_at"),str):
        raise PolicyMigrationError("MISSING_POLICY_MIGRATION_DATE")
    try:
        moment=datetime.fromisoformat(saved["migrated_at"])
        if moment.tzinfo is None or moment.utcoffset() is None:
            raise ValueError("naive clock")
    except ValueError as exc:
        raise PolicyMigrationError("INVALID_POLICY_MIGRATION_DATE") from exc
    baseline=saved.get("financial_state_sha256_at_migration")
    if not isinstance(baseline,str) or len(baseline)!=64:
        raise PolicyMigrationError("INVALID_MIGRATION_FINANCIAL_PROOF")
    expected=_expected(horizon,state,saved["migrated_at"],baseline)
    if saved!=expected:
        raise PolicyMigrationError("PERSISTED_POLICY_REGISTRY_CHANGED")
    if (audit.get("from_schema")!=1 or audit.get("to_schema")!=SCHEMA or
            audit.get("at")!=saved["migrated_at"] or
            audit.get("before_financial_sha256")!=baseline or
            audit.get("registry_sha256")!=_hash(saved)):
        raise PolicyMigrationError("POLICY_MIGRATION_AUDIT_TAMPERED")
    # A new contract may be used for NEW orders only. Previously booked
    # rows, including the old first-stage candidate cost version, retain
    # their own cost_policy_version and contract_schema_version.
    return True


def migrate_policy_metadata(state, *, horizon=None, now=None):
    """Migrate an in-memory PAPER ledger explicitly; caller owns atomic save.

    No accidental migration during normal ledger reading. The account's
    schema-v1 history stays byte-equivalent: only top-level F02 policy
    registry/audit and (for active Gemini) active future policy identity
    are allowed to change.
    """
    if not isinstance(state,dict):
        raise PolicyMigrationError("INVALID_PAPER_LEDGER")
    if horizon is None:
        horizon=horizon_for_ledger(state)
    elif (state.get("account_kind") is not None and
          horizon_for_ledger(state)!=horizon):
        raise PolicyMigrationError("POLICY_HORIZON_ACCOUNT_MISMATCH")
    contract(horizon,state.get("active_strategy_version",LEGACY[horizon]))
    if state.get("mode")!="PAPER_ONLY" or state.get("orders_possible") is not False:
        raise PolicyMigrationError("REFUSE_NON_PAPER_ACCOUNT_MIGRATION")
    current=state.get("paper_policy_schema_version",1)
    if type(current) is not int or current not in (1,SCHEMA):
        raise PolicyMigrationError("UNKNOWN_PERSISTED_POLICY_SCHEMA")
    if current==SCHEMA:
        validate_registry(state,horizon)
        return state,False
    if REGISTRY in state or MIGRATION in state:
        raise PolicyMigrationError("PARTIALLY_MIGRATED_POLICY_STATE")
    pre_active=state.get("active_strategy_version",LEGACY[horizon])
    old_contract=contract(horizon,pre_active)
    if (state.get("active_policy_versions") is not None and
            state["active_policy_versions"]!=old_contract):
        raise PolicyMigrationError("PREMIGRATION_ACTIVE_POLICY_MISMATCH")
    # All old submitted orders/trades and their actual amounts must survive.
    before=financial_fingerprint(state)
    when=_time(now)
    registry=_expected(horizon,state,when,before)
    state["paper_policy_schema_version"]=SCHEMA
    state[REGISTRY]=registry
    state[MIGRATION]={
        "from_schema":1,"to_schema":SCHEMA,"at":when,
        "before_financial_sha256":before,
        "registry_sha256":_hash(registry)}
    active=state.get("active_strategy_version",LEGACY[horizon])
    from .strategy_contracts import active_contract_for_ledger
    state["active_policy_versions"]=active_contract_for_ledger(
        state,horizon,active)
    if financial_fingerprint(state)!=before:
        raise PolicyMigrationError("FINANCIAL_RECORD_MUTATED_DURING_MIGRATION")
    validate_registry(state,horizon)
    return state,True


def migrate_file(root,horizon,*,apply=False,now=None):
    """Operator CLI: check and report by default; --apply saves atomically."""
    if horizon not in LEGACY:
        raise PolicyMigrationError("UNKNOWN_PAPER_HORIZON")
    location=Path(root).expanduser().absolute()
    if not location.is_dir() or any(q.is_symlink() for q in
                                    (location,*location.parents)):
        raise PolicyMigrationError("MIGRATION_ROOT_MUST_EXIST_WITHOUT_SYMLINKS")
    if horizon=="intraday":
        path=location/"trader/state/paper-lifecycle.json"
    else:
        path=location/"trader/state/overnight"/horizon/"ledger.json"
    if (not path.is_file() or
            any(part.is_symlink() for part in (path,*path.parents))):
        raise PolicyMigrationError("REFUSE_MISSING_OR_SYMLINK_PAPER_LEDGER")
    from .paper_lifecycle import _state_lock, _state, _save, _read
    from .paper_accounting import reconcile
    from .overnight_paper import _load as load_overnight, _policy
    with _state_lock(path):
        # Read the EXACT original on-disk JSON separately. _state/_load may
        # add historical v1 labels to an in-memory copy during normal read.
        # F02 must never accidentally persist those additions to old rows.
        before=_read(path,"F02 original paper state")
        if horizon=="intraday":
            _state(path,{"initial_capital_inr":
                         before["initial_capital_inr"]})
        else:
            load_overnight(path,horizon)
        before_accounts=reconcile(before)
        proposed,changed=migrate_policy_metadata(
            deepcopy(before),horizon=horizon,now=now)
        if financial_fingerprint(proposed)!=financial_fingerprint(before):
            raise PolicyMigrationError("HISTORICAL_FINANCIAL_IDENTITY_CHANGED")
        if reconcile(proposed)!=before_accounts:
            raise PolicyMigrationError("PAPER_ACCOUNTING_CHANGED_BY_MIGRATION")
        # Verify the persisted proposal is readable by the ordinary
        # strategy-contract migrator WITHOUT saving its v1 row stamps.
        from .strategy_contracts import migrate_ledger
        checked=deepcopy(proposed)
        migrate_ledger(checked,horizon)
        if horizon!="intraday":
            _policy(proposed)
        if changed and apply:
            # F02 updates only the account-level policy registry. The ordinary
            # save path also backfills Stage-1 contract labels onto historical
            # rows, which this explicit migration must leave byte-for-byte
            # unchanged.
            _save(path,proposed,migrate=False)
        return {
            "status": ("APPLIED" if changed and apply else
                       "ALREADY_MIGRATED" if not changed else "DRY_RUN"),
            "mode":"PAPER_ONLY","horizon":horizon,
            "state_path":str(path),
            "before_financial_sha256":financial_fingerprint(before),
            "after_financial_sha256":financial_fingerprint(proposed),
            "cost_policy_version_for_new_candidate_orders":POLICY,
            "old_positions_and_trades_unchanged":True,
            "capital_reset":False,
            "ledger_written":bool(changed and apply),
            "requires_codex_validation":True,
        }


def main(argv=None):
    parser=argparse.ArgumentParser(
        description="Explicit backward-compatible F02 PAPER policy migration")
    parser.add_argument("--root",required=True)
    parser.add_argument("--horizon",required=True,choices=sorted(LEGACY))
    parser.add_argument("--apply",action="store_true")
    args=parser.parse_args(argv)
    print(json.dumps(migrate_file(args.root,args.horizon,apply=args.apply),
                     indent=2,sort_keys=True))
    return 0


if __name__=="__main__":
    raise SystemExit(main())
