"""Codex-deferred P07–P09 source fixtures; never a profitability validation.

Every synthetic result is labelled modeled-only. These cases ensure no
caller can turn one positive NAV delta into certified historical alpha.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import date, timedelta
from types import SimpleNamespace

import pytest

from india_trader.core import IST
from india_trader.gemini_historical_net_acceptance import (
    HistoricalAcceptanceError, _paired_block_bootstrap, assess)
from india_trader.gemini_historical_tariffs import (
    HistoricalTariffError, apply_historical_fill, parsed_schedule_source)
from india_trader.gemini_costs_stage5 import SCHEDULE
from india_trader.gemini_dashboard_historical import (
    latest_historical_review, _project)
from india_trader.gemini_historical_archive_coverage import coverage_report
from india_trader.gemini_point3_signal_research import Point3Dataset
from india_trader.gemini_point3_provenance import clock


def synthetic_signed_study():
    # Only a single 2025 retrospective paper day, not enough history.
    one={"date":"2025-02-04","equity_inr":35010.0,
         "nifty500_tri":22000.0}
    two={"date":"2025-02-04","equity_inr":35025.0,
         "nifty500_tri":22000.0}
    scenario={}
    for label, sample in (("baseline",one),("gemini",two)):
        scenario[label]={
            "per_horizon":{
                h:{"capital_inr":35000.0,
                   "points":[dict(sample)]} for h in
                ("intraday","swing","positional")},
            "chronological_partitions":{
                h:{"structurally_covered_against_supplied_calendar":False}
                for h in ("OOS_2016_2020","LOCKED_2021_2026",
                          "INTRADAY_VALIDATION_2024",
                          "INTRADAY_LOCKED_2025_2026")},
        }
    return {
        "mode":"PAPER_ONLY",
        "source_audit":{
            "status":"EXTERNAL_REVIEWER_SIGNATURE_AND_SOURCE_BYTES_VERIFIED",
            "archive_identity_sha256":"a"*64,
        },
        "tape_to_source_cross_checks":{
            "status":"PAPER_TAPE_VALUES_MATCH_TRUSTED_SIGNED_HISTORICAL_FILES"},
        "independent_sell_causality":{
            "status":"ALL_SELL_DECISION_CHAINS_RECONSTRUCTED"},
        "historical_source_coverage":{
            "status":"INCOMPLETE_SIGNED_HISTORICAL_COVERAGE"},
        "independent_shared_capital_audit":{"fully_reconstructed":False},
        "independently_matched_archived_buy_fills":{
            "matched_source_signals":[{
                "status":"SOURCE_RESEARCH_MATCHED_WITH_ARCHIVED_LEVEL1"}],
            "not_fully_independent_entry_proof":[]},
        "baseline_vs_gemini_fill_comparison":{
            "mode":"PAPER_ONLY",
            "status":"REPLAYED_PAPER_ACTIONS_NOT_STRATEGY_EDGE_VALIDATED",
            "source_sha256":"f"*64,
            "fee_tariff_scenario":"2026_TARIFF_HISTORICAL_COUNTERFACTUAL",
            "scenario_results":{
                str(bps):deepcopy(scenario) for bps in (0,15,30,50)},
        },
    }


def test_net_unsupported_historical_sample_and_2026_retro_tariff_not_certified():
    report=assess(synthetic_signed_study())
    assert report["status"]=="HISTORICAL_NET_EDGE_NOT_INDEPENDENTLY_CERTIFIED"
    assert not report["gate_status"]["source_coverage"]
    assert not report["gate_status"]["actual_date_specific_broker_costs"]
    assert "RETROSPECTIVE_2026_FEES_NOT_HISTORICAL_ACCOUNT_CHARGES" in (
        report["acceptance_blockers"])
    assert report["horizons"]["intraday"]["LOCKED_2025_2026"][
        "statistics_meet_conservative_reference_rule"] is False


def test_pairing_mismatched_original_days_is_a_hard_error():
    sample=synthetic_signed_study()
    row=sample["baseline_vs_gemini_fill_comparison"][
        "scenario_results"]["0"]["gemini"]["per_horizon"]["intraday"][
        "points"][0]
    row["date"]="2025-02-05"
    with pytest.raises(HistoricalAcceptanceError,
                       match="BASELINE_GEMINI_OBSERVATION_DATES_UNMATCHED"):
        assess(sample)


def test_paired_block_bootstrap_uses_simultaneous_bonferroni_bound():
    baseline=[0.0]*120
    candidate=[0.001]*120
    stats=_paired_block_bootstrap(baseline,candidate,seed=7)
    assert stats["status"]=="PAIRED_CIRCULAR_BLOCK_BOOTSTRAP_COMPUTED"
    assert stats["simultaneous_lower_daily_pct_points"]>0
    assert stats["familywise_adjusted_alpha"] == pytest.approx(.05/6)
    assert _paired_block_bootstrap(baseline[:40],
                                   candidate[:40],seed=7)["status"] == (
                                       "INSUFFICIENT_PAIRED_DAILY_SESSIONS")


def test_original_effective_dated_tariff_replay_does_not_mutate_2026_policy():
    rate_fields=(
        "exchange_bps","sebi_bps","ipft_bps","gst_pct","dp_sell_inr",
        "brokerage_cap_inr","intraday_brokerage_bps",
        "delivery_brokerage_pct_cap","intraday_stt_sell_bps",
        "delivery_stt_bps","intraday_stamp_buy_bps",
        "delivery_stamp_buy_bps")
    schedule={
        "policy":"upstox-original-historical-2020",
        "effective_from":"2020-01-01",
        "effective_through":"2020-12-31",
        "broker":"UPSTOX",
        "original_contract_note_or_official_tariff_sha256":"b"*64,
        "published_at":"2019-12-15T10:00:00+05:30",
        "tax_base_evidence":"GST_FULL_COMPONENT_TAX_BASE_REVIEWED",
        "source_locator":"https://upstox.com/archive/2020-tariff",
        **{key:SCHEDULE[key] for key in rate_fields},
    }
    source={"schema":1,"kind":"BROKER_TARIFF_HISTORY",
            "schedules":[schedule]}
    policies=parsed_schedule_source(source)
    fill={
        "fill_id":"historical-paper-buy-1","order_id":"paper-order-1",
        "ticker":"ABC.NS","product":"D","side":"BUY",
        "timestamp":"2020-02-04T10:00:00+05:30",
        "quantity":5,"price_inr":"100",
    }
    original_2026=dict(SCHEDULE)
    book,charges,inserted=apply_historical_fill([],fill,policies)
    assert inserted
    assert charges["total_inr"]>=0
    assert book[0]["cost_policy_version"]==schedule["policy"]
    assert book[0]["historical_actual_account_charge_reconciled"] is False
    assert SCHEDULE==original_2026
    untrusted=deepcopy(source)
    untrusted["schedules"][0]["effective_through"]="2019-12-31"
    with pytest.raises(HistoricalTariffError):
        parsed_schedule_source(untrusted)


def test_dashboard_never_promotes_user_controlled_status_to_certified_profit():
    analysis=assess(synthetic_signed_study())
    analysis["original_source_research_sha256"]="c"*64
    analysis["status"]="EVIDENCE_AND_STATISTICS_GATES_PASSED"
    analysis["strategy_specific_regime_evidence"]={
        "by_horizon":{h:{
            "baseline":{"benchmark":"NIFTY 50 (legacy)",
                        "state":"NOT_INDEPENDENTLY_REPRODUCED"},
            "gemini":{"benchmark":"NIFTY 500","state":"UNVERIFIED"},
        } for h in ("intraday","swing","positional")}}
    view=_project(analysis)
    assert view["outperformance_certified"] is False
    assert view["status"]=="HISTORICAL_MODELED_RESULTS_AVAILABLE_UNCERTIFIED"
    assert set(view["by_horizon"])=={"intraday","swing","positional"}
    assert latest_historical_review(path="")["status"]=="NO_HISTORICAL_STUDY"


def test_signed_500_stock_day_coverage_requires_an_explicit_closure_source():
    data=object.__new__(Point3Dataset)
    d1=date(2026,11,12)
    d2=date(2026,11,13)
    data.sessions=[d1,d2]
    tickers=tuple("S%03d.NS"%x for x in range(500))
    data.membership=[(
        clock("2026-11-11T15:00:00+05:30"),date(2026,11,11),
        tickers)]
    source={"schema":1,"kind":"NSE_CLOSURES","sessions":{}}
    class Signer:
        identity="c"*64
        def __init__(self):
            self.documents={"NSE_CLOSURES":[{"issuer_raw_sha256":"f"*64}]}
        def content(self,kind):
            assert kind=="NSE_CLOSURES"
            return source
    data.archive=Signer()
    data.daily={
        ticker:[{"date":d.isoformat()} for d in (d1,d2)]
        for ticker in ("^NIFTY500","^NSEI","^INDIAVIX",*tickers)
    }
    data.source={"NSE_CALENDAR":{"schema":1,"kind":"NSE_CALENDAR",
                                  "sessions":[]}}
    data.eligibility={d.isoformat():{ticker:{} for ticker in tickers}
                      for d in (d1,d2)}
    data.adjustments={d.isoformat():{ticker:{} for ticker in tickers}
                      for d in (d1,d2)}
    data.five_min={d.isoformat():{ticker:[{"timestamp":"source-present"}]
                                for ticker in tickers} for d in (d1,d2)}
    data.level1={}
    complete=coverage_report(data,require_all_level1=False)
    assert complete["status"]=="SIGNED_ARCHIVE_COVERAGE_STRUCTURALLY_COMPLETE"
    assert complete["historical_publisher_authenticity_certified"] is False
    del data.archive.documents["NSE_CLOSURES"]
    incomplete=coverage_report(data,require_all_level1=False)
    assert incomplete["status"]=="INCOMPLETE_SIGNED_HISTORICAL_COVERAGE"
    assert incomplete["missing_counts"]["OFFICIAL_NON_TRADING_DAY_REGISTER"]==1


def test_independent_signed_review_requires_bound_fee_book_and_external_key(tmp_path):
    cryptography=pytest.importorskip("cryptography")
    import base64
    import json
    from india_trader.gemini_point3_provenance import canonical,digest
    from india_trader.gemini_historical_independent_study_review import (
        verified_independent_study,IndependentStudyReviewError)
    from india_trader.gemini_historical_net_acceptance import POLICY,STRESS
    from cryptography.hazmat.primitives.asymmetric.ed25519 import (
        Ed25519PrivateKey)
    from cryptography.hazmat.primitives.serialization import (
        Encoding,PublicFormat)
    private=Ed25519PrivateKey.generate()
    public=private.public_key().public_bytes(Encoding.Raw,PublicFormat.Raw)
    research=synthetic_signed_study()
    research["source_audit"]["original_issuer_receipt_sha256"]={
        "BROKER_TARIFF_HISTORY":["a"*64],
        "NSE_CALENDAR":["b"*64],
    }
    for i,stress in enumerate(STRESS):
        for profile in ("baseline","gemini"):
            research["baseline_vs_gemini_fill_comparison"][
                "scenario_results"][stress][profile]["fee_book_digest"] = (
                    "c" if profile=="baseline" else "d")*64
    scenario=research["baseline_vs_gemini_fill_comparison"]["scenario_results"]
    source_folder=tmp_path/"certificate"
    source_folder.mkdir()
    trust_folder=tmp_path/"trust"
    trust_folder.mkdir()
    trust=trust_folder/"trusted-reviewers.json"
    trust.write_text(json.dumps({
        "schema":1,"reviewers":{"qa-independent":public.hex()}}),
        encoding="utf8")
    original_fee_hashes={
        stress:{p:scenario[stress][p]["fee_book_digest"]
                for p in ("baseline","gemini")}
        for stress in STRESS
    }
    evidence={
        "research_sha256":digest(research),
        "archive_identity_sha256":"a"*64,
        "all_original_issuer_publications_reviewer_checked":True,
        "reviewed_raw_issuer_receipt_sha256":{
            "BROKER_TARIFF_HISTORY":["a"*64],
            "NSE_CALENDAR":["b"*64],
        },
        "dated_broker_tariffs_and_account_fee_notes_reconciled":True,
        "original_account_contract_note_sha256":["e"*64],
        "full_scenario_fee_book_sha256":original_fee_hashes,
        "holdout_protocol_independently_preregistered_before_access":True,
        "reference_policy_id":POLICY["id"],
        "policy_registered_at":"2026-01-01T09:15:00+05:30",
        "source_reviewed_at":"2026-11-15T10:00:00+05:30",
    }
    body={"schema":1,"mode":"PAPER_ONLY","evidence":evidence}
    signature=private.sign(canonical(body))
    cert={**body,"attestation":{
        "reviewer":"qa-independent",
        "signed_at":"2026-11-15T11:00:00+05:30",
        "signature_base64":base64.b64encode(signature).decode("ascii"),
    }}
    path=source_folder/"certificate.json"
    path.write_text(json.dumps(cert),encoding="utf8")
    output=verified_independent_study(research,path,trust)
    assert output["issuer_authenticity_verified"] is True
    assert output["reviewer_is_not_exchange_or_broker"] is True
    # Authenticated assertions remain independent QA's substantive
    # responsibility, not proof NSE or Upstox issued synthetic test bytes.
    forged=deepcopy(research)
    forged["source_audit"]["archive_identity_sha256"]="f"*64
    with pytest.raises(IndependentStudyReviewError):
        verified_independent_study(forged,path,trust)
    # A self-bundled trust key cannot become an independent auditor.
    unsafe=source_folder/"trust.json"
    unsafe.write_bytes(trust.read_bytes())
    with pytest.raises(IndependentStudyReviewError):
        verified_independent_study(research,path,unsafe)


def test_original_overnight_signed_buy_permission_and_cash_risk(tmp_path):
    from india_trader.gemini_point3_provenance import digest
    from india_trader.gemini_historical_overnight_buy_audit import (
        check_overnight_entry_trace)
    from india_trader.gemini_historical_buy_gate_audit import BuyGateAuditError
    from types import SimpleNamespace
    from copy import deepcopy

    signal="2026-11-12T18:30:00+05:30"
    observed="2026-11-13T09:20:05+05:30"
    decision="2026-11-13T09:20:08+05:30"
    fill="2026-11-13T09:20:12+05:30"
    candidate={
        "ticker":"MOCK.NS", "profile":"gemini", "horizon":"swing",
        "side":"BUY", "strategy_version":"swing-donchian-gemini-v1",
        "asof_decision_at":signal, "signal_session":"2026-11-12",
    }
    row={
        "side":"BUY","horizon":"swing","ticker":"MOCK.NS",
        "strategy_version":candidate["strategy_version"],"quantity":2,
        "order_id":"ORDER-1","fill_id":"FILL-1",
        "timestamp":fill,"decision_at":decision,"price_inr":"100.5",
        "quote_source_sha256":"c"*64,
    }
    quote={"time":observed,"bid":100,"ask":100.5,"provider":"UPSTOX"}
    execution={
        "mode":"PAPER_ONLY","orders_possible":False,
        "profile":"gemini","horizon":"swing","ticker":"MOCK.NS",
        "strategy_version":candidate["strategy_version"],
        "order_id":"ORDER-1","quantity":2,
        "market_session":"2026-11-13","session_kind":"NORMAL",
        "entry_allowed":True,"decision_at":decision,
        "entry_window_start":"2026-11-13T09:20:00+05:30",
        "entry_window_end":"2026-11-13T09:25:00+05:30",
        "best_bid_inr":100,"best_ask_inr":100.5,"best_ask_size":2,
        "nse_circuit_clear":True,"source_provider":"UPSTOX",
        "quote_source_sha256":"c"*64,
        "original_signal_sha256":digest(candidate),
    }
    risk={
        "mode":"PAPER_ONLY","orders_possible":False,"at":decision,
        "ticker":"MOCK.NS","side":"BUY","quantity":2,
        "cash_before_inr":35000,"pending_buys_before_inr":0,
        "other_sleeves_reserved_inr":0,"fees_expected_inr":10,
        "order_notional_inr":201,"equity_inr":100000,
        "sector_exposure_before_inr":0,"sector_limit_pct":40,
        "position_exposure_before_inr":0,"stock_limit_pct":20,
        "open_position_count":0,"max_positions":5,
        "risk_per_share_inr":2,"available_risk_inr":400,
        "daily_remaining_risk_inr":500,"entry_allowed":True,
    }
    trace={
        "fill_id":"FILL-1","order_id":"ORDER-1","ticker":"MOCK.NS",
        "profile":"gemini","horizon":"swing",
        "strategy_version":candidate["strategy_version"],
        "candidate_sha256":digest(candidate),
        "quote_source_sha256":"c"*64,
        "original_source_packet_sha256":"b"*64,
        "signal_at":signal,"decision_at":decision,"fill_at":fill,
        "execution_gate":{
            "original_packet":execution,
            "original_packet_sha256":digest(execution),
        },
        "risk":{"original_packet":risk,"original_packet_sha256":digest(risk)},
    }
    signed={"schema":1,"kind":"ENTRY_DECISION_TRACE","sessions":{
        "2026-11-13":{"MOCK.NS":[trace]},
    }}
    archive=SimpleNamespace(
        documents={"ENTRY_DECISION_TRACE":[{
            "issuer_raw_sha256":"b"*64,
        }]},
        content=lambda name:signed,
    )
    data=SimpleNamespace(archive=archive,
                         kind={date(2026,11,13):"NORMAL"},
                         sessions=[date(2026,11,12),date(2026,11,13)])
    matched=check_overnight_entry_trace(data,row,candidate,quote,label="gemini")
    assert matched["status"]==(
        "SIGNED_ORIGINAL_OVERNIGHT_DECISION_AND_RISK_RECHECKED")
    # Missing archived original decision does not silently authorize entry.
    archive.documents.clear()
    assert check_overnight_entry_trace(
        data,row,candidate,quote,label="gemini")["status"].startswith(
            "MISSING_SIGNED_ORIGINAL_OVERNIGHT")
    archive.documents={"ENTRY_DECISION_TRACE":[{
        "issuer_raw_sha256":"b"*64}]}
    trace["risk"]["original_packet"]["cash_before_inr"]=1
    trace["risk"]["original_packet_sha256"]=digest(
        trace["risk"]["original_packet"])
    with pytest.raises(BuyGateAuditError, match="ARCHIVED_BUY_CASH"):
        check_overnight_entry_trace(data,row,candidate,quote,label="gemini")
