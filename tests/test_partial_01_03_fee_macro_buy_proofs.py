"""Adversarial paper-only tests for partial-finding fixes 1–3.

Delegated to Codex; no network, real broker, VM or production accounts.
Test contract notes are synthetic and MUST NOT be accepted as real account proof.
"""
from datetime import date,datetime,timedelta
from hashlib import sha256
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from india_trader.core import IST
from india_trader.gemini_costs_stage5 import apply_fill
from india_trader.gemini_account_contract_note_audit import (
    audit, ContractNoteAuditError)
from india_trader.orb_macro_official_sync import (
    extract_rbi_schedule, extract_budget, refresh, OfficialMacroError)
from india_trader.orb_macro_blackout import entry_clear, MacroBlackoutError
from india_trader.gemini_point3_provenance import digest
from india_trader.gemini_historical_buy_gate_audit import (
    check_entry_trace, BuyGateAuditError)


def _as_json(path,document):
    path.write_text(json.dumps(document,indent=2,sort_keys=True),encoding="utf8")


def _note_files(tmp_path):
    original=tmp_path/"fake-original-contract-note.pdf"
    original.write_bytes(b"%PDF-mock-test-not-a-real-upstox-note\n")
    fill={
        "fill_id":"MOCK-001","order_id":"MOCK-ORD-001",
        "ticker":"ABC.NS","product":"D","side":"BUY",
        "timestamp":"2026-11-13T11:31:00+05:30",
        "quantity":10,"price_inr":"100.00",
    }
    _,charge,_=apply_fill([],fill)
    row={
        "schema":1,"broker":"UPSTOX",
        "account_reference_sha256":"c"*64,
        "note_number":"TEST-NOT-REAL",
        "note_date":"2026-11-13",
        "original_contract_note_filename":original.name,
        "original_contract_note_sha256":sha256(original.read_bytes()).hexdigest(),
        "source_type":"ORIGINAL_BROKER_ISSUED_CONTRACT_NOTE",
        "operator_transcribed_from_original":True,
        "verified_at":"2026-11-14T12:00:00+05:30",
        "fills":[fill],
        "charges":{k:v for k,v in charge.items() if k!="total_inr"},
        "reported_total_fees_inr":charge["total_inr"],
        "ipft_disclosure":"EXPLICIT_SEPARATE_COMPONENT",
    }
    doc=tmp_path/"synthetic-transcribed-note.json"
    _as_json(doc,row)
    return original,doc,row


def test_f01_real_note_audit_workflow_reconciles_itemized_model_without_ledger_mutation(tmp_path):
    original,receipt,_=_note_files(tmp_path)
    before=original.read_bytes(),receipt.read_bytes()
    result=audit(original,receipt,
                 now=datetime(2026,11,15,11,0,tzinfo=IST))
    assert result["status"]=="ACCOUNT_NOTE_ITEMIZED_FEES_MATCH_PUBLIC_MODEL"
    assert result["model_comparison"]["account_specific_tariff_verified"] is True
    assert result["original_broker_note_authenticity_independently_confirmed"] is False
    assert result["account_specific_tariff_safe_to_activate_for_NEW_orders"] is False
    assert (original.read_bytes(),receipt.read_bytes())==before
    assert "note_number" not in result


def test_f01_separately_undisclosed_ipft_cannot_fake_full_reconciliation(tmp_path):
    original,receipt,data=_note_files(tmp_path)
    data["ipft_disclosure"]="INCLUDED_IN_EXCHANGE_FEE"
    _as_json(receipt,data)
    with pytest.raises(ContractNoteAuditError,
                       match="IPFT_NOT_INDEPENDENTLY_ITEMIZED"):
        audit(original,receipt)


def test_f01_original_note_modified_after_transcription_refuses_match(tmp_path):
    original,receipt,_=_note_files(tmp_path)
    original.write_bytes(b"changed different source bytes")
    with pytest.raises(ContractNoteAuditError,
                       match="UNTRUSTED_OR_INCOMPLETE_ACCOUNT_NOTE"):
        audit(original,receipt)


def _rbi_html(fiscal):
    nxt=fiscal+1
    return (f"<html><h1>Meeting Schedule of the Monetary Policy Committee for "
            f"{fiscal}-{nxt}</h1>"
            f"<p>April 6, 7 and 8, {fiscal}</p>"
            f"<p>June 3, 4 and 5, {fiscal}</p>"
            f"<p>August 3, 4 and 5, {fiscal}</p>"
            f"<p>October 5, 6 and 7, {fiscal}</p>"
            f"<p>December 2, 3 and 4, {fiscal}</p>"
            f"<p>February 3, 4 and 5, {nxt}</p></html>").encode()


