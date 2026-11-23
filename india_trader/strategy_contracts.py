"""Versioned, paper-only strategy contracts and non-destructive legacy migration.

Stage 1 adds identities and historical provenance only. It does not switch any
signals, execution windows, stop formulas, fees or capital allocations.
Future strategy versions are declared here but are not activated by this module.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from typing import Mapping

from .gemini_costs_stage5 import POLICY as STAGE5_COST_POLICY

# v1 historical records remain readable, even when their strategy is Gemini.
# v2 applies only to NEW F02-stamped candidate order/fill provenance.
NEW_CONTRACT_SCHEMA = 2
FEE_MARKER = "stage5_execution_fee_policy"

SCHEMA_VERSION = 1
FIELDS = ("strategy_id", "strategy_version", "risk_policy_version",
          "cost_policy_version", "exit_policy_version")
LEGACY = {
    "intraday": "intra-orb-legacy-v1",
    "swing": "swing-momentum-legacy-v1",
    "positional": "positional-clenow-legacy-v1",
}
CANDIDATES = {
    "intraday": "intra-orb-gemini-v1",
    "swing": "swing-donchian-gemini-v1",
    "positional": "positional-momentum-gemini-v1",
}
PARTICIPATION = "swing-four-stock-participation-v1"

def uses_stage5_profile(horizon, version):
    return version == CANDIDATES.get(horizon) or (horizon == "swing" and version == PARTICIPATION)

PROFILES = {
    "intra-orb-legacy-v1": {
        "strategy_id": "INTRA_ORB", "strategy_version": "intra-orb-legacy-v1",
        "risk_policy_version": "intra-risk-legacy-v1",
        "cost_policy_version": "intra-cost-legacy-v1",
        "exit_policy_version": "intra-orb-exit-legacy-v1",
    },
    "swing-momentum-legacy-v1": {
        "strategy_id": "MOMENTUM_SWING_INDIA",
        "strategy_version": "swing-momentum-legacy-v1",
        "risk_policy_version": "overnight-risk-legacy-v1",
        "cost_policy_version": "delivery-cost-legacy-v1",
        "exit_policy_version": "swing-live-stop-target-legacy-v1",
    },
    "positional-clenow-legacy-v1": {
        "strategy_id": "CLENOW_POSITIONAL_NSE",
        "strategy_version": "positional-clenow-legacy-v1",
        "risk_policy_version": "overnight-risk-legacy-v1",
        "cost_policy_version": "delivery-cost-legacy-v1",
        "exit_policy_version": "positional-live-trail-legacy-v1",
    },
    "intra-orb-gemini-v1": {
        "strategy_id": "INTRA_ORB", "strategy_version": "intra-orb-gemini-v1",
        "risk_policy_version": "intra-risk-gemini-v1",
        # Stage 4 still charges the existing paper broker's actual
        # configured cost schedule. Stage 5 must independently reconcile
        # a new cost engine before it receives a distinct policy version.
        "cost_policy_version": "intra-cost-legacy-v1",
        "exit_policy_version": "intra-orb-exit-gemini-v1",
    },
    "swing-donchian-gemini-v1": {
        "strategy_id": "SWING_DONCHIAN",
        "strategy_version": "swing-donchian-gemini-v1",
        "risk_policy_version": "overnight-risk-gemini-v1",
        "cost_policy_version": "delivery-cost-gemini-v1",
        "exit_policy_version": "swing-eod-emergency-gemini-v1",
    },
    "positional-momentum-gemini-v1": {
        "strategy_id": "POS_MOMENTUM",
        "strategy_version": "positional-momentum-gemini-v1",
        "risk_policy_version": "overnight-risk-gemini-v1",
        # Cost-model reconciliation is Stage 5; current fills use the actual
        # preserved legacy schedule and must never be mislabelled as repriced.
        "cost_policy_version": "delivery-cost-legacy-v1",
        "exit_policy_version": "positional-eod-regime-gemini-v1",
    },
}
PROFILES[PARTICIPATION] = {
    "strategy_id": "FOUR_STOCK_PARTICIPATION_SWING",
    "strategy_version": PARTICIPATION,
    "risk_policy_version": "swing-participation-risk-v1",
    "cost_policy_version": "delivery-cost-participation-v1",
    "exit_policy_version": "swing-participation-exit-v1",
}
PROFILE_HORIZON = {profile: horizon for horizon, pair in (
    ("intraday", (LEGACY["intraday"], CANDIDATES["intraday"])),
    ("swing", (LEGACY["swing"], CANDIDATES["swing"])),
    ("positional", (LEGACY["positional"], CANDIDATES["positional"])),
) for profile in pair}
PROFILE_HORIZON[PARTICIPATION] = "swing"


class ContractError(ValueError):
    """Unrecognized, conflicting, or cross-horizon policy metadata."""


def contract(horizon: str, profile: str | None = None, *,
             execution_fee_policy: str | None = None) -> dict:
    """Return pinned historical v1 or explicitly requested candidate v2.

    A strategy version does NOT imply a unique fee tariff across time.
    Existing Gemini historical rows used the earlier local paper assumption.
    """
    if horizon not in LEGACY:
        raise ContractError("UNKNOWN_STRATEGY_HORIZON")
    version = LEGACY[horizon] if profile is None else profile
    if version not in PROFILES or PROFILE_HORIZON[version] != horizon:
        raise ContractError("UNKNOWN_OR_CROSS_HORIZON_STRATEGY_VERSION")
    selected = deepcopy(PROFILES[version])
    if execution_fee_policy is not None:
        if execution_fee_policy != STAGE5_COST_POLICY or not uses_stage5_profile(horizon, version):
            raise ContractError("UNSUPPORTED_CANDIDATE_COST_POLICY")
        selected["cost_policy_version"] = STAGE5_COST_POLICY
    return selected


def active_contract_for_ledger(state: Mapping, horizon: str,
                               version: str) -> dict:
    """Future entry metadata only; never infer older fill/position costs.

    Both automatic activation and explicit F02 migration must use this
    helper so migrated accounts do not revert to schema-v1 contract labels.
    """
    schema = state.get("paper_policy_schema_version", 1)
    if type(schema) is not int or schema not in (1, NEW_CONTRACT_SCHEMA):
        raise ContractError("UNSUPPORTED_PAPER_POLICY_SCHEMA")
    return contract(
        horizon, version,
        execution_fee_policy=(STAGE5_COST_POLICY if
            schema == NEW_CONTRACT_SCHEMA and
            uses_stage5_profile(horizon, version) else None))


def _selected(row: Mapping, horizon: str) -> dict:
    """Validate v1 historical records and v2 *new* candidate records."""
    if not isinstance(row, Mapping):
        raise ContractError("INVALID_VERSIONED_RECORD")
    version = row.get("strategy_version")
    if version is None:
        if (any(field in row for field in FIELDS if field != "strategy_version") or
                FEE_MARKER in row):
            raise ContractError("INCOMPLETE_STRATEGY_VERSION")
        schema = row.get("contract_schema_version", SCHEMA_VERSION)
        if type(schema) is not int or schema != SCHEMA_VERSION:
            raise ContractError("UNSUPPORTED_CONTRACT_SCHEMA")
        return contract(horizon)
    base = contract(horizon, version)
    schema = row.get("contract_schema_version", SCHEMA_VERSION)
    if type(schema) is not int or schema not in (SCHEMA_VERSION, NEW_CONTRACT_SCHEMA):
        raise ContractError("UNSUPPORTED_CONTRACT_SCHEMA")
    marker = row.get(FEE_MARKER)
    if marker is not None and (marker != STAGE5_COST_POLICY or
                                not uses_stage5_profile(horizon, version)):
        raise ContractError("INVALID_EFFECTIVE_EXECUTION_COST_MARKER")
    if schema == NEW_CONTRACT_SCHEMA:
        candidate = contract(horizon, version,
                             execution_fee_policy=STAGE5_COST_POLICY)
        if row.get("cost_policy_version") != STAGE5_COST_POLICY:
            raise ContractError("V2_REQUIRES_EXPLICIT_NEW_COST_IDENTITY")
    else:
        # Grandfather Stage-5 F01 records whose immutable marker was added
        # after the v1 contract stamp. Never silently rewrite those records.
        candidate = base
    for key, expected in candidate.items():
        if key in row and row[key] != expected:
            raise ContractError("CONFLICTING_STRATEGY_POLICY_VERSION")
    return candidate


def stamp(row: dict, horizon: str, *, source: Mapping | None = None) -> dict:
    """Attach immutable policy provenance without rewriting source holdings.

    A new SELL can inherit the existing holding's entry/risk/exit strategy
    while receiving its OWN effective execution-fee policy at submission.
    The historical holding/trade acquisition policy remains unchanged.
    """
    if not isinstance(row, dict):
        raise ContractError("INVALID_VERSIONED_RECORD")
    selected = _selected(source if source is not None else row, horizon)
    schema = (NEW_CONTRACT_SCHEMA if
              selected["cost_policy_version"] == STAGE5_COST_POLICY else
              SCHEMA_VERSION)
    for key, value in selected.items():
        if key in row and row[key] != value:
            raise ContractError("CONFLICTING_STRATEGY_POLICY_VERSION")
        row.setdefault(key, value)
    row.setdefault("contract_schema_version", schema)
    if (type(row["contract_schema_version"]) is not int or
            row["contract_schema_version"] != schema):
        raise ContractError("UNSUPPORTED_CONTRACT_SCHEMA")
    return row


def align_uncommitted_exit_plan(order: dict, position: Mapping | None,
                                horizon: str) -> dict:
    """Preserve an older staged plan's policy label without blocking a SELL.

    The order is still unsubmitted and uniquely identified; its held position
    is read-only. This is allowed ONLY for a candidate schema-v2 holding and
    a separately stamped schema-v1 candidate SELL plan. The effective order
    inherits its held position's versioned contract; old plan metadata
    is retained as source_planned_cost_policy_version.
    """
    if (position is None or not isinstance(order, dict) or
            order.get("side") != "SELL" or
            position.get("contract_schema_version") != NEW_CONTRACT_SCHEMA):
        return order
    version=position.get("strategy_version")
    if not uses_stage5_profile(horizon, version):
        return order
    old=contract(horizon,version)
    plan_schema=order.get("contract_schema_version",SCHEMA_VERSION)
    if (order.get("strategy_version") == version and
            type(plan_schema) is int and plan_schema==SCHEMA_VERSION and
            order.get("cost_policy_version")==old["cost_policy_version"] and
            order.get(FEE_MARKER) is None):
        # Only a NEW order is normalized; historical saved order IDs are
        # rejected by LocalPaperBroker.submit before this helper runs.
        order["source_planned_cost_policy_version"]=old["cost_policy_version"]
        del order["cost_policy_version"]
        order.pop("contract_schema_version",None)
    return order


def promote_new_order_cost_identity(order: dict, horizon: str) -> dict:
    """Only convert a JUST-CREATED order after its version is first stamped.

    This function MUST NOT be called on pre-existing pending orders, saved
    positions or historical trades. The old holding cost policy is recorded
    separately on a newly submitted SELL; the holding itself is untouched.
    """
    if not isinstance(order, dict):
        raise ContractError("INVALID_PAPER_ORDER_PROVENANCE")
    if order.get(FEE_MARKER) != STAGE5_COST_POLICY:
        return order
    if not uses_stage5_profile(horizon, order.get("strategy_version")):
        raise ContractError("NEW_COST_POLICY_REQUIRES_GEMINI_ORDER")
    schema=order.get("contract_schema_version")
    if type(schema) is not int:
        raise ContractError("UNSUPPORTED_ORDER_CONTRACT_SCHEMA")
    if schema == NEW_CONTRACT_SCHEMA:
        _selected(order, horizon)
        return order
    if schema != SCHEMA_VERSION:
        raise ContractError("UNSUPPORTED_ORDER_CONTRACT_SCHEMA")
    old = _selected(order, horizon)
    if order.get("side") == "SELL":
        order["holding_entry_cost_policy_version"] = old["cost_policy_version"]
    order["cost_policy_version"] = STAGE5_COST_POLICY
    order["contract_schema_version"] = NEW_CONTRACT_SCHEMA
    _selected(order, horizon)
    return order


def horizon_for_ledger(state: Mapping) -> str:
    account_kind = state.get("account_kind")
    if account_kind == "OVERNIGHT_PAPER":
        horizon = state.get("overnight_strategy")
        if horizon in ("swing", "positional"):
            return horizon
        raise ContractError("UNKNOWN_OVERNIGHT_STRATEGY")
    if account_kind in (None, "INTRADAY_PAPER"):
        return "intraday"
    raise ContractError("UNKNOWN_PAPER_ACCOUNT_KIND")


def _hash_policy(policy: dict) -> str:
    raw = json.dumps(policy, sort_keys=True, separators=(",", ":"),
                     allow_nan=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def migrate_ledger(state: dict, horizon: str | None = None) -> dict:
    """Add identity to legacy ledger rows without changing financial values.

    Idempotent. A previously versioned row is never relabelled. Old rows absent
    metadata remain legacy even if an account later activates another profile.
    Changes are applied in memory; the calling existing atomic ledger _save
    persists them when that ledger naturally changes. No capital reset.
    """
    if not isinstance(state, dict):
        raise ContractError("INVALID_VERSIONED_LEDGER")
    if horizon is None:
        horizon = horizon_for_ledger(state)
    elif (state.get("account_kind") is not None and
          horizon_for_ledger(state) != horizon):
        raise ContractError("STRATEGY_HORIZON_ACCOUNT_MISMATCH")
    contract(horizon)  # validate horizon before attempting any migration
    schema = state.setdefault("contract_schema_version", SCHEMA_VERSION)
    if type(schema) is not int or schema != SCHEMA_VERSION:
        raise ContractError("UNSUPPORTED_CONTRACT_SCHEMA")
    active = state.setdefault("active_strategy_version", LEGACY[horizon])
    contract(horizon, active)  # identify separately from held-position rules
    # If an operator prematurely changes active entry metadata, keep the
    # legacy ledger readable so existing protective SELLs can still run.
    # LocalPaperBroker.submit blocks new candidate BUYs in Stage 1.
    versioned_account = state.get("paper_policy_schema_version", 1)
    if type(versioned_account) is not int or versioned_account not in (1, 2):
        raise ContractError("UNSUPPORTED_PAPER_POLICY_SCHEMA")
    if versioned_account == 2:
        from .policy_migration_f02 import validate_registry
        validate_registry(state, horizon)
    expected_active = contract(
        horizon, active,
        execution_fee_policy=(STAGE5_COST_POLICY
                              if versioned_account == 2 and
                              active == CANDIDATES[horizon] else None))
    if versioned_account == 2:
        from .policy_migration_f02 import validate_registry
        validate_registry(state, horizon)
    policy_versions = state.setdefault("active_policy_versions", expected_active)
    if policy_versions != expected_active:
        raise ContractError("ACTIVE_POLICY_VERSION_MISMATCH")

    if state.get("mode") != "PAPER_ONLY" or state.get("orders_possible") is not False:
        raise ContractError("UNSAFE_NONPAPER_LEDGER")
    if horizon != "intraday":
        # Preserve the original actual cost/risk assumptions, not just their names.
        actual = {
            "risk": deepcopy(state.get("overnight_risk_policy")),
            "cost": deepcopy(state.get("overnight_cost_schedule")),
        }
        if not isinstance(actual["risk"], dict) or not isinstance(actual["cost"], dict):
            raise ContractError("MISSING_OVERNIGHT_POLICY_ASSUMPTIONS")
        fingerprints = state.setdefault("policy_snapshots", {})
        if not isinstance(fingerprints, dict):
            raise ContractError("INVALID_POLICY_SNAPSHOTS")
        # Stage 1's actual ledger assumptions are the preserved legacy
        # schedule even if future entry metadata is set prematurely.
        key = LEGACY[horizon]
        signature = _hash_policy(actual)
        old = fingerprints.setdefault(key, {"sha256": signature,
                                            "risk": actual["risk"],
                                            "cost": actual["cost"]})
        if (not isinstance(old, dict) or old.get("sha256") != signature or
                old.get("risk") != actual["risk"] or old.get("cost") != actual["cost"]):
            raise ContractError("OVERNIGHT_POLICY_SNAPSHOT_MISMATCH")
    for key in ("positions", "orders", "events", "trades"):
        if not isinstance(state.get(key), list):
            raise ContractError("INVALID_VERSIONED_LEDGER_COLLECTION")
    for position in state["positions"]:
        stamp(position, horizon)
    for order in state["orders"]:
        stamp(order, horizon)
    by_order = {row["id"]: row for row in state["orders"]
                if isinstance(row, dict) and isinstance(row.get("id"), str)}
    for event in state["events"]:
        linked = by_order.get(event.get("order_id")) if isinstance(event, dict) else None
        stamp(event, horizon, source=linked)
    for trade in state["trades"]:
        stamp(trade, horizon)
    for batch in state.get("overnight_batches", []):
        stamp(batch, horizon)
        if not isinstance(batch.get("actions"), list):
            raise ContractError("INVALID_VERSIONED_BATCH_ACTIONS")
        for action in batch["actions"]:
            stamp(action, horizon, source=batch)
    if isinstance(state.get("last_cycle"), dict):
        stamp(state["last_cycle"], horizon)
    return state


def summary(state: Mapping) -> dict:
    """Provenance exposed to reports/UI without changing execution policies."""
    horizon = horizon_for_ledger(state)
    versioned_account = state.get("paper_policy_schema_version", 1)
    if type(versioned_account) is not int or versioned_account not in (1, 2):
        raise ContractError("UNSUPPORTED_PAPER_POLICY_SCHEMA")
    if versioned_account == 2:
        from .policy_migration_f02 import validate_registry
        validate_registry(state, horizon)
    active_version = state.get("active_strategy_version", LEGACY[horizon])
    active = contract(
        horizon, active_version,
        execution_fee_policy=(STAGE5_COST_POLICY if
            versioned_account == 2 and active_version == CANDIDATES[horizon]
            else None))
    if state.get("active_policy_versions", active) != active:
        raise ContractError("ACTIVE_POLICY_VERSION_MISMATCH")
    versions = sorted({row.get("strategy_version", LEGACY[horizon])
                       for key in ("positions", "orders", "trades")
                       for row in state.get(key, ()) if isinstance(row, dict)})
    return {"contract_schema_version": SCHEMA_VERSION,
            "paper_policy_schema_version": versioned_account,
            "active_contract": active,
            "historical_versions": versions,
            "strategy_switch_performed": active["strategy_version"] != LEGACY[horizon]}
