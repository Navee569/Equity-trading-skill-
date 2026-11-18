"""Point 13: same-fold, matched-session risk-adjusted baseline/Gemini study.

All values originate in signed-source-linked, modeled-cost Stage5 paper
mark paths. No real brokerage fills or account-charge certification is
deduced from a numerical Sharpe, Sortino, Calmar or information ratio.
"""
from __future__ import annotations

from statistics import mean,pstdev
from math import sqrt,ceil,isfinite

TRADING_DAYS=252


class RiskComparisonError(ValueError):
    pass


def numeric(value):
    if type(value) not in (int,float) or not isfinite(value):
        raise RiskComparisonError("NONFINITE_STATISTICAL_OBSERVATION")
    return float(value)


def metric(value):
    if value is None:
        return None
    x=numeric(value)
    return round(x,6)


def annualized(returns):
    if len(returns)<2:
        return None
    compound=1.
    for r in returns:
        compound*=1+r
    if compound<=0:
        return None
    return (compound**(TRADING_DAYS/len(returns))-1)*100


def risk_summary(rows, equity_before, *, bench_returns=None,
                 benchmark_preceding_source_complete=False):
    """Use the previous session's equity as the opening fold baseline.

    Zero return volatility is undefined Sharpe, not arbitrarily perfect
    strategy quality. A benchmark's original prior session must be present
    before computing beta, alpha or information ratio.
    """
    equity=numeric(equity_before)
    if equity<=0:
        raise RiskComparisonError("MISSING_POSITIVE_ORIGINAL_PAPER_CAPITAL")
    returns=[]
    peak=equity
    max_dd=0.
    for row in rows:
        if not isinstance(row,dict):
            raise RiskComparisonError("MALFORMED_NET_PAPER_MARK_PATH")
        last=numeric(row["equity_inr"])
        if last<=0:
            raise RiskComparisonError("NONPOSITIVE_ORIGINAL_PAPER_EQUITY")
        returns.append(last/equity-1)
        equity=last
        peak=max(peak,last)
        max_dd=max(max_dd,(peak-last)/peak)
    n=len(returns)
    if not n:
        return {
            "status":"MISSING_ORIGINAL_PAPER_SESSIONS",
            "sessions":0,
        }
    annual=annualized(returns)
    vol=pstdev(returns) if n>1 else 0.
    down=sqrt(sum(min(0.,r)**2 for r in returns)/n)
    downside_mean=(mean(returns)/down*sqrt(TRADING_DAYS)
                   if n>=2 and down>1e-12 else None)
    sharpe=(mean(returns)/vol*sqrt(TRADING_DAYS)
            if n>=2 and vol>1e-12 else None)
    loss_tail=sorted(returns)[:max(1,ceil(.05*n))]
    cvar=mean(loss_tail)*100
    calmar=(annual/(max_dd*100) if annual is not None and
            max_dd>1e-12 else None)
    exposure=[numeric(row["exposure_pct"]) for row in rows
              if "exposure_pct" in row]
    exposure_complete=len(exposure)==len(rows)
    for x in exposure:
        if x < 0 or x > 100:
            raise RiskComparisonError("INVALID_HISTORICAL_SLEEVE_EXPOSURE")
    last=rows[-1]
    before_fees=rows[0].get("_previous_fees_cumulative_inr",0)
    before_turn=rows[0].get("_previous_turnover_cumulative_inr",0)
    before_closes=rows[0].get("_previous_completed_cycles_cumulative",0)
    fees=turnover=closed=None
    if "modeled_fees_cumulative_inr" in last:
        current=numeric(last["modeled_fees_cumulative_inr"])
        if current<numeric(before_fees):
            raise RiskComparisonError("NEGATIVE_CUMULATIVE_FEE_DELTA")
        fees=round(current-numeric(before_fees),2)
    if "gross_turnover_cumulative_inr" in last:
        current=numeric(last["gross_turnover_cumulative_inr"])
        if current<numeric(before_turn):
            raise RiskComparisonError("NEGATIVE_CUMULATIVE_TURNOVER_DELTA")
        turnover=round(current-numeric(before_turn),2)
    if "completed_cycles_cumulative" in last:
        current=last["completed_cycles_cumulative"]
        if type(current) is not int or current<int(before_closes):
            raise RiskComparisonError("NEGATIVE_COMPLETED_CYCLE_DELTA")
        closed=current-int(before_closes)
    beta=alpha=information=tracking=None
    if (benchmark_preceding_source_complete and bench_returns is not None):
        if len(bench_returns)!=n:
            raise RiskComparisonError("NIFTY500_TRI_INTERVAL_NOT_ALIGNED")
        bench=[numeric(r) for r in bench_returns]
        excess=[a-b for a,b in zip(returns,bench)]
        if n>1:
            te=pstdev(excess)
            tracking=te*sqrt(TRADING_DAYS)*100
            information=(mean(excess)/te*sqrt(TRADING_DAYS)
                         if te>1e-12 else None)
            v=pstdev(bench)
            if v>1e-12:
                bm=mean(bench)
                cov=mean([(r-mean(returns))*(b-bm)
                          for r,b in zip(returns,bench)])
                beta=cov/(v*v)
                alpha=(mean(returns)-beta*bm)*TRADING_DAYS*100
    return {
        "status":"AFTER_MODELED_FEES_PAPER_RISK_METRICS_NOT_CERTIFIED",
        "sessions":n,
        "annualized_net_return_pct":metric(annual),
        "annualized_volatility_pct":metric(vol*sqrt(TRADING_DAYS)*100),
        "sharpe_zero_cash_rate":metric(sharpe),
        "sortino_zero_cash_rate":metric(downside_mean),
        "max_drawdown_pct":metric(max_dd*100),
        "calmar_zero_cash_rate":metric(calmar),
        "worst_5pct_session_cvar_pct":metric(cvar),
        "mean_exposure_pct":metric(mean(exposure)) if exposure_complete else None,
        "exposure_history_complete":exposure_complete,
        "modelled_fees_in_fold_inr":fees,
        "gross_turnover_in_fold_inr":turnover,
        "completed_flat_to_flat_cycles_in_fold":closed,
        "nifty500_tri_benchmark_usable":bool(
            benchmark_preceding_source_complete),
        "tracking_error_annualized_pct":metric(tracking),
        "information_ratio_vs_nifty500_tri":metric(information),
        "beta_to_nifty500_tri":metric(beta),
        "annualized_regression_alpha_zero_cash_rate_pct":metric(alpha),
        "fee_and_benchmark_source_independent_certificate_not_inferred":True,
    }