def test_macro_future_official_rbi_schedule_is_parsed_into_18_real_meeting_dates():
    now=datetime(2027,4,1,10,0,tzinfo=IST)
    output=extract_rbi_schedule(
        _rbi_html(2027),
        "https://www.rbi.org.in/Scripts/BS_PressReleaseDisplay.aspx?prid=70000",
        now=now)
    assert output["fiscal_year"]==2027
    assert len(output["meeting_dates"])==18
    assert "2027-12-04" in output["meeting_dates"]
    assert output["published_through"]=="2028-02-05"


def test_macro_bad_unofficial_publication_never_authorizes_future_buy():
    with pytest.raises(OfficialMacroError,
                       match="SOURCE_HOST_NOT_TRUSTED"):
        extract_rbi_schedule(
            _rbi_html(2027),"https://fake-rbi.example.com/news",
            now=datetime(2027,4,1,tzinfo=IST))


def test_future_rbi_schedule_refresh_enables_only_non_policy_day_paper_research(
        tmp_path):
    now=datetime(2027,5,10,10,0,tzinfo=IST)
    published=extract_rbi_schedule(
        _rbi_html(2027),
        "https://www.rbi.org.in/Scripts/BS_PressReleaseDisplay.aspx?prid=70000",
        now=now)
    refresh(tmp_path,now=now,fetcher=lambda clock:published)
    with patch("india_trader.orb_macro_blackout.trading_day",
               return_value=(True,"")):
        result=entry_clear(now.date(),root=tmp_path,now=now)
        assert result["rbi_published_through"]=="2028-02-05"
        rbi_day=datetime(2027,6,4,11,0,tzinfo=IST)
        with pytest.raises(MacroBlackoutError,match="RBI_MPC_POLICY_DAY"):
            entry_clear(rbi_day.date(),root=tmp_path,now=rbi_day)


def test_macro_missing_future_fiscal_coverage_fails_closed(tmp_path):
    future=datetime(2028,5,10,10,0,tzinfo=IST)
    with pytest.raises(MacroBlackoutError,
                       match="NEXT_FISCAL_YEAR_MPC_SOURCE_UNVERIFIED"):
        entry_clear(future.date(),root=tmp_path,now=future)


def test_official_budget_announcement_has_unique_explicit_published_date():
    stamp=datetime(2028,1,27,10,0,tzinfo=IST)
    html=b"<h1>Union Budget 2028-29 will be presented on February 1, 2028.</h1>"
    output=extract_budget(
        html,"https://pib.gov.in/PressReleasePage.aspx?PRID=9999999",
        now=stamp)
    assert output["published_budget_date"]=="2028-02-01"
    assert output["reviewed_by_operator"] is False


def test_budget_date_is_not_assumed_when_unannounced():
    stamp=datetime(2028,1,27,10,0,tzinfo=IST)
    with pytest.raises(OfficialMacroError,
                       match="OFFICIAL_PRESENTATION_ANNOUNCEMENT_NOT_FOUND"):
        extract_budget(b"<p>budget estimates announced in March</p>",
                       "https://pib.gov.in/PressReleasePage.aspx?PRID=9999999",
                       now=stamp)


AT="2026-11-18T09:41:28+05:30"
SIGNAL="2026-11-18T09:40:00+05:30"
BAR="2026-11-18T09:40:00+05:30"
QUOTE="2026-11-18T09:41:27+05:30"
ORIGINAL_HASH="b"*64


def _packet(doc):
    return {"original_packet":doc,"original_packet_sha256":digest(doc)}


