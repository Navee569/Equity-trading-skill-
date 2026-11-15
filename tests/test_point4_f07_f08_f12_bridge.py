"""Point4 F12 source-journal to archived-quote bridge regression tests.

Synthetic dates and quotes in these fixtures are only interface tests; they
are not evidence of real past NSE orders, fills or profitability.
"""
from copy import deepcopy
from datetime import datetime
import json
from hashlib import sha256

import pytest

from india_trader.core import IST
from india_trader.strategy_contracts import CANDIDATES, LEGACY
from india_trader.gemini_stage5_capture import capture
from india_trader.gemini_stage5_snapshot_bridge import (
    prepare, build, CaptureBridgeError)
from india_trader.gemini_stage5_replay import Evidence, _digest

D1="2026-11-12"
D2="2026-11-13"
AT=datetime(2026,11,14,18,0,tzinfo=IST)
ALLOC={"intraday":30000,"swing":35000,"positional":35000}
HORIZONS=("intraday","swing","positional")
NAMES=[f"MOCK{i:03d}.NS" for i in range(500)]


def original_six_ledgers(tmp_path):
    accounts={}
    for label, versions in (("baseline",LEGACY),("gemini",CANDIDATES)):
        accounts[label]={}
        for h in HORIZONS:
            path=tmp_path/(label+"-"+h+".json")
            path.write_text(json.dumps({
                "mode":"PAPER_ONLY","orders_possible":False,
                "active_strategy_version":versions[h],
                "account_kind":"INTRADAY_PAPER" if h=="intraday"
                               else "OVERNIGHT_PAPER",
                "overnight_strategy":h if h!="intraday" else None,
                "initial_capital_inr":ALLOC[h],"cash_inr":ALLOC[h],
                "positions":[],"trades":[],"last_marks":{},
                "orders":[],"events":[],"overnight_batches":[],
            }),encoding="utf8")
            accounts[label][h]=str(path)
    return {
        "mode":"PAPER_ONLY","capital_inr":100000,
        "sleeves_inr":dict(ALLOC),"accounts":accounts,
    }


def market_evidence(captured):
    sidecar={
        "schema":1,"mode":"PAPER_ONLY",
        "captured_at":captured["captured_at"],
        "capture_sha256":_digest(captured),
        "source_ledger_sha256":captured["source_ledger_sha256"],
        "sessions":[{
            "date":d,"session_kind":"NORMAL",
            "nifty500_tri":"25000" if d==D1 else "25100",
            "marks":{},
        } for d in (D1,D2)],
        "membership_snapshots":[{
            "observed_at":"2026-11-11T17:00:00+05:30",
            "effective_date":"2026-11-11",
            "source_sha256":"b"*64,"members":NAMES,
        }],
        "order_evidence":{
            label:{h:{} for h in HORIZONS}
            for label in ("baseline","gemini")},
    }
    return sidecar


def test_f12_zero_fill_source_capture_connects_to_strict_builder(tmp_path):
    manifest=original_six_ledgers(tmp_path)
    raw,hashes=capture(
        manifest,now=AT,include_replay_journals=True)
    sidecar=market_evidence(raw)
    tape,summary=build(raw,sidecar)
    assert summary["status"]=="SOURCE_JOURNALS_TO_REPLAY_TAPE_ASSEMBLED"
    assert summary["archived_fill_counts"]=={
        "baseline":0,"gemini":0}
    assert summary["external_source_audit_required"] is True
    assert Evidence(tape).validated_fills("baseline")==[]
    assert Evidence(tape).validated_fills("gemini")==[]


def test_f12_read_only_normal_capture_cannot_fabricate_original_journal(tmp_path):
    ordinary,_=capture(original_six_ledgers(tmp_path),now=AT)
    with pytest.raises(CaptureBridgeError,match="EXPLICIT_REPLAY_JOURNAL"):
        build(ordinary,market_evidence(ordinary))


def test_f12_rejects_market_sidecar_for_different_paper_snapshot(tmp_path):
    captured,_=capture(
        original_six_ledgers(tmp_path),now=AT,
        include_replay_journals=True)
    sidecar=market_evidence(captured)
    sidecar["capture_sha256"]="a"*64
    with pytest.raises(CaptureBridgeError,match="DOES_NOT_BIND"):
        build(captured,sidecar)


def test_f12_rejects_mismatched_observation_and_original_journal(tmp_path):
    captured,_=capture(
        original_six_ledgers(tmp_path),now=AT,
        include_replay_journals=True)
    captured["replay_journals"]["gemini"]["positional"]["cash_inr"]=1
    sidecar=market_evidence(captured)
    with pytest.raises(CaptureBridgeError,match="SNAPSHOT_MISMATCH"):
        build(captured,sidecar)


