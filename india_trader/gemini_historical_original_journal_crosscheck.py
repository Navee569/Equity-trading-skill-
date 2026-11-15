"""Check normalized capital events against *all* source paper-journal bytes.

This adds source completeness to the arithmetic auditor: a signed,
internally consistent subset of event rows cannot prove that a cancelled
BUY or third-sleeve reservation was never omitted. Originals remain local.
"""
from __future__ import annotations

import json
from decimal import Decimal, InvalidOperation


def _same_amount(left, right):
    try:
        x, y = Decimal(str(left)), Decimal(str(right))
        return x.is_finite() and y.is_finite() and x == y
    except (InvalidOperation, TypeError, ValueError):
        return False

from .gemini_point3_provenance import digest, safe_path
from .gemini_historical_shared_capital_audit import CapitalTraceError
from .gemini_stage5_replay import HORIZONS, VERSIONS


def verify_original_journal_events(data, events, *, profile=None):
    if not events and profile is None:
        return {
            "status": "NO_SOURCE_EVENT_ROWS_TO_CROSSCHECK",
            "original_paper_event_completeness_verified": False,
        }
    documents = data.archive.documents.get("CAPITAL_EVENT_TRACE", [])
    root = getattr(data.archive, "root", None)
    if root is None or not documents:
        return {
            "status": "ORIGINAL_PAPER_JOURNAL_FILES_NOT_AVAILABLE",
            "original_paper_event_completeness_verified": False,
        }
    if profile is not None and profile not in VERSIONS:
        raise CapitalTraceError("UNKNOWN_ORIGINAL_PAPER_PROFILE")
    raw = {}
    originals_by_horizon = {}
    for document in documents:
        receipt = document["receipt"]
        issuer = document["issuer_raw_sha256"]
        path = safe_path(root, receipt["original_raw_path"])
        try:
            original = json.loads(path.read_text(encoding="utf8"))
        except (OSError, ValueError, UnicodeError) as exc:
            raise CapitalTraceError("RAW_CAPITAL_JOURNAL_IS_NOT_JSON") from exc
        if (not isinstance(original, dict) or
                original.get("mode") != "PAPER_ONLY" or
                original.get("orders_possible") is not False or
                not isinstance(original.get("events"), list) or
                not isinstance(original.get("orders"), list)):
            raise CapitalTraceError("RAW_CAPITAL_JOURNAL_NOT_A_PAPER_LEDGER")
        if issuer in raw:
            raise CapitalTraceError("ORIGINAL_CAPITAL_JOURNAL_REUSED_UNDER_TWO_RECEIPTS")
        orders = {o["id"]:o for o in original["orders"]
                  if isinstance(o, dict) and isinstance(o.get("id"), str)}
        if len(orders) != len(original["orders"]):
            raise CapitalTraceError("RAW_CAPITAL_JOURNAL_HAS_DUPLICATE_ORDERS")
        raw[issuer] = (original["events"], orders)
        if profile is not None:
            for horizon in HORIZONS:
                if original.get("active_strategy_version") == VERSIONS[profile][horizon]:
                    if horizon in originals_by_horizon:
                        raise CapitalTraceError("DUPLICATE_ORIGINAL_SLEEVE_SOURCE")
                    originals_by_horizon[horizon] = issuer
    if profile is not None and set(originals_by_horizon) != set(HORIZONS):
        return {
            "status": "INCOMPLETE_THREE_SLEEVE_ORIGINAL_PAPER_JOURNAL_ARCHIVE",
            "original_paper_event_completeness_verified": False,
            "original_sleeves_available": sorted(originals_by_horizon),
        }
    allowed_hashes = set(originals_by_horizon.values()) if profile else set(raw)
    used = set()
    used_source_hashes = set()
    for event in events:
        sha = event.get("original_packet_sha256")
        if sha not in allowed_hashes:
            raise CapitalTraceError("EVENT_NOT_BOUND_TO_CORRECT_ORIGINAL_SLEEVE_LEDGER")
        if profile is not None and (
                event.get("profile") != profile or
                originals_by_horizon.get(event.get("horizon")) != sha):
            raise CapitalTraceError("CAPITAL_EVENT_SOURCE_SLEEVE_OR_PROFILE_MISMATCH")
        index = event.get("source_event_index")
        if type(index) is not int or index < 0:
            return {
                "status": "MISSING_ORIGINAL_JOURNAL_EVENT_INDEX",
                "original_paper_event_completeness_verified": False,
            }
        original_events, orders = raw[sha]
        if index >= len(original_events) or (sha,index) in used:
            raise CapitalTraceError("DUPLICATED_OR_OUT_OF_RANGE_ORIGINAL_EVENT")
        source = original_events[index]
        if (not isinstance(source,dict) or
                event.get("source_event_sha256") != digest(source)):
            raise CapitalTraceError("SOURCE_EVENT_SHA256_NOT_IN_ORIGINAL_JOURNAL")
        raw_order_id = event["order_id"].split("|",2)[-1]
        order = orders.get(raw_order_id)
        if (order is None or source.get("order_id") != raw_order_id or
                source.get("ticker") != event["ticker"] or
                source.get("at") != event["at"]):
            raise CapitalTraceError("SOURCE_ORDER_OR_EVENT_TIMESTAMP_NOT_IDENTICAL")
        translate = {
            "PLACE":"SUBMITTED", "AMEND":"AMENDED",
            "CANCEL":"CANCELLED", "EXPIRE":"EXPIRED",
            "REJECT":"REJECTED", "BUY_FILL":"SIMULATED_FILL",
            "SELL_FILL":"SIMULATED_FILL",
        }
        if (source.get("kind") != translate[event["kind"]] or
                order.get("side") != (
                    "SELL" if event["kind"] == "SELL_FILL" else "BUY")):
            raise CapitalTraceError("ORIGINAL_JOURNAL_EVENT_TYPE_OR_SIDE_CHANGED")
        if event["kind"] in ("BUY_FILL","SELL_FILL","PLACE") and (
                source.get("quantity") != event["quantity"]):
            raise CapitalTraceError("ORIGINAL_ORDER_OR_FILL_QUANTITY_CHANGED")
        if event["kind"] == "PLACE":
            frozen = source.get("stage5_original_order_reservation")
            if (not isinstance(frozen,dict) or
                    digest(frozen) != source.get(
                        "stage5_original_order_reservation_sha256") or
                    not _same_amount(frozen.get("reserved_inr"),
                                     event.get("reserve_inr")) or
                    not _same_amount(frozen.get("max_fill_price_inr"),
                                     event.get("limit_price_inr")) or
                    frozen.get("quantity_remaining") != event["quantity"]):
                raise CapitalTraceError("MISSING_IMMUTABLE_ORIGINAL_SUBMIT_SNAPSHOT")
        if event["kind"] == "AMEND":
            frozen = source.get("stage5_original_amended_reservation")
            if (not isinstance(frozen, dict) or
                    digest(frozen) != source.get(
                        "stage5_original_amended_reservation_sha256") or
                    frozen.get("order_id") != raw_order_id or
                    frozen.get("remaining_quantity") !=
                    event.get("quantity_remaining") or
                    not _same_amount(frozen.get("max_fill_price_inr"),
                                     event.get("limit_price_inr")) or
                    not _same_amount(frozen.get("reserved_inr"),
                                     event.get("reserve_inr"))):
                raise CapitalTraceError("MISSING_OR_MODIFIED_ORIGINAL_ORDER_AMEND")
        if event["kind"] == "REJECT":
            from .gemini_historical_shared_capital_audit import nonnegative
            reasons = source.get("reasons")
            if (not isinstance(reasons, list) or
                    not reasons or
                    ";".join(reasons) != event.get("reason") or
                    nonnegative(event.get("released_inr")) != 0 or
                    not _same_amount(order.get("reserved_inr"), 0)):
                raise CapitalTraceError("REJECTED_SIGNAL_HAS_NONZERO_OR_UNKNOWN_RESERVATION")
        if event["kind"] in ("CANCEL","EXPIRE"):
            frozen = source.get("stage5_original_cancelled_reservation")
            if (not isinstance(frozen,dict) or
                    digest(frozen) != source.get(
                        "stage5_original_cancelled_reservation_sha256") or
                    not _same_amount(frozen.get("released_inr"),
                                     event.get("released_inr"))):
                raise CapitalTraceError("MISSING_IMMUTABLE_ORIGINAL_RELEASE_SNAPSHOT")
        if event["kind"] == "BUY_FILL":
            frozen = source.get("stage5_reservation_snapshot")
            if (not isinstance(frozen, dict) or
                    digest(frozen) != source.get(
                        "stage5_reservation_snapshot_sha256") or
                    not _same_amount(
                        frozen.get("own_remaining_after_fill_inr"),
                        event.get("remaining_reserved_inr"))):
                raise CapitalTraceError("ORIGINAL_BUY_FILL_RESERVATION_CHANGED")
        if event["kind"] == "SELL_FILL":
            frozen = source.get("stage5_original_pre_sell_policy")
            if (not isinstance(frozen,dict) or
                    digest(frozen) != source.get(
                        "stage5_original_pre_sell_policy_sha256")):
                raise CapitalTraceError("MISSING_PRE_SELL_POLICY_SOURCE_STATE")
        used.add((sha,index))
        used_source_hashes.add(sha)
    # Every original BUY reserve, its changes and releases, and every
    # executed SELL must be represented; a subset signature is insufficient.
    for sha in allowed_hashes:
        events_original, orders = raw[sha]
        for idx, event in enumerate(events_original):
            if not isinstance(event,dict):
                raise CapitalTraceError("MALFORMED_ORIGINAL_SOURCE_EVENT")
            order = orders.get(event.get("order_id"))
            if order is None:
                continue
            is_reserved_buy = (
                order.get("side")=="BUY" and
                event.get("kind") in (
                    "SUBMITTED","AMENDED","CANCELLED","EXPIRED",
                    "REJECTED","SIMULATED_FILL"))
            is_executed_sell = (
                order.get("side")=="SELL" and
                event.get("kind")=="SIMULATED_FILL")
            if (is_reserved_buy or is_executed_sell) and (sha,idx) not in used:
                raise CapitalTraceError("ORIGINAL_PAPER_ORDER_EVENT_OMITTED")
    return {
        "status": "EVERY_ORIGINAL_RESERVATION_AND_FILL_EVENT_ACCOUNTED_FOR",
        "original_paper_event_completeness_verified": True,
        "original_journals_crosschecked": len(allowed_hashes),
        "original_profile": profile,
        "original_sleeves_covered": sorted(originals_by_horizon),
        "raw_event_rows_linked": len(used),
        "broker_issued_executions_verified": False,
    }
