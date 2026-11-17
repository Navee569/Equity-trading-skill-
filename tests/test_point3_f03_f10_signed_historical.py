"""F03/F10: independently trust-anchored archival source regression fixtures.

No network, live trading, credentials or user portfolio access. Synthetic
archives cannot validate economic alpha. Codex must execute the suite.
"""
from copy import deepcopy
from datetime import date, datetime, timedelta
from hashlib import sha256
from pathlib import Path
import base64
import json

import pytest

from india_trader.core import IST
from india_trader.gemini_point3_provenance import (
    AuditedArchive, SourceAuditError, canonical, clock, digest)
from india_trader.gemini_point3_signal_research import (
    Point3Dataset, HistoricalSignalError, _release, _baseline_intraday,
    _stock_inventory, independently_generate,
    IncrementalPastFillState, _explicit_sleeves)

DAY1 = "2026-11-12"
DAY2 = "2026-11-13"
NAMES = [f"MOCK{i:03d}.NS" for i in range(500)]
SOURCES = (
    "MEMBERSHIP","NSE_CALENDAR","DAILY_OHLCV","NSE_ELIGIBILITY",
    "CORPORATE_ADJUSTMENTS","FIVE_MINUTE_OHLCV","EXECUTABLE_LEVEL1")
CLOCK = "2026-11-14T17:00:00+05:30"
SIGNED = "2026-11-14T18:00:00+05:30"


def synthetic_documents():
    return {
        "MEMBERSHIP":{"schema":1,"kind":"MEMBERSHIP","events":[{
            "observed_at":"2026-11-11T18:00:00+05:30",
            "effective_date":"2026-11-11",
            "original_source_sha256":"f"*64,
            "members":NAMES,
        }]},
        "NSE_CALENDAR":{"schema":1,"kind":"NSE_CALENDAR","sessions":[{
            "date":DAY1,"kind":"NORMAL",
            "published_at":"2026-01-01T18:00:00+05:30"},
            {"date":DAY2,"kind":"NORMAL",
             "published_at":"2026-01-01T18:00:00+05:30"},
        ]},
        "DAILY_OHLCV":{"schema":1,"kind":"DAILY_OHLCV","series":{
            "^NIFTY500":[],"^NSEI":[],"^INDIAVIX":[]}},
        "NSE_ELIGIBILITY":{"schema":1,"kind":"NSE_ELIGIBILITY","sessions":{}},
        "CORPORATE_ADJUSTMENTS":{
            "schema":1,"kind":"CORPORATE_ADJUSTMENTS","sessions":{}},
        "FIVE_MINUTE_OHLCV":{
            "schema":1,"kind":"FIVE_MINUTE_OHLCV","sessions":{}},
        "EXECUTABLE_LEVEL1":{
            "schema":1,"kind":"EXECUTABLE_LEVEL1","sessions":{}},
    }


def signed_fixture(tmp_path, docs=None):
    cryptography=pytest.importorskip("cryptography")
    from cryptography.hazmat.primitives.asymmetric.ed25519 import (
        Ed25519PrivateKey)
    from cryptography.hazmat.primitives.serialization import (
        Encoding,PublicFormat)
    private=Ed25519PrivateKey.generate()
    public=private.public_key().public_bytes(Encoding.Raw,PublicFormat.Raw)
    root=tmp_path/"archive"
    root.mkdir()
    files=root/"raw"
    files.mkdir()
    trust_dir=tmp_path/"independent-trust"
    trust_dir.mkdir()
    trust_path=trust_dir/"auditors.json"
    trust_path.write_text(json.dumps({
        "schema":1,"reviewers":{"independent-qa":public.hex()}}),
        encoding="utf8")
    documents=[]
    for kind,source in sorted((docs or synthetic_documents()).items()):
        file=files/(kind.lower()+".json")
        file.write_bytes(canonical(source))
        raw=file.read_bytes()
        issuer=files/(kind.lower()+".issuer-raw.json")
        issuer.write_bytes(raw)
        documents.append({
            "kind":kind,
            "path":"raw/"+file.name,
            "sha256":sha256(raw).hexdigest(),
            "original_raw_path":"raw/"+issuer.name,
            "original_raw_sha256":sha256(issuer.read_bytes()).hexdigest(),
            "publisher":"NSE historical fixture",
            "source_locator":"https://example.invalid/official-archive/"+kind,
            "published_at":"2026-11-13T18:00:00+05:30",
            "retrieved_at":CLOCK,
            "covered_through":DAY2,
            "original_format":"NORMALIZED_JSON_WITH_RAW_RECEIPT",
            "review_note":"Synthetic test - signer independently inspects source",
        })
    payload={
        "schema":1,"mode":"PAPER_ONLY",
        "dataset":"synthetic-source-regression",
        "documents":documents,
    }
    signature=private.sign(canonical(payload))
    payload["attestation"]={
        "reviewer":"independent-qa",
        "signed_at":SIGNED,
        "signature_base64":base64.b64encode(signature).decode("ascii"),
    }
    path=root/"manifest.json"
    path.write_bytes(canonical(payload))
    return root,path,trust_path,private


