"""Point 7: independent after-modeled-cost OOS and statistical comparison.

No simulated orders are created here. Every number is rebuilt from the
chronological source-matched Stage 5 paper tape. This analyzer never marks
modelled 2026 fees or a signed-but-unauthenticated publisher record as an
independently verified historic trading edge.
"""
from __future__ import annotations

from datetime import date
from hashlib import sha256
import math
import random
import statistics

HORIZONS = ("intraday", "swing", "positional")
STRESS = ("0", "15", "30", "50")
PERIODS = {
    "intraday": (("VALIDATION_2024","2024-01-01","2024-12-31"),
                 ("LOCKED_2025_2026","2025-01-01","2026-11-14")),
    "swing": (("OOS_2016_2020","2016-01-01","2020-12-31"),
              ("LOCKED_2021_2026","2021-01-01","2026-11-14")),
    "positional": (("OOS_2016_2020","2016-01-01","2020-12-31"),
                   ("LOCKED_2021_2026","2021-01-01","2026-11-14")),
}
POLICY = {
    "id": "GEMINI_PAPER_PAIRED_OOS_CONSERVATIVE_V1",
    "familywise_alpha": 0.05,
    "num_independent_hypotheses": 6,
    "paired_block_trading_days": 10,
    "bootstrap_replicates": 1200,
    "min_paired_sessions": 60,
    "require_net_after_actual_fee_component_verification": True,
    "require_positive_lower_simultaneous_ci": True,
    "require_positive_net_return_under_30bps_each_side": True,
    "require_nonnegative_sharpe_improvement": True,
    "require_positive_index_tri_excess": True,
    "require_locked_holdout_completeness": True,
}


class HistoricalAcceptanceError(ValueError):
    pass


def fail(code):
    raise HistoricalAcceptanceError(code)


def _finite(x):
    if isinstance(x,bool) or not isinstance(x,(int,float)) or (
            not math.isfinite(x)):
        fail("NONFINITE_OR_NONNUMERIC_RETURN_SERIES")
    return float(x)


def _aligned(a,b):
    if not isinstance(a,list) or not isinstance(b,list) or len(a)!=len(b):
        fail("BASELINE_GEMINI_OBSERVATION_DATES_UNMATCHED")
    for x,y in zip(a,b):
        if x.get("date") != y.get("date"):
            fail("BASELINE_GEMINI_OBSERVATION_DATES_UNMATCHED")
        if (_finite(x["nifty500_tri"]) != _finite(y["nifty500_tri"]) or
                _finite(x["equity_inr"]) <= 0 or
                _finite(y["equity_inr"]) <= 0 or
                _finite(x["nifty500_tri"]) <= 0):
            fail("UNPAIRED_OR_UNREPRODUCIBLE_NIFTY500_PAPER_EQUITY")
    return a,b


def _returns(rows, initial):
    previous = _finite(initial)
    if previous <= 0:
        fail("NO_ORIGINAL_SHARED_CAPITAL_ALLOCATION")
    result = []
    for p in rows:
        current=_finite(p["equity_inr"])
        if current<=0:
            fail("NONPOSITIVE_PAPER_EQUITY")
        result.append(current/previous-1.0)
        previous=current
    return result


def _drawdown(rows, initial):
    peak=_finite(initial)
    worst=0.
    for row in rows:
        value=_finite(row["equity_inr"])
        peak=max(value,peak)
        worst=max(worst,(peak-value)/peak)
    return round(worst*100,5)


def _sharpe(values):
    if len(values)<2:
        return None
    std=statistics.pstdev(values)
    return round(statistics.mean(values)/std*math.sqrt(252),5) if std>1e-12 else None


