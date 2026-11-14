"""Step 10: offline, reproducible, strictly non-live overnight historical replay.

Reuse the exact pinned Step 5/6 strategy adapters and Step 8 overnight
accounting/order simulator. A replay of retrospective bars is NEVER proof that
those bars, universe members or adjustment factors were known historically.
No networking, API keys, optimization, broker orders, or original-account writes.
"""
from __future__ import annotations

from datetime import date, datetime, time
from decimal import Decimal
import argparse
import hashlib
import json
import math
import statistics
import string
import sys
import tempfile
from pathlib import Path

from .core import IST
from . import swing_scan, positional_scan, overnight_paper
from .market_scanner import trading_day


class BacktestError(ValueError):
    pass


SCHEMA = 1
MIN_WARMUP = 260
MAX_SESSIONS = 1500
MAX_MEMBERS = 51  # Temporary official index rows can include a demerger entity.
MAX_HISTORY_SYMBOLS = 100  # Former and future members coexist in a PIT tape.
MAX_SYMBOLS = MAX_MEMBERS  # Preserve the previous public constant for callers.
STRATEGIES = ("swing", "positional")
PRICE_POLICIES = ("RAW_UNVERIFIED", "ADJUSTED_UNVERIFIED")
MEMBERSHIP_POLICIES = ("RETROSPECTIVE_STATIC", "OBSERVED_AS_OF")


def _canonical(value):
    try:
        return json.dumps(value,sort_keys=True,separators=(",",":"),
                          allow_nan=False).encode("utf-8")
    except (TypeError,ValueError,OverflowError) as exc:
        raise BacktestError("UNSERIALIZABLE_TAPE") from exc


def _date(value):
    if not isinstance(value,str):
        raise BacktestError("INVALID_SESSION_DATE")
    try:
        day=date.fromisoformat(value)
    except ValueError as exc:
        raise BacktestError("INVALID_SESSION_DATE") from exc
    if day.isoformat()!=value:
        raise BacktestError("NONCANONICAL_SESSION_DATE")
    return day


def _stamp(value):
    try:
        parsed=datetime.fromisoformat(value)
    except (ValueError,TypeError) as exc:
        raise BacktestError("INVALID_OBSERVATION_TIMESTAMP") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise BacktestError("NAIVE_OBSERVATION_TIMESTAMP")
    return parsed.astimezone(IST)


def _money(v):
    if isinstance(v,bool) or type(v) not in (float,int,Decimal) or not math.isfinite(float(v)):
        raise BacktestError("INVALID_BACKTEST_MONEY")
    return round(float(v),2)