def _entry_fixture(profile):
    candidate={
        "ticker":"ABC.NS","profile":profile,
        "horizon":"intraday","signal_session":"2026-11-18",
        "signal_at":SIGNAL,"or_high":105,
        "strategy_version":(
            "intra-orb-legacy-v1" if profile=="baseline" else
            "intra-orb-gemini-v1"),
        "previous_close":110,"session_open_price":110,
    }
    row={
        "fill_id":"MOCK-FILL-001","order_id":"MOCK-ORDER-001",
        "ticker":"ABC.NS","quantity":10,
        "price_inr":"111.2","timestamp":AT,
        "quote_source_sha256":"a"*64,"decision_at":AT,
        "signal_session":"2026-11-18",
    }
    quote={"provider":"UPSTOX","entry_ready":True,
           "time":QUOTE,"bid":"111.1","ask":"111.2"}
    one=_packet({
        "timestamp":BAR,"open":110,"high":111.2,
        "low":109.5,"close":111,"volume":5000,
        "provider":"UPSTOX","ticker":"ABC.NS",
    })
    risk=_packet({
        "mode":"PAPER_ONLY","orders_possible":False,"at":AT,
        "ticker":"ABC.NS","side":"BUY","quantity":10,
        "cash_before_inr":100000,"pending_buys_before_inr":0,
        "other_sleeves_reserved_inr":0,"fees_expected_inr":10,
        "order_notional_inr":1112,"equity_inr":100000,
        "sector_exposure_before_inr":0,"sector_limit_pct":40,
        "position_exposure_before_inr":0,"stock_limit_pct":25,
        "open_position_count":0,"max_positions":2,
        "risk_per_share_inr":1,"available_risk_inr":500,
        "daily_remaining_risk_inr":1000,"entry_allowed":True,
    })
    trace={
        "fill_id":row["fill_id"],"order_id":row["order_id"],
        "ticker":"ABC.NS","profile":profile,
        "horizon":"intraday","strategy_version":candidate["strategy_version"],
        "candidate_sha256":digest(candidate),
        "quote_source_sha256":row["quote_source_sha256"],
        "original_source_packet_sha256":ORIGINAL_HASH,
        "signal_at":SIGNAL,"decision_at":AT,"fill_at":AT,
        "one_minute":one,"risk":risk,
    }
    if profile=="baseline":
        trace["signal_id"]="MOCK-SIGNAL-123"
        trace["ai4"]=_packet({
            "outcome":"SELECT","final_judge":"AI4",
            "signal_id":"MOCK-SIGNAL-123",
            "decided_at":AT,
            "valid_until":"2026-11-18T09:44:00+05:30",
            "evidence_at":SIGNAL,"rank":1,
            "time_machine_status":"PASS",
            "ticker":"ABC.NS","profile":"baseline",
        })
    else:
        trace["macro"]=_packet({
            "rbi_schedule_source":{
                "url":"https://www.rbi.org.in/Scripts/BS_PressReleaseDisplay.aspx?prid=62422",
                "sha256":"d"*64,
            },
            "rbi_meeting_dates":sorted(
                d.isoformat() for d in (
                    date(y,m,day)
                    for y,m,lo,hi in (
                        (2026,4,6,8),(2026,6,3,5),(2026,8,3,5),
                        (2026,10,5,7),(2026,12,2,4),(2027,2,3,5))
                    for day in range(lo,hi+1))),
            "budget_source":None,"budget_day":None,
            "nse_holiday_neighbors":[
                {"date":"2026-11-17","source":"SIGNED_NSE_CASH_SESSION_CALENDAR",
                 "verified":True,"open_on_exchange":True},
                {"date":"2026-11-19","source":"SIGNED_NSE_CASH_SESSION_CALENDAR",
                 "verified":True,"open_on_exchange":True},
            ],
            "nifty500_index_now":"20000",
            "nifty500_previous_close":"20000",
            "nifty500_quote_at":QUOTE,"source_checked_at":AT,
        })
    archive=SimpleNamespace(
        documents={"ENTRY_DECISION_TRACE":[{"issuer_raw_sha256":ORIGINAL_HASH}]},
        content=lambda kind:{
            "schema":1,"kind":kind,
            "sessions":{"2026-11-18":{"ABC.NS":[trace]}}},
    )
    data=SimpleNamespace(
        archive=archive,
        intraday_history=lambda ticker,session,decision:[{
            "timestamp":"2026-11-18T09:35:00+05:30",
            "close":"111","high":"111.5","low":"110",
        }],
    )
    return data,row,candidate,quote,trace


@pytest.mark.parametrize("profile",["baseline","gemini"])
def test_f03_signed_baseline_ai4_and_gemini_macro_one_minute_entry_recheck(profile):
    data,row,candidate,quote,_=_entry_fixture(profile)
    result=check_entry_trace(data,row,candidate,quote,label=profile)
    assert result["status"]=="SIGNED_ORIGINAL_DECISION_CHAIN_NUMERICALLY_RECHECKED"
    assert result["full_order_execution_independently_verified"] is False