def _paired_block_bootstrap(baseline, candidate, *, seed, trials=1200,
                            block=10, family_alpha=.05/6):
    """Re-sample same chronological paired blocks, preserving local correlation.

    The result is a bootstrap confidence interval on *mean daily return
    difference*, not a promise of next-period performance. A simultaneously
    adjusted lower bound protects against cherry-picking six horizons/folds.
    """
    n=len(candidate)
    if n!=len(baseline) or n<60:
        return {"status":"INSUFFICIENT_PAIRED_DAILY_SESSIONS",
                "paired_sessions":n}
    paired=[_finite(c)-_finite(b) for b,c in zip(baseline,candidate)]
    rng=random.Random(seed)
    samples=[]
    for _ in range(trials):
        take=[]
        while len(take)<n:
            ix=rng.randrange(n)
            take.extend(paired[(ix+k)%n] for k in range(min(block,n-len(take))))
        samples.append(statistics.mean(take))
    samples.sort()
    # Bonferroni simultaneous two-sided bound across six independent
    # OOS family tests. This is deliberately more conservative than an
    # unadjusted confidence interval.
    lower_ix=max(0,int((family_alpha/2)*trials)-1)
    upper_ix=min(trials-1,int((1-family_alpha/2)*trials))
    return {
        "status":"PAIRED_CIRCULAR_BLOCK_BOOTSTRAP_COMPUTED",
        "paired_sessions":n,
        "mean_excess_daily_return_pct_points":round(
            statistics.mean(paired)*100,7),
        "familywise_adjusted_alpha":family_alpha,
        "simultaneous_lower_daily_pct_points":round(samples[lower_ix]*100,7),
        "simultaneous_upper_daily_pct_points":round(samples[upper_ix]*100,7),
        "bootstrap_replicates":trials,
        "block_sessions":block,
        "selection_inference": "PRE_REGISTERED_UNADJUSTED_STOCK_SELECTION_NOT_PROVED",
    }


def _window(stress, profile, h, low, high):
    try:
        return [p for p in stress[profile]["per_horizon"][h]["points"]
                if low<=p["date"]<=high]
    except (KeyError,TypeError) as exc:
        raise HistoricalAcceptanceError(
            "SLEEVE_METRICS_NOT_BUILT_FROM_SHARED_CAPITAL_REPLAY") from exc


