"""Independent original overnight BUY gate audit (baseline/Gemini swing/positional).

A recomputed EOD/weekly signal and signed best-ask quote are insufficient
to prove the actual next-session paper BUY decision. This gate requires the
independently signed ORIGINAL next-session policy receipt and fill-time risk
snapshot, with original issuer byte hashes and exact paper-order identity.
Missing original receipts are UNVERIFIED; contradictions are hard errors.
"""
from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

from .gemini_historical_buy_gate_audit import (
    BROKERS, BuyGateAuditError, _packet, _risk, fail)
from .gemini_point3_provenance import clock, day, digest


def check_overnight_entry_trace(data, row, candidate, quote, *, label):
    if label not in ("baseline","gemini") or row["horizon"] not in (
            "swing","positional") or row["side"]!="BUY":
        fail("ONLY_ORIGINAL_OVERNIGHT_PAPER_BUYS_MAY_BE_AUDITED")
    signed=data.archive.documents.get("ENTRY_DECISION_TRACE")
    if not signed:
        return {"status":"MISSING_SIGNED_ORIGINAL_OVERNIGHT_BUY_DECISION"}
    all_entries=data.archive.content("ENTRY_DECISION_TRACE")
    sessions=all_entries.get("sessions",{})
    # An overnight decision belongs to its execution session, but the
    # source EOD candidate is from the strictly PREVIOUS session.
    when=clock(row["timestamp"])
    records=sessions.get(when.date().isoformat(),{}).get(row["ticker"],[])
    if not isinstance(records,list):
        fail("INVALID_SIGNED_OVERNIGHT_TRACE_LIST")
    matches=[r for r in records if isinstance(r,dict)
             and r.get("fill_id")==row["fill_id"]
             and r.get("profile")==label]
    if not matches:
        return {"status":"ORIGINAL_SIGNED_OVERNIGHT_ORDER_RECEIPT_MISSING"}
    if len(matches)!=1:
        fail("DUPLICATED_ORIGINAL_OVERNIGHT_ENTRY_RECEIPT")
    trace=matches[0]
    required={
        "fill_id","order_id","ticker","profile","horizon",
        "strategy_version","candidate_sha256","quote_source_sha256",
        "original_source_packet_sha256","signal_at","decision_at",
        "fill_at","execution_gate","risk",
    }
    if set(trace)!=required:
        fail("NONCANONICAL_ORIGINAL_OVERNIGHT_ENTRY_GATE_RECEIPT")
    original_hashes={r["issuer_raw_sha256"] for r in signed}
    decided=clock(trace["decision_at"])
    signal=clock(trace["signal_at"])
    original_signal=clock(candidate["asof_decision_at"])
    if (trace["original_source_packet_sha256"] not in original_hashes or
            trace["fill_id"]!=row["fill_id"] or
            trace["order_id"]!=row["order_id"] or
            trace["ticker"]!=row["ticker"] or
            trace["profile"]!=label or
            trace["horizon"]!=row["horizon"] or
            trace["strategy_version"]!=row["strategy_version"] or
            trace["strategy_version"]!=candidate["strategy_version"] or
            trace["candidate_sha256"]!=digest(candidate) or
            trace["quote_source_sha256"]!=row["quote_source_sha256"] or
            signal!=original_signal or
            signal.date()>=when.date() or
            day(candidate["signal_session"])!=signal.date() or
            decided!=clock(row["decision_at"]) or
            clock(trace["fill_at"])!=when or
            not signal<decided<=when or
            (when-decided)>timedelta(minutes=5)):
        fail("ORIGINAL_OVERNIGHT_ENTRY_SOURCE_OR_CHRONOLOGY_MISMATCH")
    execution=_packet(
        trace["execution_gate"].get("original_packet"),
        trace["execution_gate"].get("original_packet_sha256"),
        required={
            "mode","orders_possible","profile","horizon","ticker",
            "strategy_version","order_id","quantity","market_session",
            "session_kind","entry_allowed","decision_at",
            "entry_window_start","entry_window_end",
            "best_bid_inr","best_ask_inr","best_ask_size",
            "nse_circuit_clear","source_provider",
            "quote_source_sha256","original_signal_sha256",
        },
    )
    from .gemini_point3_signal_research import _at
    from .gemini_historical_buy_gate_audit import _numeric
    if (execution["mode"]!="PAPER_ONLY" or
            execution["orders_possible"] is not False or
            execution["profile"]!=label or
            execution["horizon"]!=row["horizon"] or
            execution["ticker"]!=row["ticker"] or
            execution["strategy_version"]!=row["strategy_version"] or
            execution["order_id"]!=row["order_id"] or
            execution["quantity"]!=row["quantity"] or
            execution["market_session"]!=when.date().isoformat() or
            execution["session_kind"]!="NORMAL" or
            execution["entry_allowed"] is not True or
            execution["nse_circuit_clear"] is not True or
            clock(execution["decision_at"])!=decided or
            clock(execution["entry_window_start"])>decided or
            clock(execution["entry_window_end"])<=decided or
            clock(execution["entry_window_end"]).date()!=when.date() or
            execution["original_signal_sha256"]!=digest(candidate) or
            execution["quote_source_sha256"]!=row["quote_source_sha256"]):
        fail("SIGNED_OVERNIGHT_ORIGINAL_POLICY_NOT_AN_ASOF_BUY_PERMISSION")
    if (quote.get("provider") not in BROKERS or
            execution["source_provider"]!=quote["provider"] or
            clock(quote["time"])>when or
            (when-clock(quote["time"])).total_seconds()>15 or
            _numeric(quote["bid"])!=_numeric(execution["best_bid_inr"]) or
            _numeric(quote["ask"])!=_numeric(execution["best_ask_inr"]) or
            _numeric(row["price_inr"])<_numeric(quote["ask"]) or
            type(execution["best_ask_size"]) is not int or
            execution["best_ask_size"]<row["quantity"]):
        fail("OVERNIGHT_EXECUTABLE_SIGNED_BROKER_QUOTE_NOT_PROVED")
    if (data.kind.get(when.date())!="NORMAL" or
            when.date() not in data.sessions or
            candidate["signal_session"]>=when.date().isoformat()):
        fail("OVERNIGHT_BUY_NOT_FROM_HISTORICALLY_VERIFIED_NSE_SESSION")
    if (label=="gemini" and row["horizon"]=="swing" and not (
            decided.hour==9 and 20<=decided.minute<25)):
        fail("GEMINI_SWING_SIGNED_DECISION_OUTSIDE_0920_WINDOW")
    if (label=="gemini" and row["horizon"]=="positional" and not (
            10<=decided.hour<11)):
        fail("GEMINI_POSITIONAL_SIGNED_DECISION_OUTSIDE_10AM_WINDOW")
    # Fee, slot, sector, risk budget, cross-sleeve reservation arithmetic
    # are checked from the signed original PRE-FILL paper decision. A
    # separate original CAPTURE_EVENT_TRACE later verifies reservation
    # lifecycle and one true global capital ledger.
    _risk(trace,row,quote,decided)
    return {
        "status":"SIGNED_ORIGINAL_OVERNIGHT_DECISION_AND_RISK_RECHECKED",
        "source_signed_issuer_raw_sha256":trace["original_source_packet_sha256"],
        "independent_eod_signal_sha256":digest(candidate),
        "original_policy_and_risk_numerically_rechecked":True,
        "independent_broker_order_delivery_still_not_verified":True,
    }