def test_f10_signed_seven_source_archive_reconciles_original_file_bytes(tmp_path):
    root,manifest,trust,_=signed_fixture(tmp_path)
    archive=AuditedArchive(root,manifest,trust)
    assert archive.audit_summary()["status"]==(
        "EXTERNAL_REVIEWER_SIGNATURE_AND_SOURCE_BYTES_VERIFIED")
    assert set(archive.documents)==set(SOURCES)
    assert archive.content("MEMBERSHIP")["events"][0]["members"]==NAMES
    assert archive.receipt("NSE_CALENDAR")["sha256"]==sha256(
        (root/"raw/nse_calendar.json").read_bytes()).hexdigest()
    assert archive.audit_summary()["paper_only"] is True
    assert "REVIEWER_SIGNATURE_IS_NOT_AN_EXCHANGE_SIGNATURE" in (
        archive.audit_summary()["limitations"])


def test_f10_changed_original_archive_bytes_rejected_without_silent_repair(tmp_path):
    root,manifest,trust,_=signed_fixture(tmp_path)
    source=root/"raw/nse_calendar.json"
    original=source.read_bytes()
    source.write_bytes(original+b" ")
    with pytest.raises(SourceAuditError,match="SIGNED_SOURCE_HASH"):
        AuditedArchive(root,manifest,trust)
    assert source.read_bytes()==original+b" "


def test_f10_self_signed_or_untrusted_manifest_not_accepted(tmp_path):
    root,manifest,trust,_=signed_fixture(tmp_path)
    keys=json.loads(trust.read_text())
    keys["reviewers"]={}
    trust.write_text(json.dumps(keys),encoding="utf8")
    with pytest.raises(SourceAuditError,match="NOT_IN_INDEPENDENT_TRUST"):
        AuditedArchive(root,manifest,trust)


def test_f10_tampered_signed_manifest_is_rejected(tmp_path):
    root,manifest,trust,_=signed_fixture(tmp_path)
    body=json.loads(manifest.read_text(encoding="utf8"))
    body["dataset"]="falsified-dataset"
    manifest.write_text(json.dumps(body),encoding="utf8")
    with pytest.raises(SourceAuditError,match="SIGNATURE_INVALID"):
        AuditedArchive(root,manifest,trust)


def test_f10_trust_anchor_must_not_be_bundled_with_signed_archives(tmp_path):
    root,manifest,trust,_=signed_fixture(tmp_path)
    inside=root/"fake-trusted-reviewers.json"
    inside.write_bytes(trust.read_bytes())
    with pytest.raises(SourceAuditError,match="OUTSIDE_SOURCE_ARCHIVE"):
        AuditedArchive(root,manifest,inside)


def test_f10_duplicate_source_partition_rejected(tmp_path):
    root,manifest,trust,private=signed_fixture(tmp_path)
    payload=json.loads(manifest.read_text(encoding="utf8"))
    duplicate=deepcopy(payload["documents"][0])
    payload["documents"].append(duplicate)
    unsigned={k:v for k,v in payload.items() if k!="attestation"}
    payload["attestation"]["signature_base64"]=base64.b64encode(
        private.sign(canonical(unsigned))).decode()
    manifest.write_bytes(canonical(payload))
    with pytest.raises(SourceAuditError,match="DUPLICATE_ORIGINAL_SOURCE_FILE"):
        AuditedArchive(root,manifest,trust)