def fold_risk(profiles,horizon,from_date,to_date):
    if horizon not in ("intraday","swing","positional"):
        raise RiskComparisonError("INVALID_PAIRED_HORIZON")
    refs={}
    for profile in ("baseline","gemini"):
        if profile not in profiles:
            raise RiskComparisonError("INCOMPLETE_BASELINE_GEMINI_PAIR")
        try:
            raw=profiles[profile]["per_horizon"][horizon]["points"]
            original=profiles[profile]["per_horizon"][horizon]["capital_inr"]
        except (TypeError,KeyError) as exc:
            raise RiskComparisonError("ORIGINAL_SLEEVE_SERIES_REQUIRED") from exc
        if not isinstance(raw,list) or not raw:
            raise RiskComparisonError("NO_ORIGINAL_HISTORICAL_PRICE_SERIES")
        previous=None
        rows=[]
        last_date=""
        tri_prev=[]
        for row in raw:
            if not isinstance(row,dict):
                raise RiskComparisonError("MALFORMED_PAPER_ORIGINAL_SERIES")
            date=row.get("date")
            if not isinstance(date,str) or date<=last_date:
                raise RiskComparisonError("NONCHRONOLOGICAL_NET_PAPER_SERIES")
            last_date=date
            if from_date<=date<=to_date:
                recorded=dict(row)
                recorded["_previous_fees_cumulative_inr"]=(
                    previous.get("modeled_fees_cumulative_inr",0) if previous
                    else 0)
                recorded["_previous_turnover_cumulative_inr"]=(
                    previous.get("gross_turnover_cumulative_inr",0)
                    if previous else 0)
                recorded["_previous_completed_cycles_cumulative"]=(
                    previous.get("completed_cycles_cumulative",0)
                    if previous else 0)
                rows.append(recorded)
                old_tri=(previous.get("nifty500_tri")
                         if previous is not None else None)
                current=numeric(row["nifty500_tri"])
                tri_prev.append(
                    current/numeric(old_tri)-1
                    if old_tri is not None and numeric(old_tri)>0 else None)
            previous=row
        # Compute fold start equity from the actual prior saved mark.
        preceding=[r for r in raw if r["date"]<from_date]
        initial=numeric(preceding[-1]["equity_inr"]) if preceding else numeric(original)
        complete=bool(rows and all(x is not None for x in tri_prev))
        refs[profile]={
            "rows":rows,
            "open_equity":initial,
            "tri_returns":tri_prev if complete else None,
            "tri_complete":complete,
        }
    b=refs["baseline"];g=refs["gemini"]
    if (len(b["rows"])!=len(g["rows"]) or
            [r["date"] for r in b["rows"]]!=
            [r["date"] for r in g["rows"]]):
        raise RiskComparisonError("BASELINE_GEMINI_PAIRED_OOS_DATES_DISAGREE")
    if b["tri_complete"]!=g["tri_complete"]:
        raise RiskComparisonError("PAIRED_NIFTY500_TRI_PROVENANCE_DISAGREES")
    if b["tri_complete"] and any(
            abs(x-y)>1e-10 for x,y in
            zip(b["tri_returns"],g["tri_returns"])):
        raise RiskComparisonError("BASELINE_GEMINI_BENCHMARK_NOT_IDENTICAL")
    b_metrics=risk_summary(
        b["rows"],b["open_equity"],
        bench_returns=b["tri_returns"],
        benchmark_preceding_source_complete=b["tri_complete"])
    g_metrics=risk_summary(
        g["rows"],g["open_equity"],
        bench_returns=g["tri_returns"],
        benchmark_preceding_source_complete=g["tri_complete"])
    diffs={}
    for field in ("annualized_net_return_pct","sharpe_zero_cash_rate",
                  "sortino_zero_cash_rate","calmar_zero_cash_rate",
                  "max_drawdown_pct","worst_5pct_session_cvar_pct",
                  "information_ratio_vs_nifty500_tri"):
        old=b_metrics.get(field);new=g_metrics.get(field)
        diffs[field]=(round(new-old,6) if old is not None and
                      new is not None else None)
    return {
        "baseline":b_metrics,"gemini":g_metrics,
        "gemini_minus_baseline":diffs,
        "shared_nifty500_tri_sessions":bool(
            b["tri_complete"] and g["tri_complete"]),
        "same_paper_cost_and_slippage_scenario":True,
        "outperformance_independently_certified":False,
    }
