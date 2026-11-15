"""F03/F10 independent, fail-closed original historical SELL decision gate.

Source signals identify *possible* exits. A causal SELL requires a specific
historical position, original decision and issuer quote source tied to the
actual paper fill. Reviewer signatures attest review, not broker execution.
No network, order routing, capital mutation or synthetic SELL generation.
"""
from __future__ import annotations

from datetime import datetime, time
from decimal import Decimal, InvalidOperation

from .gemini_point3_provenance import clock, day, digest
from .gemini_point3_signal_research import _verify_one_archived_quote


class SellGateAuditError(ValueError):
    pass


def reject(code):
    raise SellGateAuditError(code)


def money(value):
    try:
        number = Decimal(str(value))
        if not number.is_finite() or number <= 0:
            raise ValueError()
        return number
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise SellGateAuditError("INVALID_OR_NONPOSITIVE_EXIT_THRESHOLD") from exc


def _original_trace(data, row, label):
    if "EXIT_DECISION_TRACE" not in data.archive.documents:
        return None
    observed = clock(row["timestamp"])
    docs = data.archive.content("EXIT_DECISION_TRACE")
    if set(docs) != {"schema", "kind", "sessions"} or docs["kind"] != "EXIT_DECISION_TRACE":
        reject("EXIT_TRACE_SOURCE_SCHEMA_INVALID")
    session = docs["sessions"].get(observed.date().isoformat(), {})
    if not isinstance(session, dict):
        reject("EXIT_TRACE_SESSION_MALFORMED")
    records = session.get(row["ticker"], [])
    if not isinstance(records, list):
        reject("EXIT_TRACE_POSITION_SOURCE_MALFORMED")
    found = [record for record in records if isinstance(record, dict)
             and record.get("fill_id") == row["fill_id"]
             and record.get("profile") == label]
    if len(found) > 1:
        reject("DUPLICATE_ORIGINAL_EXIT_DECISION_RECEIPT")
    return found[0] if found else None