class ReplayTape:
    """Immutable validated OHLCV replay; no provider claims or future accessor."""
    def __init__(self,record):
        required={"schema","market","price_policy","membership_policy",
                  "history","membership_events","source_description","captured_at"}
        if not isinstance(record,dict) or not required<=set(record) or (
                set(record)-required-{"special_sessions"}):
            raise BacktestError("INVALID_BACKTEST_TAPE_SCHEMA")
        if record["schema"]!=SCHEMA or record["market"]!="NSE_CASH_DELIVERY" or (
            record["price_policy"] not in PRICE_POLICIES or
            record["membership_policy"] not in MEMBERSHIP_POLICIES):
            raise BacktestError("UNSUPPORTED_BACKTEST_TAPE_POLICY")
        source=record["source_description"]
        if not isinstance(source,str) or not 4<=len(source)<=250 or (
            any(token in source.lower() for token in ("api_key","token=","password"))):
            raise BacktestError("INVALID_PUBLIC_SOURCE_LABEL")
        self.captured_at=_stamp(record["captured_at"])
        histories=record["history"]
        if not isinstance(histories,dict) or not 2<=len(histories)<=MAX_HISTORY_SYMBOLS+1 or (
            "^NSEI" not in histories):
            raise BacktestError("MISSING_NIFTY_OR_EQUITIES")
        self.history={}
        for ticker,rows in histories.items():
            if ticker!="^NSEI" and swing_scan._universe([ticker])!=[ticker]:
                raise BacktestError("NON_CANONICAL_EQUITY")
            if not isinstance(rows,list) or not MIN_WARMUP<=len(rows)<=MAX_SESSIONS:
                raise BacktestError("INVALID_OHLCV_COVERAGE")
            # Step 5 is the one shared canonical daily OHLCV validator.
            cutoff=_date(rows[-1].get("date")) if isinstance(rows[-1],dict) else None
            if cutoff is None:
                raise BacktestError("BAD_FINAL_BAR")
            frame=swing_scan._validated_rows(rows,cutoff,max_age=0,
                                             max_bars=MAX_SESSIONS)
            if frame.index[-1].date()>self.captured_at.date():
                raise BacktestError("HISTORY_CAPTURED_BEFORE_FUTURE_BAR")
            self.history[ticker]=tuple(
                dict(row) for row in rows)  # never mutate caller's bars
        self.sessions=tuple(_date(row["date"]) for row in self.history["^NSEI"])
        self.session_index={day:i for i,day in enumerate(self.sessions)}
        unusual={day for day in self.sessions if day.weekday()>=5 or (
            day.year==2026 and not trading_day(day)[0])}
        observations=record.get("special_sessions",[])
        if not isinstance(observations,list) or len(observations)>MAX_SESSIONS:
            raise BacktestError("INVALID_SPECIAL_SESSION_EVIDENCE")
        observed=set()
        for item in observations:
            if not isinstance(item,dict) or set(item)!={
                    "session","bhavcopy_sha256","index_sha256","source"}:
                raise BacktestError("INVALID_SPECIAL_SESSION_EVIDENCE")
            day=_date(item["session"])
            hashes=(item["bhavcopy_sha256"],item["index_sha256"])
            if day not in unusual or day in observed or any(
                    not isinstance(value,str) or len(value)!=64 or any(
                        char not in string.hexdigits for char in value) for value in hashes) or (
                    not isinstance(item["source"],str) or
                    not 4<=len(item["source"])<=250 or any(
                        token in item["source"].lower() for token in (
                            "api_key","token=","password"))):
                raise BacktestError("INVALID_SPECIAL_SESSION_EVIDENCE")
            observed.add(day)
        if observed!=unusual:
            raise BacktestError("NON_NSE_TRADING_DAY_IN_INDEX_TAPE")
        self.membership=[]
        events=record["membership_events"]
        if not isinstance(events,list) or not 1<=len(events)<=MAX_SESSIONS:
            raise BacktestError("INVALID_MEMBERSHIP_TIMELINE")
        previous=None
        for event in events:
            if not isinstance(event,dict) or set(event)!={"effective_date","observed_at","members","source"}:
                raise BacktestError("INVALID_MEMBERSHIP_EVENT")
            observed=_stamp(event["observed_at"])
            effective=_date(event["effective_date"])
            if effective>self.captured_at.date() or observed>self.captured_at or (
                previous is not None and observed<=previous):
                raise BacktestError("INVALID_MEMBERSHIP_EVENT_CHRONOLOGY")
            names=event["members"]
            if not isinstance(names,list) or not 1<=len(names)<=MAX_MEMBERS or (
                names!=sorted(set(names))) or any(
                    ticker not in self.history or ticker=="^NSEI" for ticker in names):
                raise BacktestError("INVALID_MEMBERSHIP_NAMES")
            if not isinstance(event["source"],str) or len(event["source"])<4:
                raise BacktestError("MISSING_MEMBERSHIP_SOURCE")
            self.membership.append((observed,effective,tuple(names)))
            previous=observed
        self.digest=hashlib.sha256(_canonical(record)).hexdigest()
        self.price_policy=record["price_policy"]
        self.membership_policy=record["membership_policy"]
        self.source=source
        # Uncorroborated input can never mark corporate actions or PIT verified.
        self.audit_failures=["INDEPENDENT_CORPORATE_ACTION_AUDIT_NOT_AVAILABLE",
                             "INDEPENDENT_POINT_IN_TIME_PRICE_PROOF_NOT_AVAILABLE"]
        if any(day.year!=2026 for day in self.sessions):
            self.audit_failures.append("HISTORICAL_EXCHANGE_CALENDAR_NOT_INDEPENDENTLY_VERIFIED")
        if unusual:
            self.audit_failures.append("SPECIAL_SESSION_SOURCE_NOT_INDEPENDENTLY_VERIFIED")
        if self.membership_policy=="RETROSPECTIVE_STATIC":
            self.audit_failures.append("STATIC_MEMBERSHIP_SURVIVORSHIP_BIAS")
        else:
            self.audit_failures.append("MEMBERSHIP_SOURCE_NOT_INDEPENDENTLY_VERIFIED")

    def members_at(self,decision_day):
        boundary=datetime.combine(decision_day,time(18,0),IST)
        eligible=[names for observed,effective,names in self.membership
                  if observed<=boundary and effective<=decision_day]
        if eligible:
            return list(eligible[-1])
        if self.membership_policy=="RETROSPECTIVE_STATIC":
            # Permitted solely for clearly labelled biased exploration.
            return list(self.membership[-1][2])
        raise BacktestError("NO_MEMBERSHIP_KNOWN_AT_DECISION")

    def bars(self,ticker,day):
        if ticker not in self.history:
            raise BacktestError("UNKNOWN_RESEARCH_SYMBOL")
        requested=day.isoformat()
        rows=[dict(r) for r in self.history[ticker] if r["date"]<=requested]
        if not rows or rows[-1]["date"]!=requested:
            raise BacktestError("MISSING_COMPLETED_REPLAY_SESSION")
        return rows[-swing_scan.MAX_BARS:]