def test_gemini_preserves_one_minute_freshness_without_legacy_price_breakout_filter():
    data,row,candidate,quote,trace=_entry_fixture("gemini")
    one=trace["one_minute"]
    one["original_packet"]["open"]=101
    one["original_packet"]["high"]=102
    one["original_packet"]["low"]=100
    one["original_packet"]["close"]=101
    one["original_packet_sha256"]=digest(one["original_packet"])
    result=check_entry_trace(data,row,candidate,quote,label="gemini")
    assert result["status"]=="SIGNED_ORIGINAL_DECISION_CHAIN_NUMERICALLY_RECHECKED"


def test_baseline_still_requires_next_one_minute_bar_breakout_confirmation():
    data,row,candidate,quote,trace=_entry_fixture("baseline")
    one=trace["one_minute"]
    one["original_packet"]["open"]=101
    one["original_packet"]["high"]=102
    one["original_packet"]["low"]=100
    one["original_packet"]["close"]=101
    one["original_packet_sha256"]=digest(one["original_packet"])
    with pytest.raises(BuyGateAuditError,
                       match="ONE_MINUTE_BREAKOUT_NOT_INDEPENDENTLY"):
        check_entry_trace(data,row,candidate,quote,label="baseline")


def test_f03_original_buy_trace_missing_is_not_signed_proof():
    data,row,candidate,quote,_=_entry_fixture("baseline")
    data.archive.documents={}
    result=check_entry_trace(data,row,candidate,quote,label="baseline")
    assert result["status"].startswith("MISSING_INDEPENDENTLY_SIGNED")


def test_f03_forged_ai4_decision_source_hash_rejected():
    data,row,candidate,quote,trace=_entry_fixture("baseline")
    trace["ai4"]["original_packet"]["rank"]=0
    with pytest.raises(BuyGateAuditError,match="PACKET_HASH_MISMATCH"):
        check_entry_trace(data,row,candidate,quote,label="baseline")


def test_f03_macro_rbi_policy_day_blocks_new_buy_despite_signed_trace():
    data,row,candidate,quote,trace=_entry_fixture("gemini")
    trace["macro"]["original_packet"]["rbi_meeting_dates"].append(
        "2026-11-18")
    trace["macro"]["original_packet_sha256"]=digest(
        trace["macro"]["original_packet"])
    with pytest.raises(BuyGateAuditError,match="RBI_POLICY_DAY_BLACKOUT"):
        check_entry_trace(data,row,candidate,quote,label="gemini")


def test_f03_forged_source_issuer_raw_hash_not_trusted():
    data,row,candidate,quote,trace=_entry_fixture("baseline")
    trace["original_source_packet_sha256"]="e"*64
    with pytest.raises(BuyGateAuditError,match="SOURCE_OR_CHRONOLOGY_MISMATCH"):
        check_entry_trace(data,row,candidate,quote,label="baseline")


def test_f03_pre_fill_cash_reservation_recomputed_no_overspend():
    data,row,candidate,quote,trace=_entry_fixture("baseline")
    risk=trace["risk"]
    risk["original_packet"]["cash_before_inr"]=100
    risk["original_packet_sha256"]=digest(risk["original_packet"])
    with pytest.raises(BuyGateAuditError,match="FINANCIALLY_POSSIBLE"):
        check_entry_trace(data,row,candidate,quote,label="baseline")


def test_official_rbi_index_inline_table_is_discovered_without_release_anchor(monkeypatch):
    from india_trader import orb_macro_official_sync as module
    from hashlib import sha256
    html=_rbi_html(2026).decode() if isinstance(_rbi_html(2026),bytes) else _rbi_html(2026)
    # Match the genuine publisher structure: title row then its own table.
    body=html.split('</h1>',1)[1].replace('</html>','')
    raw=("<html><p>Unrelated resolution: March 1, 2 and 3, 2026</p>"
         "<tr><td><b>Meeting Schedule of the Monetary Policy Committee for 2026-2027</b></td></tr>"
         "<tr><td><table>"+body+"</table></td></tr>"
         "<p>Unrelated resolution: July 1, 2 and 3, 2026</p></html>").encode()
    monkeypatch.setattr(module,'fetch',lambda *a,**k:(raw,module.RBI_INDEX))
    result=module.discover_rbi(now=datetime(2026,11,18,11,0,tzinfo=IST))
    assert result['fiscal_year']==2026
    assert len(result['meeting_dates'])==18
    assert result['source_url']==module.RBI_INDEX
    assert result['source_sha256']==sha256(raw).hexdigest()
    assert '2026-07-01' not in result['meeting_dates']
