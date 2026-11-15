"""Point 7/8: safe authenticated read-only historical net/regime projection.

The dashboard NEVER converts a locally present JSON report into an
independently certified broker return. This projection strips raw source
packets, trades, paths, account identifiers and misleading claims.
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
import json
import math
import os
import re

from .core import IST

PATH_ENV="DAY_TRADER_GEMINI_HISTORICAL_NET_REPORT"
HORIZONS=("intraday","swing","positional")
MAX_BYTES=12*1024*1024
HEX64=re.compile(r"^[0-9a-f]{64}$")


class HistoricalDashboardError(ValueError):
    pass


def _number(value):
    if isinstance(value,bool) or not isinstance(value,(float,int)):
        if value is None:
            return None
        raise HistoricalDashboardError("NONNUMERIC_HISTORICAL_ECONOMIC_MEASURE")
    if not math.isfinite(value) or abs(value)>1_000_000_000:
        raise HistoricalDashboardError("NONFINITE_HISTORICAL_PERFORMANCE")
    return round(float(value),6)


def _clean_regime(row):
    if not isinstance(row,dict):
        return {
            "state":"NOT_VERIFIED",
            "reason":"NO_SOURCE_PINNED_REGIME",
            "benchmark":"NIFTY 500",
            "as_of":None,
        }
    state=row.get("state")
    if state not in (
            "RISK-ON","RISK-OFF","UNVERIFIED",
            "NOT_INDEPENDENTLY_REPRODUCED"):
        state="NOT_VERIFIED"
    benchmark=row.get("benchmark")
    if not isinstance(benchmark,str) or len(benchmark)>90:
        raise HistoricalDashboardError("BAD_STRATEGY_BENCHMARK_IDENTITY")
    return {
        "state":state,
        "reason":str(row.get("reason","NOT_VERIFIED"))[:140],
        "benchmark":benchmark,
        "as_of":str(row.get("asof"))[:50] if row.get("asof") else None,
        "independent_broker_issuer_verified":False,
        "policy":str(row.get("regime_rule",""))[:100],
    }


def _empty(status, reason):
    return {
        "status":status,
        "reason":reason,
        "paper_only":True,
        "outperformance_certified":False,
        "reconciliation_status":"NOT_INDEPENDENTLY_CERTIFIED",
        "by_horizon":None,
        "source_archive_identity":None,
    }


def _select(outcome):
    if not isinstance(outcome,dict):
        raise HistoricalDashboardError("MALFORMED_OOS_STRESS_PROJECTION")
    keys=(
        "baseline_net_return_pct",
        "gemini_net_return_pct",
        "gemini_minus_baseline_pct_points",
        "nifty500_tri_return_pct",
        "gemini_excess_vs_tri_pct_points",
        "baseline_sharpe_0_cash_rate",
        "gemini_sharpe_0_cash_rate",
        "baseline_max_drawdown_pct",
        "gemini_max_drawdown_pct",
    )
    return {
        **{k:_number(outcome.get(k)) for k in keys},
        "session_count":int(outcome["session_count"]) if (
            type(outcome.get("session_count")) is int and
            0<=outcome["session_count"]<=100000) else
            (_ for _ in ()).throw(HistoricalDashboardError(
                "INVALID_HISTORICAL_SAMPLE_LENGTH")),
        "first_session":str(outcome.get("first_session"))[:20]
                         if outcome.get("first_session") else None,
        "last_session":str(outcome.get("last_session"))[:20]
                        if outcome.get("last_session") else None,
        "costs_status":"MODELED_FROM_REPLAY_NOT_BROKER_RECONCILED",
    }


_RISK_FIELDS=(
    "annualized_net_return_pct",
    "annualized_volatility_pct",
    "sharpe_zero_cash_rate",
    "sortino_zero_cash_rate",
    "max_drawdown_pct",
    "calmar_zero_cash_rate",
    "worst_5pct_session_cvar_pct",
    "mean_exposure_pct",
    "modelled_fees_in_fold_inr",
    "gross_turnover_in_fold_inr",
    "tracking_error_annualized_pct",
    "information_ratio_vs_nifty500_tri",
    "beta_to_nifty500_tri",
    "annualized_regression_alpha_zero_cash_rate_pct",
)


def _risk_fields(source):
    if not isinstance(source,dict) or source.get("status") not in (
            "AFTER_MODELED_FEES_PAPER_RISK_METRICS_NOT_CERTIFIED",
            "MISSING_ORIGINAL_PAPER_SESSIONS"):
        raise HistoricalDashboardError("INVALID_RISK_METRIC_ORIGINAL_SOURCE")
    count=source.get("sessions")
    if type(count) is not int or not 0<=count<=100000:
        raise HistoricalDashboardError("INVALID_RISK_METRIC_SESSION_COUNT")
    result={name:_number(source.get(name)) for name in _RISK_FIELDS}
    cycles=source.get("completed_flat_to_flat_cycles_in_fold")
    if cycles is not None and (type(cycles) is not int or cycles<0):
        raise HistoricalDashboardError("NONCANONICAL_FLAT_TO_FLAT_CYCLE_SAMPLE")
    result.update({
        "sessions":count,
        "completed_flat_to_flat_cycles_in_fold":cycles,
        "benchmark_usable":source.get("nifty500_tri_benchmark_usable") is True,
        "costs_are_not_original_broker_contract_notes":True,
    })
    return result


def _risk_comparison(source):
    if not isinstance(source,dict) or set(source)!={
            "baseline","gemini","gemini_minus_baseline",
            "shared_nifty500_tri_sessions",
            "same_paper_cost_and_slippage_scenario",
            "outperformance_independently_certified"}:
        raise HistoricalDashboardError("UNVERIFIED_OR_INCOMPLETE_PAIRED_RISK_COMPARISON")
    if (source["same_paper_cost_and_slippage_scenario"] is not True or
            source["outperformance_independently_certified"] is not False):
        raise HistoricalDashboardError("UNTRUSTED_RISK_COMPARISON_CERTIFICATION")
    baseline=_risk_fields(source["baseline"])
    gemini=_risk_fields(source["gemini"])
    if baseline["sessions"]!=gemini["sessions"]:
        raise HistoricalDashboardError("UNPAIRED_RISK_ADJUSTED_SAMPLE_DATES")
    delta=source["gemini_minus_baseline"]
    if not isinstance(delta,dict):
        raise HistoricalDashboardError("INVALID_RISK_DELTA_SOURCE")
    clean={}
    for name,value in delta.items():
        if name not in _RISK_FIELDS:
            raise HistoricalDashboardError("UNTRUSTED_RISK_DELTA_FIELD")
        number=_number(value)
        old=baseline[name];new=gemini[name]
        if ((old is None or new is None) and number is not None or
                old is not None and new is not None and
                (number is None or abs(number-(new-old))>.00001)):
            raise HistoricalDashboardError("RISK_DELTA_NOT_DERIVED_FROM_PAIRED_SOURCE")
        clean[name]=number
    return {
        "baseline":baseline,
        "gemini":gemini,
        "gemini_minus_baseline":clean,
        "shared_nifty500_tri_sessions":(
            source["shared_nifty500_tri_sessions"] is True),
        "risk_adjusted_paper_metrics_not_certified":True,
    }


def _project(doc):
    if (not isinstance(doc,dict) or doc.get("schema")!=1 or
            doc.get("mode")!="PAPER_ONLY" or
            set(doc.get("horizons",{}))!=set(HORIZONS) or
            not isinstance(doc.get("gate_status"),dict) or
            not isinstance(doc.get("acceptance_blockers"),list) or
            not isinstance(doc.get("reference_statistical_policy"),dict) or
            doc["reference_statistical_policy"].get("id")!=
            "GEMINI_PAPER_PAIRED_OOS_CONSERVATIVE_V1" or
            not isinstance(doc.get("original_source_research_sha256"),str) or
            not HEX64.fullmatch(doc["original_source_research_sha256"])):
        raise HistoricalDashboardError("UNKNOWN_OR_UNAUDITED_HISTORICAL_REPORT_SCHEMA")
    source=doc.get("source_audit_identity_sha256")
    if not isinstance(source,str) or not HEX64.fullmatch(source):
        raise HistoricalDashboardError("UNVERIFIABLE_HISTORICAL_SOURCE_HASH")
    historical_regime=doc.get("strategy_specific_regime_evidence")
    regimes=(historical_regime.get("by_horizon",{})
             if isinstance(historical_regime,dict) else {})
    outcome={}
    for h in HORIZONS:
        periods=doc["horizons"][h]
        if not isinstance(periods,dict) or len(periods)!=2:
            raise HistoricalDashboardError("REQUIRED_LOCKED_VALIDATION_FOLDS_MISSING")
        outcome[h]={"periods":{}}
        for name, period in periods.items():
            if (not isinstance(period,dict) or
                    not isinstance(period.get("scenarios"),dict) or
                    set(period["scenarios"])!={"0","15","30","50"}):
                raise HistoricalDashboardError("FOUR_FEE_SLIPPAGE_STRESSES_REQUIRED")
            paired=period["scenarios"]["0"].get("paired_bootstrap")
            if not isinstance(paired,dict):
                raise HistoricalDashboardError("MISSING_PAIRED_OOS_STATISTICS")
            outcome[h]["periods"][name]={
                "base":_select(period["scenarios"]["0"]),
                "stress30":_select(period["scenarios"]["30"]),
                "risk_adjusted":_risk_comparison(
                    period["scenarios"]["0"]["risk_adjusted"])
                    if "risk_adjusted" in period["scenarios"]["0"] else None,
                "risk_adjusted_30bps":_risk_comparison(
                    period["scenarios"]["30"]["risk_adjusted"])
                    if "risk_adjusted" in period["scenarios"]["30"] else None,
                "simultaneous_lower_daily_pct_points":_number(
                    paired.get("simultaneous_lower_daily_pct_points")),
                "simultaneous_upper_daily_pct_points":_number(
                    paired.get("simultaneous_upper_daily_pct_points")),
                "statistical_reference_rule_passed":(
                    period.get("statistics_meet_conservative_reference_rule")
                    is True),
                "full_window_source_coverage":(
                    period.get("period_source_coverage_verified") is True),
            }
        regime=regimes.get(h,{}) if isinstance(regimes,dict) else {}
        outcome[h]["benchmark_and_regime"]={
            "baseline":_clean_regime(regime.get("baseline")),
            "gemini":_clean_regime(regime.get("gemini")),
        }
    # There is no live approval, even if someone modifies this JSON and
    # writes status=PASSED. Full certification requires re-opening original
    # sources and independent signed account-notes outside this UI.
    return {
        "status":"HISTORICAL_MODELED_RESULTS_AVAILABLE_UNCERTIFIED",
        "reason":"After-modeled-cost matched historical paper scenarios; signed source, actual broker notes and statistical acceptance require independent review",
        "paper_only":True,
        "outperformance_certified":False,
        "reconciliation_status":"MODEL_NOT_ACCOUNT_NOTE_RECONCILED",
        "by_horizon":outcome,
        "source_archive_identity":source,
        "reference_statistical_policy_id":doc[
            "reference_statistical_policy"]["id"],
        "uncertified_acceptance_blockers":[
            str(x)[:120] for x in doc["acceptance_blockers"][:30]],
    }


def latest_historical_review(path=None):
    configured=path if path is not None else os.environ.get(PATH_ENV,"")
    if not configured:
        return _empty("NO_HISTORICAL_STUDY",
                      "Configure an independently reviewed after-cost study output")
    file=Path(configured).expanduser()
    if not file.is_absolute():
        return _empty("SOURCE_UNAVAILABLE","Historical report path is not absolute")
    try:
        if (file.suffix!=".json" or
                any(p.is_symlink() for p in (file,*file.parents)) or
                not file.is_file() or
                not 0<file.stat().st_size<=MAX_BYTES):
            raise HistoricalDashboardError("UNSAFE_OR_OVERSIZE_LOCAL_STUDY")
        raw=file.read_bytes()
        doc=json.loads(raw,parse_constant=lambda x:(
            _ for _ in ()).throw(HistoricalDashboardError(
                "NONFINITE_REPORT_LITERAL")))
        return _project(doc)
    except (OSError,ValueError,TypeError,KeyError,AttributeError,
            ArithmeticError,IndexError):
        return _empty("SOURCE_UNAVAILABLE",
                      "Historical report is not a valid, fully linked private audit output")