def check_exit_trace(data, row, label, position, source_candidates,\n                     entry_signal=None):
    """Check original signed decision, as-of position and independent trigger.

    Returns an explicit INCOMPLETE status if the external signed evidence is
    not supplied. Tampered or internally contradictory evidence raises.
    The original broker SELL fill remains unverified by this read-only audit.
    """
    if row["side"] != "SELL":
        reject("EXIT_CHECK_REQUIRES_SELL_FILL")
    trace = _original_trace(data, row, label)
    if trace is None:
        return {"status": "MISSING_SIGNED_ORIGINAL_EXIT_DECISION_TRACE"}
    fields = {
        "fill_id", "order_id", "profile", "horizon", "ticker",
        "strategy_version", "source", "original_packet_sha256",
        "trigger_at", "decision_at", "position", "position_sha256",
        "policy", "policy_sha256", "observation", "observation_sha256",
    }
    if set(trace) != fields:
        reject("INCOMPLETE_OR_AMBIGUOUS_ORIGINAL_EXIT_TRACE")
    if any(trace[k] != row[k] for k in
           ("fill_id", "order_id", "horizon", "ticker", "strategy_version")):
        reject("ORIGINAL_SELL_TRACE_FILL_OR_VERSION_MISMATCH")
    if trace["profile"] != label or trace["source"] != "ORIGINAL_PAPER_EXIT_DECISION":
        reject("ORIGINAL_SELL_SOURCE_PROFILE_INVALID")
    raw_hashes = {item["issuer_raw_sha256"] for item in
                  data.archive.documents["EXIT_DECISION_TRACE"]}
    if trace["original_packet_sha256"] not in raw_hashes:
        reject("SELL_TRACE_NOT_BOUND_TO_SIGNED_ORIGINAL_ISSUER_BYTES")
    for field in ("position", "policy", "observation"):
        obj = trace[field]
        if not isinstance(obj, dict) or digest(obj) != trace[field + "_sha256"]:
            reject("ORIGINAL_SELL_TRACE_COMPONENT_HASH_INVALID")
    when = clock(row["timestamp"])
    triggered = clock(trace["trigger_at"])
    decided = clock(trace["decision_at"])
    if not triggered <= decided <= when or triggered.date() != when.date() and (
            trace["policy"].get("mode") != "EOD_STRUCTURE"):
        reject("SELL_DECISION_LOOKAHEAD_OR_UNRELATED_SESSION")
    if clock(row["decision_at"]) > when:
        reject("PAPER_SELL_REPLAY_DECISION_IS_IN_FUTURE")
    # A historical position is identified by the opening fill and its exact
    # pre-SELL quantity, never by a ticker that happens to be held later.
    if (position is None or set(trace["position"]) != {
            "opened_at", "quantity_before", "source_buy_signal_session"} or
            trace["position"]["opened_at"] != position["opened_at"] or
            trace["position"]["source_buy_signal_session"] !=
            position["source_buy_signal_session"] or
            type(trace["position"]["quantity_before"]) is not int or
            trace["position"]["quantity_before"] != position["quantity"] or
            position["quantity"] < row["quantity"] or
            clock(position["opened_at"]) > triggered):
        reject("EXIT_RECEIPT_IS_NOT_FOR_THE_POSITION_SOLD")
    policy = trace["policy"]
    if (not isinstance(policy.get("mode"), str) or
            not isinstance(policy.get("reason"), str) or
            not policy["reason"]):
        reject("EXIT_POLICY_REASON_OR_MODE_MISSING")
    if trace["observation"]:
        obs = trace["observation"]
        if set(obs) != {
                "time", "provider", "bid_inr", "quote_source_sha256"}:
            reject("EXIT_SOURCE_OBSERVATION_FIELDS_INVALID")
        seen = clock(obs["time"])
        if seen > triggered:
            reject("EXIT_OBSERVATION_AFTER_TRIGGER")
        exact = [
            quote for quote in data.archived_quotes(row["ticker"], seen.date())
            if clock(quote["time"]) == seen
            and quote["provider"] == obs["provider"]
            and money(quote["bid"]) == money(obs["bid_inr"])
            and isinstance(quote.get("source_packet"), dict)
            and digest(quote["source_packet"]) == obs["quote_source_sha256"]
        ]
        if len(exact) != 1:
            reject("ORIGINAL_SELL_OBSERVATION_NOT_IN_SIGNED_LEVEL1")
    # Independently check the *actual SELL fill* quote too, regardless of
    # when the triggering quote was seen.
    _verify_one_archived_quote(data, row)
    mode = policy["mode"]
    if mode in ("QUOTE_STOP", "QUOTE_TARGET"):
        if not trace["observation"] or set(policy) != {
                "mode", "reason", "threshold_inr"}:
            reject("ORIGINAL_EXIT_PRICE_POLICY_MALFORMED")
        threshold = money(policy["threshold_inr"])
        # A threshold typed into the original decision receipt is not an
        # independent policy reconstruction. Recompute the protected exit
        # level from the actual opening price and preserved entry formula.
        if not isinstance(entry_signal, dict):
            return {"status": "SELL_MISSING_INDEPENDENT_ORIGINAL_ENTRY_POLICY"}
        original_entry = money(position["initial_fill_inr"])
        expected = None
        if label == "gemini" and row["horizon"] == "intraday":
            from .orb_gemini import actual_bracket
            try:
                stop, target, _ = actual_bracket(
                    original_entry, entry_signal["stop_inr"])
            except (ValueError, KeyError):
                return {"status": "GEMINI_INTRADAY_BRACKET_NOT_RECONSTRUCTED"}
            expected = stop if mode == "QUOTE_STOP" else target
        elif label == "baseline" and row["horizon"] == "swing":
            # T2 needs separate proof that T1 was filled and its order
            # state advanced; do not infer this from today's quote alone.
            key = ("initial_stop_reference" if mode == "QUOTE_STOP"
                   else "target_t1_reference")
            if entry_signal.get(key) is not None:
                expected = money(entry_signal[key])
        elif label == "gemini" and row["horizon"] == "swing" and (
                mode == "QUOTE_STOP"):
            atr = entry_signal.get("atr14")
            if atr is not None:
                # Live catastrophe is 5 ATR; the 2 ATR entry stop is a
                # separate nominal risk reference and must not be treated
                # as the intraday protective execution threshold.
                expected = original_entry - 5 * money(atr)
        elif label == "gemini" and row["horizon"] == "positional" and (
                mode == "QUOTE_STOP"):
            expected = original_entry * Decimal(".80")
        if expected is None or abs(expected - threshold) > Decimal(".01"):
            return {"status": "SELL_POLICY_THRESHOLD_NOT_INDEPENDENTLY_REPRODUCED"}
        bid = money(trace["observation"]["bid_inr"])
        if ((mode == "QUOTE_STOP" and bid > threshold) or
                (mode == "QUOTE_TARGET" and bid < threshold)):
            reject("SELL_QUOTE_DID_NOT_TRIGGER_RECORDED_POLICY")
        if (when - triggered).total_seconds() > 300:
            return {"status": "EXIT_TRIGGER_TO_SELL_LATENCY_NOT_PROVED",
                    "trigger_at": triggered.isoformat()}
    elif mode == "REGULAR_TIME_FLAT":
        if (row["horizon"] != "intraday" or
                data.kind.get(when.date()) != "NORMAL" or
                triggered.time() < time(15, 5) or
                set(policy) != {"mode", "reason"}):
            reject("INVALID_REGULAR_SESSION_TIME_EXIT_PROOF")
    elif mode == "EOD_STRUCTURE":
        if set(policy) != {"mode", "reason", "signal_session"}:
            reject("INCOMPLETE_EOD_OR_REBALANCE_SELL_REASON")
        matching = [
            x for x in source_candidates
            if x["ticker"] == row["ticker"]
            and x["reason"] == policy["reason"]
            and x["signal_session"] == policy["signal_session"]
            and clock(x["decision_at"]) == triggered
            and day(x["signal_session"]) < when.date()
            and clock(position["opened_at"]) < triggered
        ]
        if len(matching) != 1:
            reject("EOD_SELL_NOT_REGENERATED_FROM_ORIGINAL_SOURCE")
    elif mode == "TRAILING_STOP":
        # A signed trailing threshold alone does not establish the actual
        # earlier high watermark / every peak-update event. Never treat it
        # as independently reconstructed without a full tick/state chain.
        return {"status": "TRAILING_STOP_REQUIRES_COMPLETE_PEAK_EVENT_STREAM"}
    else:
        return {"status": "UNSUPPORTED_INDEPENDENT_EXIT_POLICY_" + mode}
    if clock(row["timestamp"]) < clock(trace["decision_at"]):
        reject("SELL_EXECUTED_BEFORE_ORIGINAL_DECISION")
    return {
        "status": "SIGNED_ORIGINAL_EXIT_CHAIN_RECONSTRUCTED",
        "mode": mode,
        "reason": policy["reason"],
        "decision_at": decided.isoformat(),
        "trigger_at": triggered.isoformat(),
        "original_issuer_raw_sha256": trace["original_packet_sha256"],
        "full_broker_order_execution_independently_verified": False,
    }