def test_f03_missing_stock_series_is_not_fabricated(tmp_path):
    docs=synthetic_documents()
    docs["DAILY_OHLCV"]["series"]["MOCK000.NS"]=[{
        "date":DAY1,"open":100,"high":101,"low":99,"close":100,
        "volume":1000,"available_at":"2026-11-12T15:30:00+05:30",
        "adjustment_known_at":"2026-11-12T15:30:00+05:30",
    }]
    root,manifest,trust,_=signed_fixture(tmp_path,docs=docs)
    data=Point3Dataset(AuditedArchive(root,manifest,trust))
    assert data.members_at(datetime.fromisoformat(
        "2026-11-12T09:15:00+05:30"))==tuple(NAMES)
    with pytest.raises(HistoricalSignalError,
                       match="MISSING_HISTORICAL_STOCK_OR_INDEX_SERIES"):
        independently_generate(
            data,sleeves={"intraday":30000,"swing":35000,
                          "positional":35000})
    with pytest.raises(HistoricalSignalError,
                       match="MISSING_COMPLETED_ASOF_BAR_FOR_RESEARCH_DECISION"):
        data.bars("MOCK000.NS",datetime.fromisoformat(
            DAY2+"T00:00:00").date(),datetime.fromisoformat(
                DAY2+"T18:30:00+05:30"))


def test_f03_future_split_adjustment_cannot_leak_into_prior_signals():
    source={
        "available_at":"2026-11-12T16:30:00+05:30",
        "adjustment_known_at":"2026-11-20T16:30:00+05:30",
    }
    with pytest.raises(HistoricalSignalError,
                       match="FUTURE_PRICE_OR_CORPORATE_ACTION"):
        _release(source,datetime.fromisoformat(
            "2026-11-12T18:30:00+05:30"))


def test_f03_date_of_membership_must_be_observed_before_buy_decision(tmp_path):
    docs=synthetic_documents()
    docs["MEMBERSHIP"]["events"][0]["observed_at"]=(
        "2026-11-12T18:00:00+05:30")
    root,manifest,trust,_=signed_fixture(tmp_path,docs)
    data=Point3Dataset(AuditedArchive(root,manifest,trust))
    with pytest.raises(HistoricalSignalError,
                       match="NO_POINT_IN_TIME_NIFTY500_MEMBERSHIP"):
        data.members_at(datetime.fromisoformat(
            "2026-11-12T09:20:00+05:30"))


def test_f03_preserved_baseline_orb_requires_actual_five_minute_breakout():
    data=type("ReadOnlyDataset",(),{})()
    data.five_min={DAY1:{NAMES[0]:[
        {"timestamp":f"{DAY1}T09:{minute:02}:00+05:30",
         "high":h,"low":l,"close":c,"volume":1000}
        for minute,h,l,c in (
            (15,100,99,99.8),(20,100.1,99.5,100),
            (25,100,99.4,99.9),(30,101.5,100.0,101.2))]}}
    signal=_baseline_intraday(data,date.fromisoformat(DAY1),[NAMES[0]])
    assert len(signal)==1
    assert signal[0]["ticker"]==NAMES[0]
    assert signal[0]["signal_at"]==f"{DAY1}T09:35:00+05:30"
    assert signal[0]["signal_source"]=="PINNED_MARKET_SCANNER_ORB_HIT"
    assert signal[0]["independent_gate_status"]==(
        "PRICE_BREAKOUT_ONLY_NOT_FINAL_ENTRY")


def test_f03_prior_fill_costs_impact_subsequent_sizing_cash():
    class PaperTape:
        sleeves={"intraday":10000,"swing":10000,"positional":10000}
        @staticmethod
        def validated_fills(label):
            return [{
                "fill_id":"first", "order_id":"order1",
                "ticker":NAMES[0],"product":"D","side":"BUY",
                "timestamp":f"{DAY1}T09:21:10+05:30",
                "quantity":10,"price_inr":100,
                "horizon":"swing",
            }]
    held,cash,basis=_stock_inventory(
        IncrementalPastFillState(PaperTape()),"gemini","swing",
        datetime.fromisoformat(f"{DAY2}T18:30:00+05:30"))
    assert held=={NAMES[0]:10}
    assert cash < 9000  # broker fees are subtracted as well
    assert basis[NAMES[0]]==100


