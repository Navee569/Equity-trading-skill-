"""F04/F10 strict cross-sleeve historical paper reservation event reconstruction.

Unlike a single prefill cash screenshot, an independently signed complete
order-event chronology can establish when BUY reservations appeared,
changed, filled, expired and released across intraday/swing/positional.
This offline auditor never changes the live paper ledgers and never
converts a hypothetical signal into an executed order.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date
from decimal import Decimal, InvalidOperation

from .gemini_costs_stage5 import D, rup, apply_fill
from .gemini_point3_provenance import clock, digest
from .gemini_stage5_replay import Evidence, HORIZONS, _checked_fill_reservations


class CapitalTraceError(ValueError):
    pass


def refuse(code):
    raise CapitalTraceError(code)


def nonnegative(value):
    try:
        x = D(value)
        if not isinstance(x, Decimal) or not x.is_finite() or x < 0:
            refuse("NEGATIVE_OR_NONFINITE_CAPITAL_AMOUNT")
        return rup(x)
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise CapitalTraceError("INVALID_CAPITAL_EVENT_AMOUNT") from exc


def integer(value):
    if type(value) is not int or value < 1:
        refuse("INVALID_POSITIVE_ORDER_QUANTITY")
    return value


def _events(data, profile):
    if "CAPITAL_EVENT_TRACE" not in data.archive.documents:
        return None
    doc = data.archive.content("CAPITAL_EVENT_TRACE")
    if set(doc) != {"schema", "kind", "sessions"} or (
            doc["kind"] != "CAPITAL_EVENT_TRACE" or
            not isinstance(doc["sessions"], dict)):
        refuse("INVALID_ORIGINAL_CAPITAL_JOURNAL_SCHEMA")
    hashes = {
        item["issuer_raw_sha256"]
        for item in data.archive.documents["CAPITAL_EVENT_TRACE"]
    }
    found = []
    for session, profiles in sorted(doc["sessions"].items()):
        from .gemini_point3_provenance import day
        d = day(session)
        if not isinstance(profiles, dict):
            refuse("INVALID_CAPITAL_TRACE_SESSION_MAP")
        for account_key, rows in profiles.items():
            if account_key not in (
                    profile, *(profile+"|"+h for h in HORIZONS)):
                continue
            if not isinstance(rows, list):
                refuse("BAD_PROFILE_ORDER_EVENT_COLLECTION")
            for event in rows:
                if (not isinstance(event, dict) or
                        event.get("original_packet_sha256") not in hashes or
                        clock(event.get("at")).date() != d or
                        (account_key != profile and event.get("horizon") !=
                         account_key.split("|",1)[1])):
                    refuse("ORIGINAL_CAPITAL_EVENT_HAS_NO_SIGNED_ISSUER_PROVENANCE")
                found.append(event)
    # Multiple independently signed horizon partitions are merged into a
    # single profile's strictly sequenced portfolio chronology.
    found.sort(key=lambda event: event.get("seq", -1))
    return found


def audit_shared_capital(data, evidence):
    """Require signed original order lifecycle evidence for both profiles.

    A missing archive is an incomplete result; contradictory signed
    records, missing fills, overbooking, impossible releases or lookahead
    hard fail. Returns amounts per profile, not a profitability claim.
    """
    if not isinstance(evidence, Evidence):
        refuse("CAPITAL_AUDIT_REQUIRES_REAL_HISTORICAL_PAPER_TAPE")
    profiles = {}
    for profile in ("baseline", "gemini"):
        rows = _events(data, profile)
        if rows is None:
            return {"status": "MISSING_SIGNED_SHARED_CAPITAL_ORDER_JOURNAL",
                    "fully_reconstructed": False,
                    "broker_order_delivery_verified": False}
        fills = evidence.validated_fills(profile)
        fill_index = {x["fill_id"]: x for x in fills}
        used_fill = set()
        used_id = set()
        previous_hash = "0" * 64
        last_at = None
        cash = dict(evidence.sleeves)
        pending = {}
        inventory = defaultdict(int)
        fee_book = []
        cancelled = 0
        partial = 0
        sequence = 0
        for item in rows:
            sequence += 1
            common = {
                "seq", "event_id", "kind", "at", "profile",
                "horizon", "ticker", "order_id", "original_packet_sha256",
                "previous_event_sha256",
            }
            kind = item.get("kind")
            by_kind = {
                "PLACE": {"quantity", "limit_price_inr", "reserve_inr", "sector"},
                "AMEND": {"quantity_remaining", "limit_price_inr", "reserve_inr"},
                "CANCEL": {"reason", "released_inr"},
                "EXPIRE": {"reason", "released_inr"},
                "REJECT": {"reason", "released_inr"},
                "BUY_FILL": {"fill_id", "quantity", "remaining_reserved_inr"},
                "SELL_FILL": {"fill_id", "quantity"},
            }
            source_link = {"source_event_index", "source_event_sha256"}
            if (kind not in by_kind or set(item) not in (
                    common | by_kind.get(kind,set()),
                    common | by_kind.get(kind,set()) | source_link) or
                    item.get("seq") != sequence or
                    not isinstance(item.get("event_id"), str) or
                    not item["event_id"] or
                    item["event_id"] in used_id or
                    item.get("previous_event_sha256") != previous_hash or
                    item.get("profile") != profile or
                    item.get("horizon") not in HORIZONS or
                    not isinstance(item.get("order_id"), str) or
                    not item["order_id"] or
                    not isinstance(item.get("ticker"), str) or
                    not item["ticker"].endswith(".NS")):
                refuse("CAPITAL_EVENT_SEQUENCE_HASH_OR_IDENTITY_INVALID")
            used_id.add(item["event_id"])
            at = clock(item["at"])
            if last_at is not None and at < last_at:
                refuse("BACKDATED_RESERVATION_OR_FILL_RELEASE")
            if at > evidence.capture:
                refuse("FUTURE_CAPITAL_EVENT_AFTER_PAPER_CAPTURE")
            last_at = at
            previous_hash = digest(item)
            horizon = item["horizon"]
            ticker = item["ticker"]
            order_id = item["order_id"]
            key = (horizon, order_id)
            qty = item.get("quantity")
            if kind == "PLACE":
                quantity = integer(qty)
                maximum = nonnegative(item["limit_price_inr"])
                reserve = nonnegative(item["reserve_inr"])
                if (maximum <= 0 or reserve < rup(quantity * maximum) or
                        not isinstance(item["sector"], str) or
                        len(item["sector"].strip()) < 2):
                    refuse("BUY_NOT_FULLY_RESERVED_AT_ORDER_PLACEMENT")
                if key in pending or any(
                        o == order_id for _, o in pending):
                    refuse("REUSED_PENDING_ORDER_ID_OR_DUPLICATE_PLACEMENT")
                if any(p["ticker"] == ticker for p in pending.values()) or any(
                        k[1] == ticker and k[0] != horizon and v > 0
                        for k, v in inventory.items()):
                    refuse("CROSS_SLEEVE_BUY_DUPLICATION_AT_RESERVATION")
                pending[key] = {
                    "ticker": ticker, "remaining": quantity,
                    "maximum": maximum, "reserved": reserve,
                    "sector": item["sector"],
                }
            elif kind == "AMEND":
                order = pending.get(key)
                if order is None or order["ticker"] != ticker:
                    refuse("AMEND_WITHOUT_LIVE_ORIGINAL_RESERVATION")
                order["remaining"] = integer(item["quantity_remaining"])
                order["maximum"] = nonnegative(item["limit_price_inr"])
                order["reserved"] = nonnegative(item["reserve_inr"])
                if (order["maximum"] <= 0 or order["reserved"] <
                        rup(order["remaining"] * order["maximum"])):
                    refuse("UNFUNDED_PENDING_ORDER_AMENDMENT")
            elif kind == "REJECT":
                # A rejected *proposal* has no placed order and must not
                # release, debit or replenish any existing reservation.
                if (key in pending or
                        not isinstance(item["reason"], str) or
                        not item["reason"] or
                        nonnegative(item["released_inr"]) != 0):
                    refuse("REJECTED_ENTRY_RELEASED_NONEXISTENT_RESERVATION")
                cancelled += 1
            elif kind in ("CANCEL", "EXPIRE"):
                order = pending.pop(key, None)
                if (order is None or order["ticker"] != ticker or
                        not isinstance(item["reason"], str) or
                        not item["reason"] or
                        nonnegative(item["released_inr"]) != order["reserved"]):
                    refuse("CANCELLATION_DID_NOT_RELEASE_ACTUAL_LOCK")
                cancelled += 1
            else:
                fill_id = item["fill_id"]
                row = fill_index.get(fill_id)
                if (row is None or fill_id in used_fill or
                        row["side"] != ("BUY" if kind == "BUY_FILL" else "SELL") or
                        row["order_id"] != order_id or
                        row["horizon"] != horizon or row["ticker"] != ticker or
                        clock(row["timestamp"]) != at or
                        row["quantity"] != integer(qty)):
                    refuse("CAPITAL_ORDER_EVENT_DOES_NOT_MATCH_PAPER_FILL")
                used_fill.add(fill_id)
                original = {k: row[k] for k in (
                    "fill_id", "order_id", "ticker", "product", "side",
                    "timestamp", "quantity", "price_inr")}
                fee_book, fees, was_new = apply_fill(
                    fee_book, original, counterfactual=at.date() < date(2026,3,1))
                if not was_new:
                    refuse("DUPLICATE_CHARGED_HISTORICAL_FILL")
                fee = nonnegative(fees["total_inr"])
                amount = rup(nonnegative(row["price_inr"]) * row["quantity"])
                stock_key = (horizon, ticker)
                if kind == "BUY_FILL":
                    order = pending.get(key)
                    if (order is None or order["ticker"] != ticker or
                            order["remaining"] < row["quantity"]):
                        refuse("BUY_FILL_WITHOUT_VALID_OPEN_RESERVATION")
                    proof = _checked_fill_reservations(row)
                    if proof["own_reserved_before_fill_inr"] != order["reserved"]:
                        refuse("PREFILL_OWN_RESERVATION_DIFFERS_FROM_ORIGINAL_LEDGER")
                    other_in_sleeve = {
                        other_key[1]: state for other_key, state in pending.items()
                        if other_key != key and other_key[0] == horizon}
                    if rup(sum((s["reserved"] for s in other_in_sleeve.values()),
                               Decimal(0))) != proof["other_orders_reserved_inr"]:
                        refuse("PREFILL_PENDING_ORDER_LOCKS_DISAGREE")
                    normalized_original_ids = {
                        p["order_id"]: p for p in proof["other_pending_buys"]}
                    if set(normalized_original_ids) != {
                            x.rsplit("|", 1)[-1] for x in other_in_sleeve}:
                        refuse("PREFILL_OTHER_ORDER_IDENTITIES_DISAGREE")
                    for pending_id, current in other_in_sleeve.items():
                        original = normalized_original_ids[
                            pending_id.rsplit("|", 1)[-1]]
                        if (original["ticker"] != current["ticker"] or
                                original["sector"] != current["sector"] or
                                original["remaining_quantity"] != current["remaining"] or
                                nonnegative(original["reserved_inr"]) !=
                                current["reserved"] or
                                nonnegative(original["max_fill_price_inr"]) !=
                                current["maximum"]):
                            refuse("PREFILL_ORIGINAL_PENDING_ORDER_DETAILS_MISMATCH")
                    if row["sector"] != order["sector"]:
                        refuse("BUY_ORDER_SECTOR_NOT_SAME_AS_PAPER_FILL")
                    order["remaining"] -= row["quantity"]
                    remaining = nonnegative(item["remaining_reserved_inr"])
                    if (remaining > order["reserved"] or
                            remaining < rup(order["remaining"] * order["maximum"]) or
                            remaining != proof["own_remaining_after_fill_inr"]):
                        refuse("PARTIAL_BUY_FILL_RESERVATION_RELEASE_INVALID")
                    order["reserved"] = remaining
                    if order["remaining"] == 0:
                        if remaining != 0:
                            refuse("FULL_BUY_FILL_LEFT_UNRELEASED_RESERVATION")
                        del pending[key]
                    else:
                        partial += 1
                    if cash[horizon] < amount + fee:
                        refuse("EXECUTED_BUY_EXCEEDED_SLEEVE_CASH")
                    cash[horizon] = rup(cash[horizon] - amount - fee)
                    inventory[stock_key] += row["quantity"]
                else:
                    if inventory[stock_key] < row["quantity"]:
                        refuse("SELL_FILLED_WITHOUT_EXISTING_SLEEVE_INVENTORY")
                    inventory[stock_key] -= row["quantity"]
                    cash[horizon] = rup(cash[horizon] + amount - fee)
            # Check reservations after *every* change including same-second
            # cancellations. No pre-end-of-day order can use future proceeds.
            by_sleeve = defaultdict(Decimal)
            for (h, _), order in pending.items():
                by_sleeve[h] += order["reserved"]
            if any(cash[h] < rup(by_sleeve[h]) for h in HORIZONS):
                refuse("SHARED_CAPITAL_PENDING_RESERVATIONS_OVERSUBSCRIBED")
            if sum(cash.values()) < sum(by_sleeve.values()):
                refuse("CROSS_SLEEVE_PORTFOLIO_CASH_OVERCOMMITTED")
        if used_fill != set(fill_index):
            refuse("PAPER_FILLS_MISSING_FROM_SIGNED_CAPITAL_EVENT_TRACE")
        from .gemini_historical_original_journal_crosscheck import (
            verify_original_journal_events)
        source_check = verify_original_journal_events(data, rows, profile=profile)
        profiles[profile] = {
            "events": sequence,
            "independent_original_event_crosscheck": source_check,
            "matched_fills": len(used_fill),
            "cancelled_or_expired_or_rejected": cancelled,
            "partial_buy_fill_events": partial,
            "open_pending_buy_orders_at_capture": len(pending),
            "reserved_at_capture_inr": str(rup(sum(
                (o["reserved"] for o in pending.values()), Decimal(0)))),
            "cash_at_capture_by_sleeve_inr": {
                h: str(cash[h]) for h in HORIZONS},
            "unfilled_buy_reservations_accounted_for": True,
        }
    original_complete = all(
        p["independent_original_event_crosscheck"].get(
            "original_paper_event_completeness_verified") is True
        for p in profiles.values())
    return {
        "status": (
            "SIGNED_CHRONOLOGICAL_CROSS_SLEEVE_ORDER_EVENTS_RECONSTRUCTED"
            if original_complete else
            "CAPITAL_ARITHMETIC_MATCHED_ORIGINAL_EVENT_COVERAGE_MISSING"),
        "fully_reconstructed": original_complete,
        "arithmetic_reconstructed": True,
        "original_paper_event_completeness_verified": original_complete,
        "profiles": profiles,
        "signed_source_archive_identity_sha256": data.archive.identity,
        "original_issuer_source_authenticity_still_requires_review": True,
        "broker_order_delivery_verified": False,
        "trading_mode": "PAPER_ONLY",
    }