def test_f12_original_buy_fill_without_archived_l1_proof_fails_closed(tmp_path):
    manifest=original_six_ledgers(tmp_path)
    path=manifest["accounts"]["gemini"]["swing"]
    doc=json.loads(open(path).read())
    doc["orders"]=[{
        "id":"original-buy","ticker":NAMES[0],
        "side":"BUY","strategy_version":CANDIDATES["swing"]}]
    at=D1+"T09:21:10+05:30"
    doc["events"]=[{
        "kind":"SIMULATED_FILL","order_id":"original-buy",
        "ticker":NAMES[0],"at":at,
        "quantity":1,"fill_price_inr":100.2,
        "quote_provider":"UPSTOX",
        "quote_at":D1+"T09:21:09+05:30"}]
    open(path,"w").write(json.dumps(doc))
    captured,_=capture(
        manifest,now=AT,include_replay_journals=True)
    sidecar=market_evidence(captured)
    with pytest.raises(CaptureBridgeError,
                       match="LEVEL1_EVIDENCE_INCOMPLETE"):
        build(captured,sidecar)


def test_f12_actual_fill_event_keeps_original_order_id_index_and_quote(tmp_path):
    manifest=original_six_ledgers(tmp_path)
    path=manifest["accounts"]["gemini"]["swing"]
    doc=json.loads(open(path).read())
    ticker=NAMES[0]
    ts=D1+"T09:21:10+05:30"
    quote_ts=D1+"T09:21:09+05:30"
    original_order_id="UNTOUCHED_OLD_BUY_EVENT"
    doc["orders"]=[{
        "id":original_order_id,"ticker":ticker,
        "side":"BUY","strategy_version":CANDIDATES["swing"]}]
    res={
        "as_of":ts,"order_id":original_order_id,
        "source":"PAPER_LEDGER_ATOMIC_PRE_FILL",
        "cash_before_inr":35000,
        "own_reserved_before_fill_inr":1100,
        "own_remaining_after_fill_inr":0,
        "other_orders_reserved_inr":0,
        "other_pending_buys":[],
    }
    doc["events"]=[{
        "kind":"SIMULATED_FILL","order_id":original_order_id,
        "ticker":ticker,"quantity":10,
        "fill_price_inr":100.2,"at":ts,
        "quote_provider":"UPSTOX","quote_at":quote_ts,
        "stage5_reservation_snapshot":res,
        "stage5_reservation_snapshot_sha256":_digest(res),
    }]
    original_disk=open(path,"rb").read()
    open(path,"w").write(json.dumps(doc))
    immutable=open(path,"rb").read()
    captured,_=capture(
        manifest,now=AT,include_replay_journals=True)
    archived=market_evidence(captured)
    packet={"time":quote_ts,"provider":"UPSTOX",
            "bid_inr":100.0,"ask_inr":100.2}
    archived["order_evidence"]["gemini"]["swing"]={
        original_order_id:{
            "order_id":original_order_id,
            "strategy_version":CANDIDATES["swing"],
            "signal_at":"2026-11-11T17:00:00+05:30",
            "decision_at":"2026-11-11T17:30:00+05:30",
            "signal_session":"2026-11-11",
            "sector":"SYNTHETIC_SECTOR",
            "fills":[{
                "event_index":0,"fill_at":ts,
                "quote_at":quote_ts,"bid_inr":100.0,
                "ask_inr":100.2,"quote_provider":"UPSTOX",
                "archive_locator":"immutable-original-synthetic-packet",
                "archive_source_sha256":_digest(packet),
                "archive_packet":packet,
            }],
        },
    }
    for session in archived["sessions"]:
        day=session["date"]
        session["marks"][ticker]={
            "close_inr":100.6 if day==D1 else 105.1,
            "as_of":day+"T16:00:00+05:30",
            "adjustment_verified":True,
            "source_sha256":"f"*64,
        }
    tape,summary=build(captured,archived)
    fills=Evidence(tape).validated_fills("gemini")
    assert summary["archived_fill_counts"]["gemini"]==1
    assert fills[0]["reservation_original_order_id"]==original_order_id
    assert fills[0]["order_id"]==(
        "gemini|swing|"+original_order_id)
    assert fills[0]["price_inr"]==100.2
    assert fills[0]["quote_source_sha256"]==_digest(packet)
    assert open(path,"rb").read()==immutable