class OfflineFeed:
    """Adapt the same offline tape to Step 5/6 and Step 8 read-only interfaces."""
    def __init__(self,tape):
        self.tape=tape
        self.calls=[]
        self.current_session=None
    def set_session(self,day):
        if day not in self.tape.session_index:
            raise BacktestError("UNRECOGNIZED_REPLAY_SESSION")
        self.current_session=day
    def _check_cutoff(self,day):
        if not isinstance(day,date) or isinstance(day,datetime):
            raise BacktestError("REPLAY_REQUIRES_COMPLETED_SESSION")
        if self.current_session is not None and day>self.current_session:
            raise BacktestError("LOOKAHEAD_DAILY_SOURCE_REQUEST")
    def fetch_daily(self,ticker,end_day=None):
        self._check_cutoff(end_day)
        rows=self.tape.bars(ticker,end_day)[-70:]
        self.calls.append((ticker,end_day.isoformat()))
        # NSE is an *adapter interface enum*, NOT a claim of live NSE source.
        return {"provider":"NSE","source":"OFFLINE_UNVERIFIED_TAPE_NOT_NSE_FEED",
                "bars":rows,"orders_possible":False,"entry_ready":False}
    def history(self,ticker,day):
        self._check_cutoff(day)
        return self.tape.bars(ticker,day)


def _equity(root,strategy,day):
    path=overnight_paper._path(root,strategy)
    state=overnight_paper._load(path,strategy)
    cash=float(state["cash_inr"])
    holdings=state["positions"]
    if not holdings:
        return _money(cash),_money(cash)
    marks=state["last_marks"]
    exposure=0.0
    for item in holdings:
        mark=marks.get(item["ticker"])
        if not isinstance(mark,dict) or mark.get("as_of")!=day.isoformat():
            raise BacktestError("REPLAY_NO_FRESH_EOD_MARK")
        exposure+=item["quantity"]*mark["price_inr"]
    return _money(cash+exposure),_money(exposure)


