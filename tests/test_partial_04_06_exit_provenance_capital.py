"""P04-P06 source-level proof fixtures. No broker calls; Codex runs tests.

Fixtures are deliberately synthetic and never qualify as real archival
publisher authenticity or an observed trading performance sample.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest

from india_trader.gemini_point3_provenance import clock, digest
from india_trader.gemini_point3_signal_research import Point3Dataset
from india_trader.gemini_stage5_replay import Evidence, _digest
from india_trader.gemini_historical_sell_gate_audit import (
    SellGateAuditError, check_exit_trace)
from india_trader.gemini_historical_archive_coverage import coverage_report
from india_trader.gemini_historical_shared_capital_audit import (
    CapitalTraceError, audit_shared_capital)


class ArchiveStub:
    identity = "f"*64

    def __init__(self, kind, payload):
        self.documents = {kind: [{"issuer_raw_sha256": "a"*64}]}
        self.kind = kind
        self.payload = payload

    def content(self, kind):
        assert kind == self.kind
        return deepcopy(self.payload)


class TapeStub(Evidence):
    def __init__(self, buys, sells):
        self.capture = clock("2026-11-13T18:00:00+05:30")
        self.sleeves = {
            "intraday": Decimal("30000"),
            "swing": Decimal("35000"),
            "positional": Decimal("35000"),
        }
        self.fills = {"baseline": buys+sells, "gemini": []}

    def validated_fills(self, label):
        return self.fills[label]


def fill(ticker, *, side, timestamp, fill_id, order_id, quantity=2):
    return {
        "fill_id": fill_id, "order_id": order_id,
        "ticker": ticker, "horizon": "swing", "sector": "AUTOMOTIVE",
        "timestamp": timestamp, "side": side, "product": "D",
        "quantity": quantity, "price_inr": "100",
    }


def source_event(seq, prev, kind, time, order_id, **fields):
    record = {
        "seq": seq, "event_id": "evt-"+str(seq),
        "kind": kind, "at": time, "profile": "baseline",
        "horizon": "swing", "ticker": "MOCK.NS",
        "order_id": order_id, "original_packet_sha256": "a"*64,
        "previous_event_sha256": prev,
        **fields,
    }
    return record


def capital_fixture():
    at = "2026-11-12T09:20:00+05:30"
    sold = "2026-11-13T10:20:00+05:30"
    order = "baseline|swing|B1"
    buy = fill("MOCK.NS", side="BUY", timestamp=at,
               fill_id="fb", order_id=order)
    snap = {
        "as_of": at, "order_id": order,
        "source": "PAPER_LEDGER_ATOMIC_PRE_FILL",
        "cash_before_inr": "35000",
        "own_reserved_before_fill_inr": "250",
        "own_remaining_after_fill_inr": "0",
        "other_orders_reserved_inr": "0",
        "other_pending_buys": [],
    }
    buy["reservation_at_fill"] = snap
    buy["reservation_original_order_id"] = order
    buy["reservation_source_sha256"] = _digest(snap)
    sell = fill("MOCK.NS", side="SELL", timestamp=sold,
                fill_id="fs", order_id="baseline|swing|S1")
    entries = []
    prev = "0"*64
    for seq, kind, at_time, order_id, fields in (
        (1, "PLACE", at, order,
         {"quantity": 2, "limit_price_inr": "100", "reserve_inr": "250",
          "sector": "AUTOMOTIVE"}),
        (2, "BUY_FILL", at, order,
         {"fill_id": "fb", "quantity": 2, "remaining_reserved_inr": "0"}),
        (3, "SELL_FILL", sold, sell["order_id"],
         {"fill_id": "fs", "quantity": 2}),
    ):
        record = source_event(seq, prev, kind, at_time, order_id, **fields)
        entries.append(record)
        prev = digest(record)
    doc = {"schema":1,"kind":"CAPITAL_EVENT_TRACE","sessions":{
        "2026-11-12":{"baseline":entries[:2]},
        "2026-11-13":{"baseline":entries[2:]},
    }}
    data = SimpleNamespace(archive=ArchiveStub("CAPITAL_EVENT_TRACE",doc))
    return data, TapeStub([buy],[sell]), entries


def test_signed_capital_journal_reconstructs_place_fill_and_closed_sell():
    data, tape, _ = capital_fixture()
    report = audit_shared_capital(data, tape)
    assert report["arithmetic_reconstructed"] is True
    # A fixture with no original raw issuer journal can NEVER certify the
    # complete event history merely by presenting matching signed rows.
    assert report["fully_reconstructed"] is False
    assert report["profiles"]["baseline"]["matched_fills"] == 2
    assert report["profiles"]["baseline"]["open_pending_buy_orders_at_capture"] == 0
    assert report["broker_order_delivery_verified"] is False


def test_capital_event_forged_order_chain_rejected():
    data, tape, _ = capital_fixture()
    data.archive.payload["sessions"]["2026-11-13"]["baseline"][0][
        "previous_event_sha256"] = "b"*64
    with pytest.raises(CapitalTraceError, match="SEQUENCE_HASH"):
        audit_shared_capital(data, tape)


def test_missing_capital_archive_never_becomes_a_validated_replay():
    _, tape, _ = capital_fixture()
    data = SimpleNamespace(archive=SimpleNamespace(documents={}))
    assert audit_shared_capital(data, tape)["fully_reconstructed"] is False


def exit_fixture():
    at = "2026-11-12T15:10:00+05:30"
    packet = {"time": at, "provider": "UPSTOX",
              "bid_inr": "110", "ask_inr": "111"}
    quote = {
        "time":at, "provider":"UPSTOX", "bid":"110", "ask":"111",
        "source_packet": packet,
    }
    row = {
        "side":"SELL", "fill_id":"exit-1", "order_id":"S-1",
        "profile":"gemini", "horizon":"intraday", "ticker":"MOCK.NS",
        "strategy_version":"gemini-intraday-version-for-test",
        "timestamp":at, "decision_at":"2026-11-12T15:05:00+05:30",
        "quote_at":at, "bid_inr":"110", "ask_inr":"111",
        "quote_provider":"UPSTOX","quote_source_sha256":digest(packet),
        "quantity":2,
    }
    position = {
        "opened_at":"2026-11-12T09:45:00+05:30",
        "source_buy_signal_session":"2026-11-12", "quantity":2,
    }
    policy={"mode":"REGULAR_TIME_FLAT", "reason":"SCHEDULED_FLAT"}
    trace = {
        "fill_id":row["fill_id"], "order_id":row["order_id"],
        "profile":"gemini", "horizon":"intraday","ticker":"MOCK.NS",
        "strategy_version":row["strategy_version"],
        "source":"ORIGINAL_PAPER_EXIT_DECISION",
        "original_packet_sha256":"a"*64,
        "trigger_at":"2026-11-12T15:05:00+05:30",
        "decision_at":"2026-11-12T15:05:00+05:30",
        "position":{
            "opened_at":position["opened_at"],
            "quantity_before":2,
            "source_buy_signal_session":"2026-11-12"},
        "policy":policy, "observation":{},
    }
    for field in ("position", "policy", "observation"):
        trace[field+"_sha256"] = digest(trace[field])
    doc={"schema":1,"kind":"EXIT_DECISION_TRACE","sessions":{
        "2026-11-12":{"MOCK.NS":[trace]},
    }}
    data=SimpleNamespace(
        archive=ArchiveStub("EXIT_DECISION_TRACE",doc),
        kind={date(2026,11,12):"NORMAL"},
        archived_quotes=lambda ticker, session:[quote],
    )
    return data,row,position


def test_exact_original_time_exit_is_reconstructed_but_not_broker_issued():
    data,row,position=exit_fixture()
    proof=check_exit_trace(data,row,"gemini",position,[])
    assert proof["status"]=="SIGNED_ORIGINAL_EXIT_CHAIN_RECONSTRUCTED"
    assert proof["full_broker_order_execution_independently_verified"] is False


def test_signed_exit_for_different_position_quantity_hard_fails():
    data,row,position=exit_fixture()
    position["quantity"]=3
    with pytest.raises(SellGateAuditError,match="POSITION_SOLD"):
        check_exit_trace(data,row,"gemini",position,[])


def test_missing_original_exit_trace_is_incomplete_not_positive():
    data,row,position=exit_fixture()
    data.archive.documents.clear()
    assert check_exit_trace(data,row,"gemini",position,[])["status"] == (
        "MISSING_SIGNED_ORIGINAL_EXIT_DECISION_TRACE")


def test_signed_but_sparse_daily_archives_cannot_claim_full_coverage():
    data=object.__new__(Point3Dataset)
    data.archive=SimpleNamespace(identity="f"*64)
    data.sessions=[date(2026,11,12),date(2026,11,13)]
    data.membership=[(
        clock("2026-11-11T18:00:00+05:30"),date(2026,11,11),
        tuple("MOCK%03d.NS"%i for i in range(500)))]
    data.source={"NSE_CALENDAR":{"sessions":[]}}
    data.daily={"^NIFTY500":[], "^NSEI":[], "^INDIAVIX":[]}
    data.eligibility={}
    data.adjustments={}
    data.five_min={}
    data.level1={}
    report=coverage_report(data)
    assert report["status"]=="INCOMPLETE_SIGNED_HISTORICAL_COVERAGE"
    assert report["missing_counts"]["NIFTY500_CONSTITUENT_DAILY_OHLCV"]==1000
    assert report["historical_publisher_authenticity_certified"] is False

def test_complete_original_paper_journal_event_rows_are_crosschecked(tmp_path):
    from india_trader.gemini_historical_original_journal_crosscheck import (
        verify_original_journal_events)
    import json
    from hashlib import sha256

    data, tape, entries = capital_fixture()
    def original(kind, order_id, at, qty):
        return {
            "at":at, "kind":kind,"order_id":order_id,
            "ticker":"MOCK.NS","quantity":qty,
        }
    buy_at="2026-11-12T09:20:00+05:30"
    sell_at="2026-11-13T10:20:00+05:30"
    snapshot={
        "at":buy_at,"order_id":"B1","ticker":"MOCK.NS",
        "side":"BUY","horizon":"swing","sector":"AUTOMOTIVE",
        "quantity_remaining":2,"reserved_inr":"250",
        "reserve_per_share_inr":"125","max_fill_price_inr":"100",
        "strategy_version":"baseline-test",
    }
    submitted=original("SUBMITTED","B1",buy_at,2)
    submitted["stage5_original_order_reservation"]=snapshot
    submitted["stage5_original_order_reservation_sha256"]=digest(snapshot)
    reservation={
        "as_of":buy_at,"order_id":"B1","source":"PAPER_LEDGER_ATOMIC_PRE_FILL",
        "cash_before_inr":"35000","own_reserved_before_fill_inr":"250",
        "own_remaining_after_fill_inr":"0","other_orders_reserved_inr":"0",
        "other_pending_buys":[],
    }
    original_buy=original("SIMULATED_FILL","B1",buy_at,2)
    original_buy["stage5_reservation_snapshot"]=reservation
    original_buy["stage5_reservation_snapshot_sha256"]=digest(reservation)
    policy={"at":sell_at,"order_id":"S1","position_quantity_before":2}
    original_sell=original("SIMULATED_FILL","S1",sell_at,2)
    original_sell["stage5_original_pre_sell_policy"]=policy
    original_sell["stage5_original_pre_sell_policy_sha256"]=digest(policy)
    from india_trader.gemini_stage5_replay import VERSIONS
    source={
        "mode":"PAPER_ONLY","orders_possible":False,
        "active_strategy_version":VERSIONS["baseline"]["swing"],
        "orders":[{"id":"B1","side":"BUY"},{"id":"S1","side":"SELL"}],
        "events":[submitted,original_buy,original_sell],
    }
    path=tmp_path/"paper-ledger.json"
    path.write_text(json.dumps(source),encoding="utf8")
    raw_sha=sha256(path.read_bytes()).hexdigest()
    previous="0"*64
    normalized=[]
    for seq,(entry,raw_row) in enumerate(zip(entries,source["events"]),1):
        entry={**entry,
               "original_packet_sha256":raw_sha,
               "previous_event_sha256":previous,
               "source_event_index":seq-1,
               "source_event_sha256":digest(raw_row)}
        normalized.append(entry)
        previous=digest(entry)
    data.archive.root=tmp_path
    data.archive.documents["CAPITAL_EVENT_TRACE"]=[{
        "issuer_raw_sha256":raw_sha,
        "receipt":{"original_raw_path":"paper-ledger.json"},
    }]
    # The strict profile audit additionally requires BOTH otherwise-idle
    # original sleeve journals, even when they have zero placed orders.
    for horizon in ("intraday","positional"):
        empty={
            "mode":"PAPER_ONLY","orders_possible":False,
            "active_strategy_version":VERSIONS["baseline"][horizon],
            "orders":[],"events":[],
        }
        name="original-"+horizon+".json"
        candidate=tmp_path/name
        candidate.write_text(json.dumps(empty),encoding="utf8")
        data.archive.documents["CAPITAL_EVENT_TRACE"].append({
            "issuer_raw_sha256":sha256(candidate.read_bytes()).hexdigest(),
            "receipt":{"original_raw_path":name},
        })
    data.archive.payload["sessions"]={
        "2026-11-12":{"baseline":normalized[:2]},
        "2026-11-13":{"baseline":normalized[2:]},
    }
    report=verify_original_journal_events(data,normalized)
    assert report["original_paper_event_completeness_verified"] is True
    reconstructed=audit_shared_capital(data,tape)
    assert reconstructed["profiles"]["baseline"][
        "independent_original_event_crosscheck"][
            "original_paper_event_completeness_verified"] is True


def test_original_source_omitted_cancellation_is_rejected(tmp_path):
    from india_trader.gemini_historical_original_journal_crosscheck import (
        verify_original_journal_events)
    import json
    from hashlib import sha256
    # A normalized trace may match every executed fill but omit an
    # independent cancelled BUY. The original issuer journal must win.
    original={"mode":"PAPER_ONLY","orders_possible":False,
              "orders":[{"id":"B1","side":"BUY"}],
              "events":[{
                  "at":"2026-11-12T09:20:00+05:30",
                  "kind":"SUBMITTED","order_id":"B1","ticker":"MOCK.NS",
                  "quantity":1
              },{
                  "at":"2026-11-12T09:21:00+05:30",
                  "kind":"CANCELLED","order_id":"B1","ticker":"MOCK.NS",
                  "remaining":1
              }] }
    frozen={"at":"2026-11-12T09:20:00+05:30",
            "order_id":"B1", "quantity_remaining":1,
            "reserved_inr":"100","max_fill_price_inr":"100"}
    original["events"][0]["stage5_original_order_reservation"]=frozen
    original["events"][0]["stage5_original_order_reservation_sha256"]=digest(frozen)
    path=tmp_path/"ledger.json"
    path.write_text(json.dumps(original),encoding="utf8")
    sha=sha256(path.read_bytes()).hexdigest()
    doc={"schema":1,"kind":"CAPITAL_EVENT_TRACE","sessions":{}}
    stub=ArchiveStub("CAPITAL_EVENT_TRACE",doc)
    stub.root=tmp_path
    stub.documents["CAPITAL_EVENT_TRACE"]=[{
        "issuer_raw_sha256":sha,
        "receipt":{"original_raw_path":"ledger.json"},
    }]
    event={
        "order_id":"baseline|swing|B1",
        "original_packet_sha256":sha,
        "source_event_index":0,
        "source_event_sha256":digest(original["events"][0]),
        "kind":"PLACE","ticker":"MOCK.NS",
        "at":"2026-11-12T09:20:00+05:30","quantity":1,
        "reserve_inr":"100", "limit_price_inr":"100",
    }
    with pytest.raises(CapitalTraceError,match="ORIGINAL_PAPER_ORDER_EVENT_OMITTED"):
        verify_original_journal_events(SimpleNamespace(archive=stub),[event])

def test_unsigned_capital_export_retains_six_distinct_original_raw_accounts(tmp_path):
    import json
    from india_trader.gemini_historical_capital_archive_export import (
        export_candidates)
    from india_trader.gemini_stage5_replay import VERSIONS
    spec={"schema":1,"mode":"PAPER_ONLY","accounts":{}}
    for label in VERSIONS:
        spec["accounts"][label]={}
        for horizon in ("intraday","swing","positional"):
            rel=label+"-"+horizon+".json"
            spec["accounts"][label][horizon]=rel
            ledger={
                "mode":"PAPER_ONLY","orders_possible":False,
                "active_strategy_version":VERSIONS[label][horizon],
                "orders":[],"events":[],
            }
            if label=="baseline" and horizon=="intraday":
                at="2026-11-12T09:30:00+05:30"
                order={"id":"B1","ticker":"MOCK.NS","side":"BUY"}
                admission={
                    "at":at,"order_id":"B1","ticker":"MOCK.NS",
                    "side":"BUY","horizon":"intraday","sector":"AUTOMOTIVE",
                    "quantity_remaining":2,"reserved_inr":250.0,
                    "reserve_per_share_inr":125.0,"max_fill_price_inr":100.0,
                    "strategy_version":VERSIONS[label][horizon],
                }
                source={
                    "kind":"SUBMITTED","order_id":"B1",
                    "ticker":"MOCK.NS","at":at,"quantity":2,
                    "stage5_original_order_reservation":admission,
                    "stage5_original_order_reservation_sha256":digest(admission),
                }
                ledger["orders"]=[order]
                ledger["events"]=[source]
            (tmp_path/rel).write_text(json.dumps(ledger),encoding="utf8")
    candidates=export_candidates(tmp_path,spec)
    assert len(candidates)==6
    entry=candidates[("baseline","intraday")]["normalized"]["sessions"][
        "2026-11-12"]["baseline|intraday"][0]
    assert entry["seq"]==1
    assert entry["kind"]=="PLACE"
    assert entry["source_event_index"]==0
    assert entry["source_event_sha256"]==digest(source)


def test_original_capital_export_rejects_same_ledger_reuse(tmp_path):
    from india_trader.gemini_historical_capital_archive_export import (
        export_candidates, CapitalExportError)
    spec={"schema":1,"mode":"PAPER_ONLY","accounts":{
        label:{h:"same-ledger.json" for h in
               ("intraday","swing","positional")}
        for label in ("baseline","gemini")}}
    with pytest.raises(CapitalExportError):
        export_candidates(tmp_path,spec)