def test_f10_many_signed_archive_chunks_combine_unique_stock_histories(tmp_path):
    root,manifest,trust,private=signed_fixture(tmp_path)
    doc=json.loads(manifest.read_text(encoding="utf8"))
    source={"schema":1,"kind":"DAILY_OHLCV","series":{
        NAMES[0]:[{
            "date":DAY1,"open":100,"high":102,"low":99,
            "close":101,"volume":100000,
            "available_at":f"{DAY1}T16:30:00+05:30",
            "adjustment_known_at":f"{DAY1}T16:30:00+05:30",
        }]}}
    part=root/"raw/daily_stock_part_001.json"
    part.write_bytes(canonical(source))
    part_raw=root/"raw/daily_stock_part_001.issuer-raw.json"
    part_raw.write_bytes(part.read_bytes())
    original=next(x for x in doc["documents"]
                  if x["kind"]=="DAILY_OHLCV")
    receipt={**original,"path":"raw/daily_stock_part_001.json",
             "sha256":sha256(part.read_bytes()).hexdigest(),
             "original_raw_path":"raw/daily_stock_part_001.issuer-raw.json",
             "original_raw_sha256":sha256(part_raw.read_bytes()).hexdigest()}
    doc["documents"].append(receipt)
    payload={k:v for k,v in doc.items() if k!="attestation"}
    doc["attestation"]["signature_base64"]=base64.b64encode(
        private.sign(canonical(payload))).decode()
    manifest.write_bytes(canonical(doc))
    archived=AuditedArchive(root,manifest,trust)
    assert NAMES[0] in archived.content("DAILY_OHLCV")["series"]
    assert len(archived.audit_summary()["source_sha256"]["DAILY_OHLCV"])==2
    # A second signed partition that repeats the ticker is rejected.
    part2=root/"raw/daily_stock_part_002.json"
    part2.write_bytes(canonical(source))
    part2_raw=root/"raw/daily_stock_part_002.issuer-raw.json"
    part2_raw.write_bytes(part2.read_bytes())
    repeated={**receipt,"path":"raw/daily_stock_part_002.json",
              "sha256":sha256(part2.read_bytes()).hexdigest(),
              "original_raw_path":"raw/daily_stock_part_002.issuer-raw.json",
              "original_raw_sha256":sha256(part2_raw.read_bytes()).hexdigest()}
    doc["documents"].append(repeated)
    payload={k:v for k,v in doc.items() if k!="attestation"}
    doc["attestation"]["signature_base64"]=base64.b64encode(
        private.sign(canonical(payload))).decode()
    manifest.write_bytes(canonical(doc))
    duplicated=AuditedArchive(root,manifest,trust)
    with pytest.raises(SourceAuditError,match="DUPLICATE_ARCHIVED_DAILY_TICKER"):
        duplicated.content("DAILY_OHLCV")


def test_f10_mutated_original_issuer_receipt_is_rejected(tmp_path):
    root,manifest,trust,_=signed_fixture(tmp_path)
    raw=root/"raw/membership.issuer-raw.json"
    raw.write_bytes(raw.read_bytes()+b"CRYPTOGRAPHIC_ORIGIN_MISMATCH")
    with pytest.raises(SourceAuditError,match="RAW_EXCHANGE_RECEIPT_SHA"):
        AuditedArchive(root,manifest,trust)


def test_f03_refuses_default_or_double_counted_capital():
    with pytest.raises(HistoricalSignalError,match="EXPLICIT_SAME_CAPITAL"):
        _explicit_sleeves(None)
    with pytest.raises(HistoricalSignalError,match="MUST_BE_VALID_AND_SUM"):
        _explicit_sleeves({
            "mode":"PAPER_ONLY","capital_inr":100000,
            "sleeves":{"intraday":50000,"swing":50000,
                       "positional":50000}})
    assert _explicit_sleeves({
        "mode":"PAPER_ONLY","capital_inr":100000,
        "sleeves":{"intraday":30000,"swing":35000,
                   "positional":35000}})["swing"]==35000


def test_f03_portfolio_cursor_uses_only_past_fills_and_forbids_time_reversal():
    class PaperTape:
        sleeves={"intraday":10000,"swing":10000,"positional":10000}
        @staticmethod
        def validated_fills(label):
            return [{
                "fill_id":"initial_buy",
                "order_id":"order1","ticker":NAMES[0],
                "product":"D","side":"BUY",
                "timestamp":f"{DAY1}T09:21:10+05:30",
                "quantity":10,"price_inr":100,"horizon":"swing",
            }]
    state=IncrementalPastFillState(PaperTape())
    before=datetime.fromisoformat(f"{DAY1}T09:21:09+05:30")
    after=datetime.fromisoformat(f"{DAY1}T09:21:11+05:30")
    assert state.state_until("gemini","swing",before)[0]=={}
    held,cash,_=state.state_until("gemini","swing",after)
    assert held=={NAMES[0]:10}
    assert cash<9000
    with pytest.raises(HistoricalSignalError,match="MOVED_BACKWARD"):
        state.state_until("gemini","swing",before)