def assess(research, *, independent_fee_tariffs_verified=False,
           issuer_authenticity_verified=False,
           independent_policy_preregistration_verified=False):
    """Return unambiguous descriptive statistics and *gated* acceptance.

    The three external verification booleans are an explicit, independent
    caller contract. The default is ALWAYS False. No HTML/dashboard report
    may set them from self-described source fields; verify external signed
    certificates, original fees and preregistration before calling True.
    """
    if (not isinstance(research,dict) or research.get("mode")!="PAPER_ONLY"
            or not isinstance(research.get("source_audit"),dict)):
        fail("ORIGINAL_PAPER_SIGNED_SOURCE_RESEARCH_REQUIRED")
    comp=research.get("baseline_vs_gemini_fill_comparison")
    if (not isinstance(comp,dict) or
            comp.get("status")!="REPLAYED_PAPER_ACTIONS_NOT_STRATEGY_EDGE_VALIDATED" or
            not isinstance(comp.get("scenario_results"),dict) or
            set(comp["scenario_results"])!=set(STRESS)):
        fail("ALL_SAME_COST_STRESS_SCENARIOS_MUST_BE_PRESENT")
    gate = {
        "trusted_manifest_signature": (
            research["source_audit"].get("status") ==
            "EXTERNAL_REVIEWER_SIGNATURE_AND_SOURCE_BYTES_VERIFIED"),
        "source_to_replay_values": (
            (research.get("tape_to_source_cross_checks") or {}).get("status") ==
            "PAPER_TAPE_VALUES_MATCH_TRUSTED_SIGNED_HISTORICAL_FILES"),
        "source_coverage": (
            (research.get("historical_source_coverage") or {}).get("status") ==
            "SIGNED_ARCHIVE_COVERAGE_STRUCTURALLY_COMPLETE"),
        "shared_capital_original_events": (
            (research.get("independent_shared_capital_audit") or {})
            .get("fully_reconstructed") is True),
        "independent_sell_decisions": (
            (research.get("independent_sell_causality") or {}).get(
                "status") == "ALL_SELL_DECISION_CHAINS_RECONSTRUCTED"),
        "all_independent_buy_entry_gates": False,
        "signed_effective_dated_broker_tariff_source": (
            comp.get("fee_tariff_scenario") ==
            "SIGNED_DATE_SPECIFIC_TARIFF_MODEL_NOT_CONTRACT_NOTE_RECONCILED"),
        "actual_date_specific_broker_costs": (
            independent_fee_tariffs_verified is True and
            comp.get("fee_tariff_scenario") ==
            "SIGNED_DATE_SPECIFIC_TARIFF_MODEL_NOT_CONTRACT_NOTE_RECONCILED"),
        "issuer_authenticity_outside_reviewer_hashes": (
            issuer_authenticity_verified is True),
        "statistical_plan_registered_before_holdout": (
            independent_policy_preregistration_verified is True),
    }
    buy=research.get("independently_matched_archived_buy_fills")
    if isinstance(buy,dict):
        approved="SOURCE_SIGNAL_LEVEL1_AND_SIGNED_ENTRY_GATES_MATCHED"
        matched=buy.get("matched_source_signals")
        missing=buy.get("not_fully_independent_entry_proof")
        gate["all_independent_buy_entry_gates"]=bool(
            isinstance(matched,list) and matched and
            isinstance(missing,list) and not missing and
            all(row.get("status")==approved for row in matched))
    base=comp["scenario_results"]["0"]
    if not isinstance(base,dict) or set(base)!={"baseline","gemini"}:
        fail("BOTH_SEPARATE_PAPER_ACCOUNTS_REQUIRED")
    summaries={}
    statistical_pass=True
    for h in HORIZONS:
        detail={}
        for period,low,high in PERIODS[h]:
            scenarios={}
            for stress_key in STRESS:
                profiles=comp["scenario_results"][stress_key]
                if set(profiles)!={"baseline","gemini"}:
                    fail("MISSING_INDEPENDENT_BASELINE_GEMINI_PAIR")
                left=_window(profiles,"baseline",h,low,high)
                right=_window(profiles,"gemini",h,low,high)
                _aligned(left,right)
                alloc_l=_finite(profiles["baseline"]["per_horizon"][h]["capital_inr"])
                alloc_r=_finite(profiles["gemini"]["per_horizon"][h]["capital_inr"])
                if alloc_l!=alloc_r:
                    fail("UNEQUAL_PAIRED_PROFILE_SLEEVE_CAPITAL")
                # Subperiod return uses the previous known session's marked
                # equity. Never treat the subperiod's first day's close as
                # initial capital, which would silently drop its P&L.
                def prior(profile):
                    all_rows=profiles[profile]["per_horizon"][h]["points"]
                    preceding=[p for p in all_rows if p["date"]<low]
                    return (_finite(preceding[-1]["equity_inr"])
                            if preceding else alloc_l)
                b_init=prior("baseline")
                g_init=prior("gemini")
                b_returns=_returns(left,b_init)
                g_returns=_returns(right,g_init)
                b_net=(left[-1]["equity_inr"]/b_init-1)*100 if left else None
                g_net=(right[-1]["equity_inr"]/g_init-1)*100 if right else None
                # A partition's benchmark must start from the actual
                # *preceding completed* index TRI; using the partition's
                # first close silently drops day-one benchmark returns.
                all_benchmark=profiles["gemini"]["per_horizon"][h]["points"]
                previous_index=next(
                    (i-1 for i,p in enumerate(all_benchmark)
                     if p["date"]>=low),None)
                tri_prior=(all_benchmark[previous_index]["nifty500_tri"]
                           if previous_index is not None and
                           previous_index>=0 else None)
                benchmark=((right[-1]["nifty500_tri"]/tri_prior-1)*100
                           if right and tri_prior is not None else None)
                confidence=_paired_block_bootstrap(
                    b_returns,g_returns,seed=int(sha256((
                        str(comp["source_sha256"])+":"+h+":"+period+":"+
                        stress_key).encode()).hexdigest()[:16],16))
                from .gemini_risk_adjusted_comparison import fold_risk
                risk_adjusted=fold_risk(
                    profiles,h,low,high)
                scenarios[stress_key]={
                    "risk_adjusted":risk_adjusted,
                    "status":"AFTER_MODELED_COSTS_NOT_ACCOUNT_NOTE_VERIFIED",
                    "session_count":len(left),
                    "first_session":left[0]["date"] if left else None,
                    "last_session":left[-1]["date"] if left else None,
                    "baseline_net_return_pct":round(b_net,5)
                        if b_net is not None else None,
                    "gemini_net_return_pct":round(g_net,5)
                        if g_net is not None else None,
                    "gemini_minus_baseline_pct_points":round(g_net-b_net,5)
                        if g_net is not None else None,
                    "nifty500_tri_return_pct":round(benchmark,5)
                        if benchmark is not None else None,
                    "gemini_excess_vs_tri_pct_points":round(g_net-benchmark,5)
                        if g_net is not None and benchmark is not None else None,
                    "baseline_sharpe_0_cash_rate":_sharpe(b_returns),
                    "gemini_sharpe_0_cash_rate":_sharpe(g_returns),
                    "baseline_max_drawdown_pct":_drawdown(left,b_init),
                    "gemini_max_drawdown_pct":_drawdown(right,g_init),
                    "paired_bootstrap":confidence,
                }
            standard=scenarios["0"]
            conservative=scenarios["30"]
            passed=bool(
                standard["gemini_net_return_pct"] is not None and
                standard["gemini_net_return_pct"]>0 and
                standard["gemini_excess_vs_tri_pct_points"] is not None and
                standard["gemini_excess_vs_tri_pct_points"]>0 and
                standard["gemini_sharpe_0_cash_rate"] is not None and
                standard["baseline_sharpe_0_cash_rate"] is not None and
                standard["gemini_sharpe_0_cash_rate"] >=
                standard["baseline_sharpe_0_cash_rate"] and
                conservative["gemini_net_return_pct"] is not None and
                conservative["gemini_net_return_pct"]>0 and
                standard["paired_bootstrap"].get(
                    "simultaneous_lower_daily_pct_points",float("-inf"))>0)
            partition={
                "VALIDATION_2024":"INTRADAY_VALIDATION_2024",
                "LOCKED_2025_2026":"INTRADAY_LOCKED_2025_2026",
                "OOS_2016_2020":"OOS_2016_2020",
                "LOCKED_2021_2026":"LOCKED_2021_2026",
            }[period]
            structural=all(
                base[profile]["chronological_partitions"]
                    [partition]["structurally_covered_against_supplied_calendar"]
                is True for profile in ("baseline","gemini"))
            if not structural or len(_window(base,"gemini",h,low,high))<60:
                passed=False
            statistical_pass &= passed
            detail[period]={
                "statistics_meet_conservative_reference_rule":passed,
                "period_source_coverage_verified": bool(
                    structural and gate["source_coverage"] and
                    gate["source_to_replay_values"]),
                "scenarios":scenarios,
            }
        summaries[h]=detail
    blocked=[name for name,passed in gate.items() if not passed]
    # Statistical passing cannot override missing original evidence, exact
    # historical fee schedules or date-exhaustive locked validation.
    if not statistical_pass:
        blocked.append("CONSERVATIVE_OOS_STATISTICAL_CRITERIA_NOT_MET")
    if not gate["signed_effective_dated_broker_tariff_source"]:
        blocked.append("RETROSPECTIVE_2026_FEES_NOT_HISTORICAL_ACCOUNT_CHARGES")
    return {
        "schema":1, "mode":"PAPER_ONLY",
        "status":("EVIDENCE_AND_STATISTICS_GATES_PASSED"
                  if not blocked else
                  "HISTORICAL_NET_EDGE_NOT_INDEPENDENTLY_CERTIFIED"),
        "reference_statistical_policy":POLICY,
        "source_sha256":comp["source_sha256"],
        "source_audit_identity_sha256":research["source_audit"].get(
            "archive_identity_sha256"),
        "gate_status":gate,
        "acceptance_blockers":blocked,
        "horizons":summaries,
        "issuer_review_and_date_specific_fees_not_inferred":True,
        "modelled_returns_are_not_certified_live_profit":True,
        "no_broker_or_market_network_action":True,
    }