def _run_one(tape,strategy,*,capital=500000,first=None,last=None,
             review_weekday=4,slippage_bps=None):
    if strategy not in STRATEGIES or type(capital) not in (int,float) or not (
            math.isfinite(capital) and 1000<=capital<=100_000_000):
        raise BacktestError("INVALID_STRATEGY_OR_CAPITAL")
    if type(review_weekday) is not int or not 0<=review_weekday<=4:
        raise BacktestError("INVALID_REVIEW_WEEKDAY")
    if slippage_bps is not None and (type(slippage_bps) not in (int,float)
                                     or not 0<=slippage_bps<=100):
        raise BacktestError("INVALID_STRESS_SLIPPAGE")
    sessions=tape.sessions
    if first is None: first=MIN_WARMUP
    if last is None: last=len(sessions)-1
    if not (MIN_WARMUP<=first<=last<len(sessions)):
        raise BacktestError("REPLAY_WINDOW_REQUIRES_260_PRIOR_SESSIONS")
    feed=OfflineFeed(tape)
    points=[]
    diagnostics=[]
    with tempfile.TemporaryDirectory(prefix="equity-step10-backtest-") as directory:
        root=Path(directory)
        started=datetime.combine(sessions[first],time(19,0),IST)
        overnight_paper.initialize(root,strategy,capital,now=started)
        # Step 8 freezes the illustrative fee/risk policy against mutation.
        # Stress is evaluated as additional AFTER-THE-FACT broker friction,
        # not by forging an executable changed policy in its ledger.
        for i in range(first,last+1):
            day=sessions[i]
            clock=datetime.combine(day,time(19,0),IST)
            feed.set_session(day)
            try:
                members=tape.members_at(day)
                if not members:
                    raise BacktestError("NO_ELIGIBLE_HISTORICAL_MEMBERS")
                # Exit and settle always before the new day's research;
                # strictly previous-session batch only. No same-close entry.
                settlement=overnight_paper.settle(root,strategy,manager=feed,now=clock,
                                                  replay_sessions=frozenset(tape.sessions))
                if settlement["status"]=="BLOCKED":
                    raise BacktestError("REPLAY_SETTLEMENT_BLOCKED:"+settlement.get("reason","UNKNOWN"))
                stop=overnight_paper.monitor_eod(root,strategy,manager=feed,
                    now=clock,replay_sessions=frozenset(tape.sessions))
                if stop["status"] in ("BLOCKED_MISSING_VERIFIED_EOD","NOT_FINAL_EOD"):
                    raise BacktestError("REPLAY_EOD_MARKS_UNAVAILABLE")
                if stop["status"] in ("STOP_EXITS_STAGED",
                                       "TARGET_EXITS_STAGED","MIXED_EOD_EXITS_STAGED"):
                    status="EOD_EXIT_QUEUED"
                elif strategy=="positional" and day.weekday()!=review_weekday:
                    status="WAIT_POSITIONAL_WEEKLY_REVIEW"
                else:
                    # Passing only data <= day is an invariant; vendor strategies
                    # receive no full-frame/future-bar accessor or live credentials.
                    args={"manager":feed,"history_fetcher":feed.history,"now":clock,
                          "as_of":day}
                    if strategy=="swing":
                        report=swing_scan.screen_swing(members,capital=capital,
                            held_tickers=list(overnight_paper.snapshot(root,strategy)["positions"]),
                            max_signals=5,**args)
                    else:
                        positions=overnight_paper.snapshot(root,strategy)
                        report=positional_scan.screen_positional(members,
                            capital=positions["initial_capital_inr"],
                            paper_snapshot=positions,**args)
                    if report["as_of"]!=day.isoformat() or (
                            report["status"] not in ("SCANNED","RISK_OFF")):
                        # Fail closed. Do not silently ignore invalid historical coverage.
                        raise BacktestError("RESEARCH_SOURCE_BLOCKED:"+report["status"])
                    if report["status"]=="RISK_OFF" and strategy=="swing":
                        # The source strategy has no eligible long entries.
                        # Swing's paper stage deliberately rejects RISK_OFF;
                        # it is a valid no-entry replay session, not bad data.
                        status="RISK_OFF_NO_ENTRY"
                    elif stop["status"]=="STAGED_BATCH_PRIORITY":
                        status="PENDING_PROTECTIVE_BATCH"
                    else:
                        staged=overnight_paper.stage(root,strategy,report,now=clock)
                        status=staged["status"]
                equity,exposure=_equity(root,strategy,day)
                points.append({"session":day.isoformat(),"equity_inr":equity,
                    "exposure_inr":exposure,"status":status})
            except (ValueError,TypeError,KeyError,IndexError,ArithmeticError) as exc:
                diagnostics.append({"session":day.isoformat(),"error":type(exc).__name__,
                                    "category":str(exc)[:100] if isinstance(exc,BacktestError)
                                    else "LEDGER_OR_SOURCE_REJECTED"})
                # A missing/corrupt session is not zero profit; abort the fold.
                break
        ledger=overnight_paper._load(overnight_paper._path(root,strategy),strategy)
        from .paper_accounting import reconcile, report as accounting_report
        reconcile(ledger)
        accounting=accounting_report(ledger)
        trades=accounting["trade_history"]
        full_points=len(points)==last-first+1
        stress_kind="BASELINE_STEP8_EXECUTION_AND_FEES"
        if slippage_bps is not None:
            stress_kind="EX_POST_ADDITIONAL_FRICTION_NO_ORDER_RESIZING"
            from collections import defaultdict
            additional=defaultdict(float)
            for event in ledger["events"]:
                if event.get("kind")=="SIMULATED_FILL":
                    day=event["at"][:10]
                    notional=float(event["fill_price_inr"])*event["quantity"]
                    additional[day]+=notional*slippage_bps/10000.0
            spent=0.0
            adjusted=[]
            for p in points:
                spent+=additional[p["session"]]
                adjusted.append({**p,"equity_inr":_money(p["equity_inr"]-spent)})
            points=adjusted
            shadow=[]
            for trade in trades:
                extra=trade["quantity"]*(
                    trade["entry_price_inr"]+trade["exit_price_inr"])*slippage_bps/10000
                shadow.append({**trade,"net_pnl_inr":_money(
                    trade["net_pnl_inr"]-extra)})
            trades=shadow
            accounting={**accounting,
                "daily":[{**d,
                    "total_modeled_charges_inr":_money(
                        d["total_modeled_charges_inr"]+additional[d["date"]])}
                    for d in accounting["daily"]]}
        metrics=_metrics(points,capital,trades,accounting)
        fills=[e for e in ledger["events"] if e.get("kind")=="SIMULATED_FILL"]
        metrics["simulated_fills"]=len(fills)
        metrics["filled_buy_shares"]=sum(e["quantity"] for e in fills
            if next((order for order in ledger["orders"]
                     if order["id"]==e["order_id"]),{}).get("side")=="BUY")
        metrics["filled_sell_shares"]=sum(e["quantity"] for e in fills
            if next((order for order in ledger["orders"]
                     if order["id"]==e["order_id"]),{}).get("side")=="SELL")
        # Portfolio starts after the first test-session close; comparison
        # must use that same close, not capture a pre-entry index gain.
        begin=float(tape.history["^NSEI"][first]["close"])
        end=float(tape.history["^NSEI"][last]["close"])
        bench=round((end/begin-1)*100,4)
        metrics["nifty_reference_return_pct"]=bench
        metrics["excess_vs_nifty_pct_points"]=round(metrics["return_pct"]-bench,4)
        from .strategy_contracts import contract
        return {"status":"REPLAY_COMPLETE" if full_points else "REPLAY_BLOCKED",
                "strategy_contract": contract(strategy),
                "strategy":strategy,"capital_inr":_money(capital),
                "start_session":sessions[first].isoformat(),
                "end_session":sessions[last].isoformat(),
                "equity_curve":points,"diagnostics":diagnostics,
                "metrics":metrics,"completed_sessions":len(points),
                "expected_sessions":last-first+1,
                "fill_model":"NEXT_COMPLETED_SESSION_CLOSE_RETROSPECTIVE",
                "price_source":"OFFLINE_UNVERIFIED_TAPE_NOT_LIVE_NSE",
                "friction_model":stress_kind,
                "orders_possible":False,"paper_only":True}


