"""Durable paper-only intraday gate history; no credentials or broker commands."""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

from .strategy_contracts import FIELDS as CONTRACT_FIELDS, FEE_MARKER

AUDIT_FIELDS = frozenset((
    "signal_id ticker trigger_at recorded_at processed_at age_seconds stage status reason "
    "provider_1m provider_5m quote_provider one_bar_start five_bar_start "
    "one_close five_close quote_price opening_high signal_opening_high "
    "quote_age_seconds one_bar_age_seconds five_bar_age_seconds "
    "spread_pct spread_limit_pct replay_sessions "
    "replay_stop_share sector available_cash_inr risk_reasons order_id "
    "fill_quantity attempts strategy_id strategy_version risk_policy_version "
    "cost_policy_version exit_policy_version contract_schema_version "
    "stage5_execution_fee_policy orb_scanner_evidence_sha256 orb_execution_evidence_sha256 "
    "orb_mismatch_fields"
).split())
CONTRACT_FIELDS = frozenset((*CONTRACT_FIELDS, "contract_schema_version"))
FIELDS = AUDIT_FIELDS | CONTRACT_FIELDS | frozenset((
    "contract_schema_version", FEE_MARKER,
))
TERMINAL = frozenset(("EXPIRED", "REPLAY_REJECTED",
                      "RISK_REJECTED", "ORDER_REJECTED", "ORDER_CANCELLED",
                      "BUY_FILLED"))


def _valid_contract(record):
    present = CONTRACT_FIELDS.intersection(record)
    if not present:
        # Preserve compatibility with decision rows written before Stage 1.
        return "stage5_execution_fee_policy" not in record
    if present != CONTRACT_FIELDS:
        return False
    try:
        from .strategy_contracts import _selected
        expected = _selected(record, "intraday")
    except (ValueError, TypeError, KeyError):
        return False
    return all(record.get(key) == value for key, value in expected.items())


def path_for(state_path):
    return Path(state_path).with_name("paper-decisions.jsonl")


def _valid_orb_evidence(record):
    for key in ("orb_scanner_evidence_sha256", "orb_execution_evidence_sha256"):
        if key in record and (not isinstance(record[key], str) or
                              not re.fullmatch(r"[a-f0-9]{64}", record[key])):
            return False
    if "orb_mismatch_fields" in record:
        fields = record["orb_mismatch_fields"]
        allowed = {"trigger_at", "opening_range_high", "opening_range_low",
                   "session_open_price", "initial_stop_inr"}
        if (not isinstance(fields, list) or len(fields) > len(allowed) or
                any(not isinstance(field, str) or field not in allowed for field in fields)):
            return False
    return True


def append(path, record):
    if not isinstance(record, dict) or set(record) - FIELDS or not all(
            isinstance(record.get(key), str) and 0 < len(record[key]) <= limit
            for key, limit in (("signal_id", 150), ("ticker", 40),
                               ("processed_at", 40), ("stage", 40),
                               ("status", 40), ("reason", 120))) or not _valid_contract(record) or not _valid_orb_evidence(record):
        raise ValueError("invalid intraday decision record")
    raw = json.dumps(record, sort_keys=True, allow_nan=False, separators=(",", ":"))
    if len(raw.encode("utf-8")) > 4096:
        raise ValueError("oversized intraday decision record")
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(target, os.O_APPEND | os.O_CREAT | os.O_WRONLY, 0o600)
    try:
        os.write(descriptor, (raw + "\n").encode("utf-8"))
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def recent(path, limit=200):
    target = Path(path)
    if not target.is_file():
        return []
    count = max(1, min(limit, 500))
    # Keep the append-only history intact while reading a bounded tail, even
    # after a long-running paper installation has accumulated many sessions.
    with target.open("rb") as handle:
        size = handle.seek(0, os.SEEK_END)
        start = max(0, size - count * 4097)
        handle.seek(start)
        tail = handle.read().decode("utf-8", "replace").splitlines()
        if start:
            tail = tail[1:]
    rows = []
    for line in tail[-count:]:
        try:
            row = json.loads(line)
            if (isinstance(row, dict) and not set(row) - FIELDS and
                    _valid_contract(row) and _valid_orb_evidence(row)):
                rows.append(row)
        except (ValueError, TypeError):
            continue
    return rows
