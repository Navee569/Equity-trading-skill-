"""F03/F10: independently signed intraday BUY *decision-chain* audit.

Optional ENTRY_DECISION_TRACE must be a constituent of the original Ed25519
reviewer-attested F10 archive, with raw issuer bytes and SHA256. It is NOT an
untrusted supplemental JSON uploaded alongside the paper fill tape.

An original AI4 decision cannot be deterministically re-generated from
market price series. Only contemporaneous signed prompt/model output evidence
can verify what happened. No receipt => UNVERIFIED, never alpha proof.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
import re

from .core import IST
from .gemini_point3_provenance import digest, clock
from .gemini_costs_stage5 import D

HASH=re.compile(r"^[a-f0-9]{64}$")
BROKERS=("UPSTOX","FYERS")


class BuyGateAuditError(ValueError):
    pass


def fail(reason):
    raise BuyGateAuditError(reason)


def _numeric(value):
    try:
        number=D(value)
    except (ValueError,TypeError,ArithmeticError) as exc:
        raise BuyGateAuditError("NONFINITE_ENTRY_DECISION_EVIDENCE") from exc
    if not number.is_finite():
        fail("NONFINITE_ENTRY_DECISION_EVIDENCE")
    return number


def _packet(packet,hashed,*,required=None):
    if not isinstance(packet,dict) or (
            not isinstance(hashed,str) or not HASH.fullmatch(hashed) or
            digest(packet)!=hashed):
        fail("ORIGINAL_SIGNED_ENTRY_PACKET_HASH_MISMATCH")
    if required is not None and not required<=set(packet):
        fail("INCOMPLETE_ORIGINAL_ENTRY_PACKET")
    return packet


def _one_minute(data,row,candidate,packet,quote,decision,*,label):
    if not isinstance(packet,dict):
        fail("ORIGINAL_COMPLETED_ONE_MINUTE_BAR_NOT_ARCHIVED")
    raw=_packet(packet.get("original_packet"),
                packet.get("original_packet_sha256"),
                required={"timestamp","open","high","low","close","volume",
                          "ticker","provider"})
    if (raw.get("ticker")!=row["ticker"] or
            raw.get("provider") not in BROKERS):
        fail("INDEPENDENT_ONE_MINUTE_SOURCE_IDENTITY_MISMATCH")
    at=clock(raw["timestamp"])
    bar_end=at+timedelta(minutes=1)
    # Legacy demands the NEXT completed 1m bar after signal. Gemini
    # deliberately retains one-minute freshness without the legacy
    # above-breakout reconfirmation constraint (Stage4 F03 audit).
    if (at.second or at.microsecond or
            at.date()!=decision.date() or
            bar_end>decision or
            decision-bar_end>timedelta(minutes=3) or
            (label=="baseline" and
             not clock(candidate["signal_at"])<bar_end)):
        fail("ONE_MINUTE_SOURCE_FRESHNESS_OR_LEGACY_RECONFIRMATION_FAILED")
    lo=_numeric(raw["low"]); hi=_numeric(raw["high"])
    close=_numeric(raw["close"])
    if (not 0<lo<=min(_numeric(raw["open"]),close) or
            hi<max(_numeric(raw["open"]),close) or
            _numeric(raw["volume"])<=0):
        fail("ARCHIVED_ONE_MINUTE_BAR_OHLCV_INVALID")
    or_high=_numeric(candidate["or_high"])
    five=[x for x in data.intraday_history(
        row["ticker"],decision.date(),decision)
        if clock(x["timestamp"])+timedelta(minutes=5)<=decision]
    if not five:
        fail("ARCHIVED_FIVE_MINUTE_CONFIRMATION_ABSENT")
    if label=="baseline" and (
            close<=or_high or _numeric(five[-1]["close"])<=or_high or
            _numeric(row["price_inr"])<=or_high or
            abs(_numeric(row["price_inr"])/close-1)>Decimal(".005")):
        fail("ORIGINAL_ONE_MINUTE_BREAKOUT_NOT_INDEPENDENTLY_RECONFIRMED")
    return at


def _ai4(trace,candidate,decision):
    proof=trace.get("ai4")
    if not isinstance(proof,dict):
        fail("ORIGINAL_BASELINE_AI4_DECISION_ARCHIVE_MISSING")
    raw=_packet(proof.get("original_packet"),
                proof.get("original_packet_sha256"),
                required={"outcome","final_judge","signal_id","decided_at",
                          "valid_until","evidence_at","rank","time_machine_status",
                          "ticker","profile"})
    if (raw.get("outcome")!="SELECT" or
            raw.get("final_judge")!="AI4" or
            raw.get("profile")!="baseline" or
            raw.get("ticker")!=trace["ticker"] or
            raw.get("signal_id")!=trace.get("signal_id") or
            type(raw.get("rank")) is not int or raw["rank"]<1 or
            raw.get("time_machine_status")!="PASS" or
            clock(raw["evidence_at"])!=clock(candidate["signal_at"]) or
            clock(raw["decided_at"])<clock(candidate["signal_at"]) or
            not clock(raw["decided_at"])<=decision<
                clock(raw["valid_until"]) or
            clock(raw["valid_until"])>
                clock(candidate["signal_at"])+timedelta(minutes=5)):
        fail("ARCHIVED_BASELINE_AI4_REPLAY_OR_TIMING_GATE_FAILED")
    # The original transcript confirms AI4 SELECT, but cannot independently
    # prove a nondeterministic model would make the same choice if rerun.
    return True


def _macro(trace,row,decision):
    proof=trace.get("macro")
    if not isinstance(proof,dict):
        fail("GEMINI_OFFICIAL_MACRO_ENTRY_EVIDENCE_MISSING")
    raw=_packet(proof.get("original_packet"),
                proof.get("original_packet_sha256"),
                required={"rbi_schedule_source","rbi_meeting_dates",
                          "budget_source","budget_day","nse_holiday_neighbors",
                          "nifty500_index_now","nifty500_previous_close",
                          "nifty500_quote_at","source_checked_at"})
    checked=clock(raw["source_checked_at"])
    if not checked<=decision or decision-checked>timedelta(minutes=10):
        fail("GEMINI_MACRO_EVIDENCE_NOT_AVAILABLE_AT_ENTRY")
    rbi=raw["rbi_schedule_source"]
    if (not isinstance(rbi,dict) or
            not str(rbi.get("url","")).startswith(
                "https://www.rbi.org.in/") or
            not HASH.fullmatch(str(rbi.get("sha256","")))):
        fail("GEMINI_RBI_OFFICIAL_SOURCE_NOT_VERIFIED")
    today=decision.date()
    if not isinstance(raw["rbi_meeting_dates"],list):
        fail("GEMINI_RBI_OFFICIAL_SCHEDULE_NOT_ARCHIVED")
    if today.isoformat() in raw["rbi_meeting_dates"]:
        fail("GEMINI_RBI_POLICY_DAY_BLACKOUT")
    from datetime import date
    try:
        dates=[date.fromisoformat(text) for text in raw["rbi_meeting_dates"]]
    except (ValueError,TypeError) as exc:
        raise BuyGateAuditError("GEMINI_RBI_OFFICIAL_SCHEDULE_INVALID") from exc
    fiscal=today.year if today.month>=4 else today.year-1
    groups=[]
    for month,year in ((4,fiscal),(6,fiscal),(8,fiscal),(10,fiscal),
                       (12,fiscal),(2,fiscal+1)):
        groups.append([d for d in dates if d.year==year and d.month==month])
    if (not 18<=len(dates)<=24 or dates!=sorted(set(dates)) or
            any(not 3<=len(group)<=4 for group in groups) or
            sum(len(g) for g in groups)!=len(dates) or
            any(any((group[i+1]-group[i]).days!=1
                    for i in range(len(group)-1)) for group in groups)):
        fail("GEMINI_RBI_OFFICIAL_SCHEDULE_INCOMPLETE_OR_CHANGED")
    budget=raw["budget_day"]
    if budget is None:
        if date_window(today):
            fail("GEMINI_BUDGET_SEASON_WITHOUT_OFFICIAL_DATE")
    else:
        from datetime import date
        if (not isinstance(raw["budget_source"],dict) or
                not str(raw["budget_source"].get("url","")).startswith((
                    "https://pib.gov.in/","https://www.pib.gov.in/",
                    "https://indiabudget.gov.in/","https://www.indiabudget.gov.in/")) or
                not HASH.fullmatch(str(raw["budget_source"].get("sha256","")))):
            fail("GEMINI_UNVERIFIED_UNION_BUDGET_ORIGIN")
        bday=date.fromisoformat(budget)
        if abs((today-bday).days)<=1:
            fail("GEMINI_BUDGET_ADJACENT_DAY_BLACKOUT")
    neighbors=raw["nse_holiday_neighbors"]
    if not isinstance(neighbors,list):
        fail("GEMINI_EXCHANGE_ADJACENT_DAY_NOT_PROVEN_CLEAR")
    expected={d.isoformat() for d in (
        today-timedelta(days=1),today+timedelta(days=1))
        if d.weekday()<5}
    if ({x.get("date") for x in neighbors if isinstance(x,dict)}!=expected or
            any(not isinstance(x,dict) or x.get("source")!=
                "SIGNED_NSE_CASH_SESSION_CALENDAR" or
                x.get("verified") is not True or
                x.get("open_on_exchange") is not True for x in neighbors)):
        fail("GEMINI_EXCHANGE_ADJACENT_DAY_NOT_PROVEN_CLEAR")
    idx_at=clock(raw["nifty500_quote_at"])
    if (idx_at>decision or
            (decision-idx_at).total_seconds()>10 or
            _numeric(raw["nifty500_previous_close"])<=0 or
            _numeric(raw["nifty500_index_now"])/
            _numeric(raw["nifty500_previous_close"])-1<=Decimal("-.015")):
        fail("GEMINI_LIVE_NIFTY500_INDEX_RISK_OFF_AT_BUY")
    return True


def date_window(day):
    from datetime import date
    return date(day.year,1,24)<=day<=date(day.year,2,7)


def _risk(trace,row,quote,decision):
    risk=trace.get("risk")
    if not isinstance(risk,dict):
        fail("ORIGINAL_PAPER_RISK_STATE_UNARCHIVED")
    original=_packet(risk.get("original_packet"),
                     risk.get("original_packet_sha256"),
                     required={
                         "mode","orders_possible","at","ticker","side",
                         "quantity","cash_before_inr",
                         "pending_buys_before_inr","other_sleeves_reserved_inr",
                         "fees_expected_inr","order_notional_inr","equity_inr",
                         "sector_exposure_before_inr","sector_limit_pct",
                         "position_exposure_before_inr","stock_limit_pct",
                         "open_position_count","max_positions",
                         "risk_per_share_inr","available_risk_inr",
                         "daily_remaining_risk_inr","entry_allowed",
                     })
    if (original["mode"]!="PAPER_ONLY" or
            original["orders_possible"] is not False or
            original["ticker"]!=row["ticker"] or
            original["side"]!="BUY" or
            original["quantity"]!=row["quantity"] or
            original["entry_allowed"] is not True or
            clock(original["at"])>decision or
            decision-clock(original["at"])>timedelta(seconds=30)):
        fail("ARCHIVED_ORIGINAL_PAPER_FILL_RISK_IDENTITY_INVALID")
    fee=_numeric(original["fees_expected_inr"])
    cash=_numeric(original["cash_before_inr"])
    qty=Decimal(row["quantity"])
    notional=_numeric(original["order_notional_inr"])
    price=_numeric(row["price_inr"])
    equity=_numeric(original["equity_inr"])
    if (price<=0 or notional<price*qty or fee<0 or equity<=0 or
            qty<=0 or cash<(
                notional+fee+_numeric(original["pending_buys_before_inr"])+
                _numeric(original["other_sleeves_reserved_inr"]))):
        fail("ARCHIVED_BUY_CASH_OR_RESERVATION_NOT_FINANCIALLY_POSSIBLE")
    max_positions=original["max_positions"]
    held=original["open_position_count"]
    if (type(max_positions) is not int or type(held) is not int or
            max_positions<1 or not 0<=held<max_positions):
        fail("ARCHIVED_PAPER_OPEN_SLOT_CAP_FAILED")
    if (notional+_numeric(original["position_exposure_before_inr"])>
            equity*_numeric(original["stock_limit_pct"])/100 or
            notional+_numeric(original["sector_exposure_before_inr"])>
            equity*_numeric(original["sector_limit_pct"])/100 or
            _numeric(original["risk_per_share_inr"])*qty+fee>
            min(_numeric(original["available_risk_inr"]),
                _numeric(original["daily_remaining_risk_inr"]))):
        fail("ARCHIVED_PRE_FILL_SYMBOL_SECTOR_OR_RISK_LIMIT_FAILED")
    # This numerical source-bound check is not an independent original
    # ledger mutation, execution fill or re-run of all hidden risk states.
    return True


def check_entry_trace(data,row,candidate,quote,*,label):
    """Prove signed decision-source consistency, not broker trade delivery.

    A matching signed packet is still a REVIEWER attestation, not an exchange
    signature. Absence of the optional source is a strict NOT_VERIFIED result.
    """
    originals=data.archive.documents.get("ENTRY_DECISION_TRACE")
    if label not in ("baseline","gemini"):
        fail("UNKNOWN_REPLAY_ENTRY_AUDIT_PROFILE")
    if not originals:
        return {
            "status":"MISSING_INDEPENDENTLY_SIGNED_ORIGINAL_BUY_GATE_TRACE",
            "full_order_execution_independently_verified":False,
        }
    all_events=data.archive.content("ENTRY_DECISION_TRACE")
    records=all_events.get("sessions",{}).get(row["signal_session"],{}).get(
        row["ticker"],[])
    if not isinstance(records,list):
        fail("INVALID_SIGNED_BUY_GATE_TRACE_COLLECTION")
    matches=[x for x in records if isinstance(x,dict) and
             x.get("fill_id")==row["fill_id"]]
    if len(matches)!=1:
        return {
            "status":"ORIGINAL_BUY_GATE_TRACE_NOT_UNIQUELY_PRESENT",
            "full_order_execution_independently_verified":False,
        }
    trace=matches[0]
    decision=clock(trace.get("decision_at"))
    fill_at=clock(row["timestamp"])
    issuer_hashes={src["issuer_raw_sha256"] for src in originals}
    if (not isinstance(trace.get("original_source_packet_sha256"),str) or
            trace["original_source_packet_sha256"] not in issuer_hashes or
            trace.get("profile")!=label or
            trace.get("horizon")!="intraday" or
            trace.get("ticker")!=row["ticker"] or
            trace.get("strategy_version")!=candidate["strategy_version"] or
            trace.get("order_id")!=row["order_id"] or
            trace.get("quote_source_sha256")!=row["quote_source_sha256"] or
            trace.get("candidate_sha256")!=digest(candidate) or
            clock(trace["decision_at"])!=clock(row["decision_at"]) or
            clock(trace["signal_at"])!=clock(candidate["signal_at"]) or
            clock(trace["fill_at"])!=fill_at or
            not clock(candidate["signal_at"])<=decision<=fill_at or
            (fill_at-decision)>timedelta(minutes=5)):
        fail("ARCHIVED_ENTRY_GATE_BUY_SOURCE_OR_CHRONOLOGY_MISMATCH")
    if (quote.get("provider") not in BROKERS or
            quote.get("entry_ready") is not True or
            clock(quote["time"])>fill_at or
            (fill_at-clock(quote["time"])).total_seconds()>10):
        fail("ORIGINAL_SIGNED_BROKER_EXECUTABLE_ENTRY_QUOTE_MISSING")
    if label=="gemini":
        from .orb_gemini import entry_quote
        try:
            entry_quote({
                "ticker":row["ticker"],"time":quote["time"],
                "provider":quote["provider"],"entry_ready":True,
                "bid":quote["bid"],"ask":quote["ask"],
                "price":row["price_inr"],
            },now=fill_at,expected=row["ticker"],
               previous_close=candidate["previous_close"],
               opening_price=candidate["session_open_price"],
               verified_normal=True)
        except (ValueError,KeyError) as exc:
            raise BuyGateAuditError(
                "INDEPENDENT_GEMINI_BROKER_PRICE_OR_SPREAD_GATE_FAILED") from exc
    _one_minute(data,row,candidate,trace.get("one_minute"),quote,
                decision,label=label)
    if label=="baseline":
        _ai4(trace,candidate,decision)
    else:
        _macro(trace,row,decision)
    _risk(trace,row,quote,decision)
    return {
        "status":"SIGNED_ORIGINAL_DECISION_CHAIN_NUMERICALLY_RECHECKED",
        "signed_gate_trace_original_source_sha256":
            trace["original_source_packet_sha256"],
        "source_reviewer_signature_verified":True,
        "original_one_minute_and_macro_ai_risk_rechecked":True,
        "full_order_execution_independently_verified":False,
        "independent_broker_order_confirmation_still_required":True,
    }