def _metrics(points,capital,trades,accounting):
    values=[capital]+[x["equity_inr"] for x in points]
    returns=[values[i]/values[i-1]-1 if values[i-1]>0 else 0.0
             for i in range(1,len(values))]
    peak=values[0]
    maximum_dd=0.0
    for val in values:
        peak=max(peak,val)
        maximum_dd=max(maximum_dd,1-val/peak)
    outcome=[float(trade["net_pnl_inr"]) for trade in trades]
    profits=sum(max(0,x) for x in outcome)
    losses=-sum(min(0,x) for x in outcome)
    std=statistics.stdev(returns) if len(returns)>1 else 0.0
    sharpe=(statistics.mean(returns)/std*math.sqrt(252)) if std>0 else None
    fees=sum(float(d["total_modeled_charges_inr"]) for d in accounting["daily"])
    return {"return_pct":round((values[-1]/capital-1)*100,4),
            "max_drawdown_pct":round(maximum_dd*100,4),
            "sharpe":round(sharpe,4) if sharpe is not None else None,
            "realized_trades":len(outcome),
            "win_rate_pct":round(100*sum(x>0 for x in outcome)/len(outcome),4)
                            if outcome else None,
            "profit_factor":round(profits/losses,4) if losses>0 else None,
            "expectancy_inr":round(statistics.mean(outcome),2) if outcome else None,
            "modeled_fees_inr":round(fees,2),
            "final_equity_inr":_money(values[-1]),
            "data_sessions":len(points)}


