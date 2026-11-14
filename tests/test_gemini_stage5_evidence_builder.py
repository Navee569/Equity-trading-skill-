"""Stage 5 end-to-end source journal -> archived quote -> replay tape tests.

No production data or network: fixtures are synthetic and cannot certify edge.
Codex will execute these authored assertions.
"""
from copy import deepcopy
from datetime import datetime
from hashlib import sha256
import json
import pytest

from india_trader.gemini_stage5_evidence_builder import (
    assemble, EvidenceBuildError)
from india_trader.strategy_contracts import LEGACY, CANDIDATES
from india_trader.gemini_stage5_replay import Evidence, compare


def _sha(row):
    return sha256(json.dumps(row,sort_keys=True,separators=(",",":")).encode()).hexdigest()


def fixture():
    tickers=[f"MOCK{i:03d}.NS" for i in range(500)]
    row={"date":"2026-11-12","session_kind":"NORMAL",
         "nifty500_tri":"25000","pending_buy_reservations_inr":"0",
         "marks":{tickers[0]:{"close_inr":"100.6",
                             "as_of":"2026-11-12T16:30:00+05:30",
                             "adjustment_verified":True,"source_sha256":"f"*64}}}
    after=deepcopy(row)
    after["date"]="2026-11-13"
    after["nifty500_tri"]="25100"
    after["marks"][tickers[0]]["close_inr"]="105.1"
    after["marks"][tickers[0]]["as_of"]="2026-11-13T16:30:00+05:30"
    manifest={
        "schema":1,"mode":"PAPER_ONLY",
        "capital_inr":100000,
        "sleeves":{"intraday":30000,"swing":35000,"positional":35000},
        "captured_at":"2026-11-14T16:00:00+05:30",
        "sessions":[row,after],
        "membership_snapshots":[{
            "observed_at":"2026-11-11T16:00:00+05:30",
            "effective_date":"2026-11-11","source_sha256":"b"*64,
            "members":tickers,
        }],
        "accounts":{},"order_evidence":{},
    }
    for label,versions in (("baseline",LEGACY),("gemini",CANDIDATES)):
        manifest["accounts"][label]={}
        manifest["order_evidence"][label]={}
        for horizon,version in versions.items():
            manifest["accounts"][label][horizon]={
                "mode":"PAPER_ONLY", "orders_possible":False,
                "initial_capital_inr":manifest["sleeves"][horizon],
                "active_strategy_version":version,"orders":[],"events":[]}
            manifest["order_evidence"][label][horizon]={}
    return manifest,tickers[0]


def test_empty_exact_six_ledger_evidence_works_without_fake_fills():
    manifest,_=fixture()
    tape=assemble(manifest)
    assert Evidence(tape).validated_fills("baseline")==[]
    assert Evidence(tape).validated_fills("gemini")==[]
    result=compare(tape)
    assert result["status"]=="REPLAYED_PAPER_ACTIONS_NOT_STRATEGY_EDGE_VALIDATED"
    assert result["scenario_results"]["0"]["gemini"]["source_fill_count"]==0


def test_one_archived_level1_fill_preserves_original_order_price():
    manifest,ticker=fixture()
    timestamp="2026-11-12T09:21:10+05:30"
    quote_at="2026-11-12T09:21:09+05:30"
    packet={"time":quote_at,"provider":"UPSTOX",
            "bid_inr":100.0,"ask_inr":100.2}
    label,horizon="gemini","swing"
    version=CANDIDATES[horizon]
    journal=manifest["accounts"][label][horizon]
    journal["orders"]=[{"id":"BUY1","ticker":ticker,
                        "side":"BUY","strategy_version":version}]
    reservation={
        "as_of":timestamp,"order_id":"BUY1",
        "source":"PAPER_LEDGER_ATOMIC_PRE_FILL",
        "cash_before_inr":35000,
        "own_reserved_before_fill_inr":1200,
        "own_remaining_after_fill_inr":0,
        "other_orders_reserved_inr":0,
        "other_pending_buys":[],
    }
    journal["events"]=[{"kind":"SIMULATED_FILL",
                        "order_id":"BUY1","ticker":ticker,
                        "quantity":10,"fill_price_inr":100.2,
                        "at":timestamp,"quote_provider":"UPSTOX",
                        "quote_at":quote_at,
                        "stage5_reservation_snapshot":reservation,
                        "stage5_reservation_snapshot_sha256":_sha(reservation)}]
    manifest["order_evidence"][label][horizon]={
        "BUY1":{
            "order_id":"BUY1","strategy_version":version,
            "signal_at":"2026-11-11T17:00:00+05:30",
            "decision_at":"2026-11-11T17:30:00+05:30",
            "signal_session":"2026-11-11","sector":"MOCK_SECTOR",
            "fills":[{
                "event_index":0,"fill_at":timestamp,
                "quote_at":quote_at,"bid_inr":100.0,"ask_inr":100.2,
                "quote_provider":"UPSTOX",
                "archive_locator":"immutable-archive-1",
                "archive_source_sha256":_sha(packet),"archive_packet":packet,
            }],
        },
    }
    tape=assemble(manifest)
    fills=Evidence(tape).validated_fills("gemini")
    assert len(fills)==1
    assert fills[0]["price_inr"]==100.2
    assert fills[0]["strategy_version"]==version
    outcome=compare(tape)
    assert outcome["scenario_results"]["0"]["gemini"]["source_fill_count"]==1


def test_fabricated_archive_hash_is_not_executable_proof():
    data,ticker=fixture()
    label,horizon="gemini","swing"
    version=CANDIDATES[horizon]
    timestamp="2026-11-12T09:21:10+05:30"
    quote_at="2026-11-12T09:21:09+05:30"
    ledger=data["accounts"][label][horizon]
    ledger["orders"]=[{"id":"BUY1","ticker":ticker,
                       "side":"BUY","strategy_version":version}]
    ledger["events"]=[{"kind":"SIMULATED_FILL","order_id":"BUY1",
                       "ticker":ticker,"quantity":1,"fill_price_inr":100.2,
                       "at":timestamp,"quote_provider":"UPSTOX",
                       "quote_at":quote_at}]
    data["order_evidence"][label][horizon]={
        "BUY1":{"order_id":"BUY1","strategy_version":version,
                "signal_at":"2026-11-11T17:00:00+05:30",
                "decision_at":"2026-11-11T17:30:00+05:30",
                "signal_session":"2026-11-11","sector":"MOCK_SECTOR",
                "fills":[{
                    "event_index":0,"fill_at":timestamp,"quote_at":quote_at,
                    "bid_inr":100.0,"ask_inr":100.2,
                    "quote_provider":"UPSTOX",
                    "archive_locator":"immutable-archive-1",
                    "archive_source_sha256":"a"*64,
                    "archive_packet":{"time":quote_at,
                                      "provider":"UPSTOX",
                                      "bid_inr":100.0,"ask_inr":100.2},
                }]}}
    with pytest.raises(EvidenceBuildError,match="UNMATCHED_QUOTE_ARCHIVE"):
        assemble(data)
