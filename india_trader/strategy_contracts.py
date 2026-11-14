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
PROFILE_HORIZON = {profile: horizon for horizon, pair in (
    ("intraday", (LEGACY["intraday"], CANDIDATES["intraday"])),
    ("swing", (LEGACY["swing"], CANDIDATES["swing"])),
    ("positional", (LEGACY["positional"], CANDIDATES["positional"])),
) for profile in pair}


class ContractError(ValueError):
    """Unrecognized, conflicting, or cross-horizon policy metadata."""


def contract(horizon: str, profile: str | None = None) -> dict:
    if horizon not in LEGACY:
        raise ContractError("UNKNOWN_STRATEGY_HORIZON")
    version = LEGACY[horizon] if profile is None else profile
    if version not in PROFILES or PROFILE_HORIZON[version] != horizon:
        raise ContractError("UNKNOWN_OR_CROSS_HORIZON_STRATEGY_VERSION")
    return deepcopy(PROFILES[version])


def _selected(row: Mapping, horizon: str) -> dict:
    if not isinstance(row, Mapping):
        raise ContractError("INVALID_VERSIONED_RECORD")
    version = row.get("strategy_version")
    if version is None:
        # A partially stamped record is ambiguous, never guess a profile.
        if any(field in row for field in FIELDS if field != "strategy_version"):
            raise ContractError("INCOMPLETE_STRATEGY_VERSION")
        return contract(horizon)
    candidate = contract(horizon, version)
    for key, expected in candidate.items():
        if key in row and row[key] != expected:
            raise ContractError("CONFLICTING_STRATEGY_POLICY_VERSION")
    return candidate


def stamp(row: dict, horizon: str, *, source: Mapping | None = None) -> dict:
    """Attach immutable provenance; a SELL must inherit its holding's version.

    Missing metadata on historical records is always labelled legacy, never
    inherited from today's active strategy. Conflicting metadata fails closed.
    """
    if not isinstance(row, dict):
        raise ContractError("INVALID_VERSIONED_RECORD")
    selected = _selected(source if source is not None else row, horizon)
    for key, value in selected.items():
        if key in row and row[key] != value:
            raise ContractError("CONFLICTING_STRATEGY_POLICY_VERSION")
        row.setdefault(key, value)
    row.setdefault("contract_schema_version", SCHEMA_VERSION)
    if row["contract_schema_version"] != SCHEMA_VERSION:
        raise ContractError("UNSUPPORTED_CONTRACT_SCHEMA")
    return row


def horizon_for_ledger(state: Mapping) -> str:
    if state.get("account_kind") == "OVERNIGHT_PAPER":
        horizon = state.get("overnight_strategy")
        if horizon in ("swing", "positional"):
            return horizon
        raise ContractError("UNKNOWN_OVERNIGHT_STRATEGY")
    return "intraday"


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
    horizon = horizon or horizon_for_ledger(state)
    contract(horizon)  # validate horizon before attempting any migration
    schema = state.setdefault("contract_schema_version", SCHEMA_VERSION)
    if schema != SCHEMA_VERSION:
        raise ContractError("UNSUPPORTED_CONTRACT_SCHEMA")
    active = state.setdefault("active_strategy_version", LEGACY[horizon])
    contract(horizon, active)  # identify separately from held-position rules
    # If an operator prematurely changes active entry metadata, keep the
    # legacy ledger readable so existing protective SELLs can still run.
    # LocalPaperBroker.submit blocks new candidate BUYs in Stage 1.
    policy_versions = state.setdefault("active_policy_versions", contract(horizon, active))
    if policy_versions != contract(horizon, active):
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
    active = contract(horizon, state.get("active_strategy_version", LEGACY[horizon]))
    versions = sorted({row.get("strategy_version", LEGACY[horizon])
                       for key in ("positions", "orders", "trades")
                       for row in state.get(key, ()) if isinstance(row, dict)})
    return {"contract_schema_version": SCHEMA_VERSION,
            "active_contract": active,
            "historical_versions": versions,
            "strategy_switch_performed": active["strategy_version"] != LEGACY[horizon]}