def evaluate(record, strategy, *, folds=3, holdout_sessions=20,
             capital=500000, review_weekday=4, stress_bps=30):
    """Run independent expanding-history, isolated test-fold simulations.

    No fitted parameters or market selection are optimized here. Every fold
    resets its Step 8 ledger and may only see past/replay-day OHLCV.
    """
    tape=ReplayTape(record)
    if strategy not in STRATEGIES or type(folds) is not int or not 2<=folds<=6 or (
        type(holdout_sessions) is not int or not 10<=holdout_sessions<=120):
        raise BacktestError("INVALID_WALK_FORWARD_SPECIFICATION")
    if len(tape.sessions) < MIN_WARMUP+folds*holdout_sessions:
        raise BacktestError("INSUFFICIENT_WALK_FORWARD_SESSIONS")
    first=len(tape.sessions)-folds*holdout_sessions
    runs=[]
    stress=[]
    for n in range(folds):
        a=first+n*holdout_sessions
        b=a+holdout_sessions-1
        # Each fold has a *fresh independent capital account* and unchanged
        # strategy formula. Train history is provided only as indicator warm-up.
        runs.append(_run_one(tape,strategy,capital=capital,first=a,last=b,
                             review_weekday=review_weekday))
        stress.append(_run_one(tape,strategy,capital=capital,first=a,last=b,
                               review_weekday=review_weekday,
                               slippage_bps=stress_bps))
    all_done=all(x["status"]=="REPLAY_COMPLETE" for x in runs+stress)
    thresholds={"folds_required":3,"minimum_trades":20,
                "min_profit_factor":1.2,"min_sharpe":0.8,
                "max_drawdown_pct":15.0,"min_test_sessions":60}
    test_sessions=sum(x["completed_sessions"] for x in runs)
    trades=sum(x["metrics"]["realized_trades"] for x in runs)
    geometric=1.0
    for x in runs:
        geometric*=1+x["metrics"]["return_pct"]/100
    worst_dd=max((x["metrics"]["max_drawdown_pct"] for x in runs),default=0)
    portfolio={"test_sessions":test_sessions,"realized_trades":trades,
               "compounded_fold_return_pct":round((geometric-1)*100,4),
               "worst_fold_drawdown_pct":worst_dd,
               "worst_fold_stress_return_pct":min(
                  (x["metrics"]["return_pct"] for x in stress),default=None)}
    diagnostic=[]
    if not all_done:diagnostic.append("ONE_OR_MORE_FOLDS_BLOCKED")
    if folds<thresholds["folds_required"] or test_sessions<thresholds["min_test_sessions"]:
        diagnostic.append("INSUFFICIENT_OUT_OF_SAMPLE_WINDOW")
    if trades<thresholds["minimum_trades"]:
        diagnostic.append("INSUFFICIENT_REALIZED_TRADE_SAMPLE")
    for i,run in enumerate(runs):
        m=run["metrics"]
        if m["profit_factor"] is None or m["profit_factor"]<thresholds["min_profit_factor"]:
            diagnostic.append("FOLD_"+str(i+1)+"_PROFIT_FACTOR_BELOW_THRESHOLD")
        if m["sharpe"] is None or m["sharpe"]<thresholds["min_sharpe"]:
            diagnostic.append("FOLD_"+str(i+1)+"_SHARPE_BELOW_THRESHOLD")
        if m["max_drawdown_pct"]>thresholds["max_drawdown_pct"]:
            diagnostic.append("FOLD_"+str(i+1)+"_DRAWDOWN_ABOVE_THRESHOLD")
        if stress[i]["metrics"]["return_pct"] < 0:
            diagnostic.append("FOLD_"+str(i+1)+"_SLIPPAGE_STRESS_NEGATIVE")
    diagnostic.extend(tape.audit_failures)
    from .strategy_contracts import contract
    return {"schema":1,"strategy":strategy,"strategy_contract":contract(strategy),
            "upstream_revision":
            overnight_paper.PINS[strategy],"source_sha256":tape.digest,
            "status":"REPLAY_COMPLETE_UNCERTIFIED" if all_done else "REPLAY_BLOCKED",
            "acceptance":"NOT_ACCEPTED","research_only":True,"backtest_ready":False,
            "orders_possible":False,"paper_only":True,
            "price_policy":tape.price_policy,
            "membership_policy":tape.membership_policy,
            "source_provenance_independently_verified":False,
            "historical_corporate_actions_verified":False,
            "source_description":tape.source,
            "oos":portfolio,"walk_forward":runs,"slippage_stress":stress,
            "stress_slippage_bps":stress_bps,
            "thresholds":thresholds,"acceptance_blockers":sorted(set(diagnostic)),
            "warning":"Retrospective local OHLCV and broker enums are simulated research, "
                      "NOT verified historical NSE liquidity, execution, corporate actions "
                      "or contemporaneous constituents. No profitable claim."}