def main(argv=None):
    """Regenerate the compact deterministic after-cost audit, never overwrite."""
    import argparse
    import json
    import os
    from pathlib import Path
    from .gemini_point3_provenance import digest

    cli=argparse.ArgumentParser(
        description="Read-only verified-input paper OOS statistics; no alpha claim")
    cli.add_argument("--signed-source-research",required=True)
    cli.add_argument("--output",required=True)
    cli.add_argument("--independent-review-certificate",
                     help="Original external reviewer-signed fee/source/OOS certificate")
    cli.add_argument("--independent-trust-store",
                     help="Previously trusted Ed25519 keys outside the certificate directory")
    args=cli.parse_args(argv)
    source=Path(args.signed_source_research).expanduser().absolute()
    target=Path(args.output).expanduser().absolute()
    if (source==target or target.exists() or target.is_symlink() or
            not source.is_file() or source.is_symlink() or
            any(p.is_symlink() for p in (*source.parents,*target.parents)) or
            source.stat().st_size > 160*1024*1024):
        fail("REFUSE_MISSING_OR_UNSAFE_OR_REWRITTEN_RESEARCH")
    research=json.loads(source.read_text(encoding="utf8"))
    # First independently recompute the original, unsigned-default
    # comparison. A signed endorsement cannot rewrite these source numbers.
    baseline=assess(research)
    original=research.get("independent_net_profitability")
    if original is not None and digest(original)!=digest(baseline):
        fail("EARLIER_SOURCE_RESEARCH_COMPARISON_DISAGREES_WITH_RECOMPUTATION")
    if bool(args.independent_review_certificate) != bool(args.independent_trust_store):
        fail("INDEPENDENT_CERTIFICATE_REQUIRES_EXTERNAL_TRUST_STORE")
    answer=baseline
    if args.independent_review_certificate:
        from .gemini_historical_independent_study_review import (
            verified_independent_study)
        approved=verified_independent_study(
            research,args.independent_review_certificate,
            args.independent_trust_store)
        answer=assess(
            research,
            independent_fee_tariffs_verified=approved[
                "independent_fee_tariffs_verified"],
            issuer_authenticity_verified=approved[
                "issuer_authenticity_verified"],
            independent_policy_preregistration_verified=approved[
                "independent_policy_preregistration_verified"])
        answer["external_independent_reviewer_signature"]={
            "reviewer":approved["reviewer"],
            "signed_certificate_sha256":approved["certificate_sha256"],
            "reviewer_not_broker_or_exchange":True,
        }
    # Limited summary, no raw customer notes or original quote book.
    answer["strategy_specific_regime_evidence"]=research.get(
        "strategy_specific_regime_evidence")
    answer["original_source_research_sha256"]=digest(research)
    fd=os.open(target,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
    with os.fdopen(fd,"w",encoding="utf8") as writer:
        json.dump(answer,writer,sort_keys=True,indent=2,allow_nan=False)
        writer.write("\n")
    print(json.dumps({
        "status":answer["status"],
        "source_research_sha256":answer["original_source_research_sha256"],
        "output":str(target),
        "independently_certified":not bool(answer["acceptance_blockers"]),
    },sort_keys=True))
    return 0


if __name__=="__main__":
    raise SystemExit(main())
