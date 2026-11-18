"""Codex-deferred regression fixtures for read-only Points 10–13.

No test is executed while authoring this source branch. Fixtures are deliberately
synthetic; a passing fixture is not original NSE data, broker fees or returns.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime
import math

import pytest

from india_trader.core import IST
from india_trader.strategy_contracts import CANDIDATES, LEGACY, PROFILES
from india_trader.gemini_operational_review import (
    position_exit_rows, research_funnel, intraday_funnel, cancellations)
from india_trader.gemini_risk_adjusted_comparison import (
    RiskComparisonError, fold_risk, risk_summary)
from india_trader.gemini_dashboard_historical import (
    HistoricalDashboardError, _risk_comparison)


NOW=datetime.fromisoformat("2026-11-15T13:20:00+05:30")


def _position(version, *, original_policy=True):
    row={
        "ticker":"TEST.NS","quantity":3,"average_cost_inr":100.,
        "strategy_version":version,
        "exit_policy_version":PROFILES[version]["exit_policy_version"]
            if original_policy else "someone-elses-policy",
        "risk_policy_version":PROFILES[version]["risk_policy_version"],
        "cost_policy_version":PROFILES[version]["cost_policy_version"],
        "stop_inr":90.,"trailing_stop_inr":95.,
        "target_inr":130.,"exit_mode":"EOD_STRUCTURAL_ONLY",
        "opened_at":"2026-11-12T10:10:00+05:30",
    }
    return row


def test_per_holding_original_policy_never_upgrades_an_old_legacy_holding():
    legacy=_position(LEGACY["swing"])
    newer=_position(CANDIDATES["swing"])
    newer["ticker"]="GEMINI.NS"
    newer["catastrophe_stop_inr"]=80.
    rows=position_exit_rows({
        "trading":{"positions":[]},
        "overnight":{
            "swing":{"account":{
                "accounting":{"open_positions":[legacy,newer]},
                "swing_protected_positions":[{
                    "ticker":"TEST.NS",
                    "active_stop_inr":96.,
                    "pending_exit_quantity":1,
                    "pending_exit_reason":"STOP_OR_TRAIL",
                    "market_mark_status":"STALE",
                }],
            }},
        },
    })
    assert len(rows)==2
    original,next_one=rows
    assert original["strategy_version"]==LEGACY["swing"]
    assert original["exit_policy_version"]==(
        PROFILES[LEGACY["swing"]]["exit_policy_version"])
    assert original["original_policy_proof"]==(
        "PERSISTED_POSITION_POLICY_MATCHES_PINNED_CONTRACT")
    assert original["active_trailing_stop_inr"]==96.
    assert original["pending_protective_sell_shares"]==1
    assert original["monitor_quote_status"]=="STALE"
    assert original["catastrophe_stop_inr"] is None
    assert next_one["strategy_version"]==CANDIDATES["swing"]
    assert next_one["catastrophe_stop_inr"]==80.
    legacy["exit_policy_version"]="wrong-new-label"
    assert position_exit_rows({
        "trading":{"positions":[]},"overnight":{
            "swing":{"account":{"accounting":{"open_positions":[legacy]}}}
        }})[0]["original_policy_proof"]==(
            "SOURCE_POSITION_POLICY_NOT_VERIFIABLE")


def _overnight_research():
    top=[{"ticker":f"S{i:03}.NS","rank":i,
          "score":float(i-30)} for i in range(1,26)]
    quality={
        row["ticker"]:{
            "corporate_actions_verified":True,
            "surveillance_verified":True,
            "circuit_history_verified":True,
            "provider":"UPSTOX",
            "latest_date":"2026-11-13",
        } for row in top}
    return {
        "status":"SCANNED","as_of":"2026-11-13",
        "generated_at":"2026-11-14T20:00:00+05:30",
        "universe_coverage":{
            "total":500,"valid":500,"excluded":0,
            "complete":True,"paper_staging_eligible":True},
        "eligible":40,"ranked":40,"ranked_top25":top,
        "source_quality":quality,
    }


def test_nifty500_full_asof_funnel_retains_negative_ranks_and_unknown_execution():
    report=_overnight_research()
    view=research_funnel(report,"positional",now=NOW)
    assert view["status"]=="CURRENT_ASOF_RANKING_SOURCE_REPORTED"
    assert view["official_nifty500_count"]==500
    assert view["eligible_strategy_candidates"]==40
    assert view["top25_count"]==25
    assert view["source_verified_top25_count"]==25
    assert view["top25"][0]["score"]<0
    assert view["next_session_execution_verified_count"] is None
    assert view["trading_entry_allowed_from_funnel"] is False
    report["source_quality"]["S001.NS"]["corporate_actions_verified"]=False
    assert research_funnel(report,"positional",now=NOW)[
        "source_verified_top25_count"]==24
    report["ranked_top25"][4]["rank"]=99
    missing=research_funnel(report,"positional",now=NOW)
    assert missing["top25_count"] is None
    assert missing["status"]=="RESEARCH_SOURCE_DATA_INCOMPLETE"


def test_funnel_refuses_partial_subset_as_official_full_500_and_stale_report():
    report=_overnight_research()
    report["universe_coverage"]["total"]=400
    report["universe_coverage"]["valid"]=400
    result=research_funnel(report,"swing",now=NOW)
    assert result["official_nifty500_count"] is None
    assert result["top25_count"] is None
    report=_overnight_research()
    report["generated_at"]="2026-10-01T13:20:00+05:30"
    assert research_funnel(report,"swing",now=NOW)["research_capture_fresh"] is False


def test_intraday_nightly_orb_top25_is_read_only_not_next_day_execution():
    watch=[{"ticker":f"IN{i:03}.NS","prior_day_relative_volume":
            30.-i,"report_date":"2026-11-13"} for i in range(25)]
    night={
        "status":"READY","profile":CANDIDATES["intraday"],
        "source":"VERIFIED_NIFTY500_UPSTOX_EOD",
        "research_date":"2026-11-13",
        "at":"2026-11-14T20:00:00+05:30",
        "coverage":{"universe":500,"checked":500,
                    "qualified":35,"excluded":465,
                    "source_failures":0,"selected":25},
        "watchlist":watch,
    }
    view=intraday_funnel(night,now=NOW)
    assert view["source_verified_top25_count"]==25
    assert view["next_session_execution_verified_count"] is None
    assert view["eligible_strategy_candidates"]==35
    assert view["top25_count"]==25
    assert view["trading_entry_allowed_from_funnel"] is False
    bad=deepcopy(night)
    bad["coverage"]["source_failures"]=1
    assert intraday_funnel(bad,now=NOW)["top25_count"] is None
    bad=deepcopy(night)
    bad["watchlist"][0]["report_date"]="2026-11-16"
    assert intraday_funnel(bad,now=NOW)["source_verified_top25_count"] is None


def _cancel_state():
    return {
        "mode":"PAPER_ONLY","orders_possible":False,
        "orders":[
            {"id":"buy-cancel","ticker":"A.NS","side":"BUY",
             "quantity":10,"filled_quantity":2,"status":"CANCELLED"},
            {"id":"buy-rejected","ticker":"B.NS","side":"BUY",
             "quantity":5,"filled_quantity":0,"status":"REJECTED"},
            {"id":"sell-cancel","ticker":"C.NS","side":"SELL",
             "quantity":5,"filled_quantity":0,"status":"CANCELLED"},
        ],
        "events":[
            {"at":"2026-11-13T10:10:00+05:30","kind":"CANCELLED",
             "order_id":"buy-cancel","ticker":"A.NS","reason":"USER_WITHDREW"},
            {"at":"2026-11-13T10:11:00+05:30","kind":"REJECTED",
             "order_id":"buy-rejected","ticker":"B.NS","reasons":["NO_CASH"]},
            {"at":"2026-11-13T10:12:00+05:30","kind":"CANCELLED",
             "order_id":"sell-cancel","ticker":"C.NS","reason":"PROTECTIVE_ORDER_WITHDRAWN"},
        ],
        "entry_cancel_audit":[{
            "paper_only":True,
            "at":"2026-11-13T10:10:00+05:30",
            "reason":"USER_WITHDREW_PENDING_BUYS",
            "cancelled_pending_order_ids":["buy-cancel"],
            "blocked_order_ids":["new-signal"],
            "cancelled_remaining_shares":8,
            "protective_sell_orders_cancelled":0,
        }],
        "overnight_batches":[{
            "status":"CANCELLED","cancel_reason":"USER_WITHDREW",
            "cancelled_at":"2026-11-13T10:15:00+05:30"}],
    }


def test_cancellation_rejection_and_buy_tombstone_are_distinct_original_events():
    data=cancellations(_cancel_state(),"swing")
    assert data["status"]=="ORIGINAL_PAPER_EVENT_CROSSCHECK_COMPLETE"
    assert data["counts"]["cancelled"]==2
    assert data["counts"]["rejected"]==1
    assert data["counts"]["cancelled_protective_sells"]==1
    assert data["counts"]["source_discrepancies"]==0
    assert data["intent_revocations"][0]["affected_pending_buy_orders"]==1
    assert len(data["staged_batch_cancellations"])==1
    assert data["events"][0]["cancelled_protective_sell"] is True
    tampered=_cancel_state()
    tampered["events"].pop()
    assert cancellations(tampered,"swing")["counts"]["source_discrepancies"]>0
    duplicated=_cancel_state()
    duplicated["events"].append(deepcopy(duplicated["events"][0]))
    assert cancellations(duplicated,"swing")["status"]==(
        "ORIGINAL_EVENT_CROSSCHECK_INCOMPLETE")
    assert cancellations({}, "positional")["status"]=="SOURCE_UNAVAILABLE"


def _points(multiplier):
    baseline=35000.
    prices=[100.,101.,100.5,103.,102.5,105.,104.]
    out=[]
    for i,x in enumerate(prices):
        out.append({
            "date":f"2026-11-{i+1:02d}",
            "equity_inr":baseline + (x-100.)*multiplier,
            "nifty500_tri":100.+i+(i%3)*.2,
            "exposure_pct":10.+i,
            "modeled_fees_cumulative_inr":i*1.25,
            "gross_turnover_cumulative_inr":i*250.,
            "completed_cycles_cumulative":i//2,
        })
    return out


def test_same_session_baseline_gemini_risk_adjusted_after_cost_metrics():
    source={
        label:{"per_horizon":{
            "swing":{"capital_inr":35000.,"points":_points(mult)}
        }}
        for label,mult in (("baseline",1.0),("gemini",2.0))
    }
    out=fold_risk(source,"swing","2026-11-02","2026-11-07")
    assert out["shared_nifty500_tri_sessions"] is True
    assert out["baseline"]["sessions"]==6
    assert out["gemini"]["sessions"]==6
    assert out["gemini"]["modelled_fees_in_fold_inr"]==pytest.approx(7.5)
    assert out["gemini"]["gross_turnover_in_fold_inr"]==pytest.approx(1500.)
    assert out["gemini"]["completed_flat_to_flat_cycles_in_fold"]==3
    assert out["gemini"]["beta_to_nifty500_tri"] is not None
    assert out["gemini_minus_baseline"]["sharpe_zero_cash_rate"] is not None
    assert out["outperformance_independently_certified"] is False
    projected=_risk_comparison(out)
    assert projected["risk_adjusted_paper_metrics_not_certified"] is True
    forged=deepcopy(out)
    forged["gemini_minus_baseline"]["max_drawdown_pct"]=200.
    with pytest.raises(HistoricalDashboardError,
                       match="RISK_DELTA_NOT_DERIVED"):
        _risk_comparison(forged)
    missing=_points(1.)
    missing[0].pop("nifty500_tri")
    source["baseline"]["per_horizon"]["swing"]["points"]=missing
    with pytest.raises(KeyError):
        fold_risk(source,"swing","2026-11-01","2026-11-07")


def test_constant_paper_series_returns_undefined_sharpe_not_infinity():
    rows=[{"equity_inr":35000.,"exposure_pct":0.} for _ in range(60)]
    r=risk_summary(rows,35000.)
    assert r["sharpe_zero_cash_rate"] is None
    assert r["sortino_zero_cash_rate"] is None
    assert r["calmar_zero_cash_rate"] is None
    assert r["max_drawdown_pct"]==0.
    assert all(not isinstance(v,float) or math.isfinite(v) for v in r.values())


def test_legacy_risk_off_ranking_count_is_not_labeled_price_history_outage():
    report = _overnight_research()
    report['status'] = 'RISK_OFF'
    report.pop('ranked_top25')
    result = research_funnel(report, 'swing', now=NOW)
    assert result['status'] == 'RANKING_NOT_RECORDED'
    assert result['report_status'] == 'RISK_OFF'
    assert result['ranking_evidence_status'] == 'NOT_RECORDED'
    assert result['history_available_count'] == 500
    assert result['top25_count'] is None
    assert result['top25'] == []
    assert result['trading_entry_allowed_from_funnel'] is False