def test_f03_exit_reconstruction_is_monotonic_and_flat_to_flat():
    from india_trader.gemini_point3_exit_audit import PositionCycleCursor
    class EventEvidence:
        @staticmethod
        def validated_fills(label):
            return [
                {"horizon":"swing","ticker":NAMES[0],"side":"BUY",
                 "timestamp":f"{DAY1}T09:21:00+05:30",
                 "quantity":100,"price_inr":100,
                 "signal_session":"2026-11-11"},
                {"horizon":"swing","ticker":NAMES[0],"side":"SELL",
                 "timestamp":f"{DAY2}T09:21:00+05:30",
                 "quantity":40,"price_inr":105,
                 "signal_session":"2026-11-11"},
                {"horizon":"swing","ticker":NAMES[0],"side":"SELL",
                 "timestamp":f"{DAY2}T09:22:00+05:30",
                 "quantity":60,"price_inr":106,
                 "signal_session":"2026-11-11"},
            ]
    cursor=PositionCycleCursor(EventEvidence(),"gemini","swing")
    first=cursor.before(datetime.fromisoformat(
        f"{DAY1}T18:30:00+05:30"))
    assert first[NAMES[0]]["quantity"]==100
    halfway=cursor.before(datetime.fromisoformat(
        f"{DAY2}T09:21:30+05:30"))
    assert halfway[NAMES[0]]["quantity"]==60
    assert cursor.before(datetime.fromisoformat(
        f"{DAY2}T18:30:00+05:30"))=={}
    with pytest.raises(HistoricalSignalError,match="DECISION_MOVED_BACKWARD"):
        cursor.before(datetime.fromisoformat(
            f"{DAY1}T18:30:00+05:30"))


def test_f03_independent_regular_intraday_flat_exit_needs_prior_buy():
    from india_trader.gemini_point3_exit_audit import (
        PositionCycleCursor,_intraday_exit_rationale)
    class Proof:
        @staticmethod
        def validated_fills(label):
            return [{
                "horizon":"intraday","ticker":NAMES[0],"side":"BUY",
                "timestamp":f"{DAY1}T09:40:00+05:30",
                "quantity":2,"price_inr":100,
                "signal_session":DAY1,
            }]
    date_obj=date.fromisoformat(DAY1)
    data=type("MinimalVerifiedSession",(),{})()
    data.kind={date_obj:"NORMAL"}
    candidate={
        "ticker":NAMES[0],"side":"BUY",
        "signal_session":DAY1,
        "strategy_version":"intra-orb-gemini-v1",
        "stop_inr":98,
    }
    signals={"signals":{"gemini":{"intraday":[candidate]}}}
    sell={
        "horizon":"intraday","ticker":NAMES[0],
        "timestamp":f"{DAY1}T15:05:05+05:30",
        "quantity":2,"side":"SELL",
    }
    cursor=PositionCycleCursor(Proof(),"gemini","intraday")
    audit=_intraday_exit_rationale(
        data,signals,Proof(),"gemini",sell,cursor)
    assert audit["reason"]=="REGULAR_SESSION_1505_OR_LATER_FLAT"
    assert audit["source"]=="PINNED_PAPER_INTRADAY_TIME_EXIT"


def test_f03_signed_nse_index_history_cannot_be_relabelled_as_upstox(tmp_path):
    from india_trader.gemini_point3_signal_research import _gemini_intraday
    docs=synthetic_documents()
    docs["DAILY_OHLCV"]["series"]["^NIFTY500"]=[{
        "date":DAY1,"open":100,"high":101,"low":99,
        "close":100.5,"volume":100000,
        "provider":"NSE",
        "available_at":f"{DAY1}T16:30:00+05:30",
        "adjustment_known_at":f"{DAY1}T16:30:00+05:30",
    }]
    root,manifest,trust,_=signed_fixture(tmp_path,docs)
    data=Point3Dataset(AuditedArchive(root,manifest,trust))
    assert data.source_provider("^NIFTY500",date.fromisoformat(DAY1))=="NSE"
    with pytest.raises(
            HistoricalSignalError,match="SOURCE_MUST_NOT_BE_FAKE_UPSTOX"):
        _gemini_intraday(
            data,date.fromisoformat(DAY2),
            date.fromisoformat(DAY1),tuple(NAMES))