def main(argv=None):
    parser=argparse.ArgumentParser(description="Offline-only walk-forward India equity research")
    parser.add_argument("--input",required=True,help="Strict local JSON tape; never broker credentials")
    parser.add_argument("--strategy",required=True,choices=STRATEGIES)
    parser.add_argument("--folds",type=int,default=3)
    parser.add_argument("--holdout-sessions",type=int,default=20)
    parser.add_argument("--capital",type=float,default=500000)
    parser.add_argument("--stress-bps",type=float,default=30)
    parser.add_argument("--review-weekday",type=int,default=4)
    parser.add_argument("--out",help="Optional report JSON destination; no ledger is altered")
    args=parser.parse_args(argv)
    try:
        path=Path(args.input)
        if not path.is_file() or path.is_symlink() or path.stat().st_size>8_000_000:
            raise BacktestError("TAPE_UNAVAILABLE_OR_OVERSIZED")
        tape=json.loads(path.read_text(encoding="utf-8"))
        result=evaluate(tape,args.strategy,folds=args.folds,
                        holdout_sessions=args.holdout_sessions,
                        capital=args.capital,stress_bps=args.stress_bps,
                        review_weekday=args.review_weekday)
        body=json.dumps(result,indent=2,sort_keys=True,allow_nan=False)
        if args.out:
            from .paper_portfolios import _atomic_bytes
            dest=Path(args.out)
            permitted=(dest.name==args.strategy+".json" and
                       dest.parent.name=="backtests") or (
                       dest.name.endswith(".backtest.json"))
            if not permitted or dest.is_symlink() or any(
                    part in (".git","settings","secrets") for part in dest.parts):
                raise BacktestError("UNSAFE_REPORT_OUTPUT")
            if dest.is_file():
                try:
                    existing=json.loads(dest.read_text(encoding="utf-8"))
                except (OSError,UnicodeError,ValueError) as exc:
                    raise BacktestError("REFUSE_OVERWRITE_NON_BACKTEST_FILE") from exc
                if not isinstance(existing,dict) or (
                    existing.get("strategy")!=args.strategy) or (
                    existing.get("backtest_ready") is not False) or (
                    existing.get("orders_possible") is not False) or (
                    existing.get("schema")!=1):
                    raise BacktestError("REFUSE_OVERWRITE_NON_BACKTEST_FILE")
            _atomic_bytes(dest,body.encode("utf-8"))
        else:
            print(body)
        return 0 if result["status"]=="REPLAY_COMPLETE_UNCERTIFIED" else 2
    except (BacktestError,ValueError,TypeError,KeyError,OSError) as exc:
        print(json.dumps({"status":"BACKTEST_REJECTED",
                          "error_type":type(exc).__name__,
                          "orders_possible":False},allow_nan=False),file=sys.stderr)
        return 2


if __name__=="__main__":
    raise SystemExit(main())
