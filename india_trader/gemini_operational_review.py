"""Points 10–12: purely read-only current-paper exit, funnel and cancellation facts.

Projection uses only persisted paper ledgers or saved genuine completed-EOD
research. It never calls a broker or changes a position, exit, staged order,
risk setting, universe, strategy, or authorization.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from collections import Counter
import math

from .core import IST
from .strategy_contracts import PROFILES, PROFILE_HORIZON

HORIZONS=("intraday","swing","positional")
BROKERS={"UPSTOX","FYERS","NSE"}
TERMINAL={"CANCELLED","EXPIRED","REJECTED","FILLED"}
STOP_FIELDS=("stop_inr","trailing_stop_inr","initial_stop_inr",
             "catastrophe_stop_inr","target_inr","t1_inr")


class OperationalEvidenceError(ValueError):
    pass


def number(value, *, positive=False):
    if isinstance(value,bool) or not isinstance(value,(str,int,float,Decimal)):
        return None
    try:
        d=Decimal(str(value))
    except (InvalidOperation,ValueError):
        return None
    if not d.is_finite() or d<0 or (positive and d<=0) or d>1_000_000_000:
        return None
    return float(d)


def score_value(value):
    if isinstance(value,bool) or not isinstance(value,(str,int,float,Decimal)):
        return None
    try:
        d=Decimal(str(value))
    except (InvalidOperation,ValueError):
        return None
    return float(d) if d.is_finite() and abs(d)<=1_000_000_000 else None


def identity(value, limit=100):
    return value[:limit] if isinstance(value,str) and 0<len(value)<=limit else None


def position_exit_rows(overview):
    """Never infer a new candidate exit policy for an older holding.

    Missing per-position identity/threshold is shown as unknown, not the
    *account's* current active strategy, since old holdings survive upgrades.
    """
    result=[]
    intraday=(overview.get("trading") or {}).get("positions") or []
    overnight=overview.get("overnight") or {}
    for horizon in HORIZONS:
        account=((overnight.get(horizon) or {}).get("account") or {}
                 if horizon!="intraday" else {})
        positions=(intraday if horizon=="intraday" else
                   ((account.get("accounting") or {}).get("open_positions") or []))
        protected=(
            account.get("swing_protected_positions") if horizon=="swing" else
            account.get("positional_protected_positions") if horizon=="positional"
            else [])
        by_ticker={p.get("ticker"):p for p in (protected or [])
                   if isinstance(p,dict) and identity(p.get("ticker"))}
        for row in positions:
            if not isinstance(row,dict):
                continue
            ticker=identity(row.get("ticker"))
            if ticker is None:
                continue
            version=identity(row.get("strategy_version"))
            expected=(PROFILES.get(version) if version is not None and
                      PROFILE_HORIZON.get(version)==horizon else None)
            declared=identity(row.get("exit_policy_version"))
            policy_proved=bool(expected and declared==
                               expected["exit_policy_version"])
            quantity=row.get("quantity")
            quantity=(quantity if type(quantity) is int and quantity>0 else None)
            protected_row=by_ticker.get(ticker,{})
            def field(k):
                return number(row.get(k),positive=True)
            def flag(k):
                return row.get(k) is True
            recorded={k:field(k) for k in STOP_FIELDS}
            stop=recorded["stop_inr"]
            active=recorded["trailing_stop_inr"]
            if number(protected_row.get("active_stop_inr"),positive=True) is not None:
                active=number(protected_row["active_stop_inr"],positive=True)
            t1=recorded["t1_inr"]
            risk_type=(
                "PERSISTED_POSITION_POLICY_MATCHES_PINNED_CONTRACT" if policy_proved else
                "SOURCE_POSITION_POLICY_NOT_VERIFIABLE")
            pending=(protected_row.get("pending_exit_reason")
                     if horizon!="intraday" else None)
            exit_mode=identity(row.get("exit_mode")) or "NOT_RECORDED"
            exit_clock=identity(row.get("flat_by_ist")) if horizon=="intraday" else None
            result.append({
                "horizon":horizon,"ticker":ticker,"quantity":quantity,
                "strategy_version":version,
                "exit_policy_version":declared,
                "risk_policy_version":identity(row.get("risk_policy_version")),
                "cost_policy_version":identity(row.get("cost_policy_version")),
                "original_policy_proof":risk_type,
                "source_exit_mode":exit_mode,
                "original_stop_inr":recorded["initial_stop_inr"] or stop,
                "current_stop_inr":stop,
                "active_trailing_stop_inr":active,
                "catastrophe_stop_inr":recorded["catastrophe_stop_inr"],
                "target_inr":recorded["target_inr"],
                "t1_inr":t1,
                "first_fill_inr":field("initial_fill_inr"),
                "first_fill_r_inr":field("initial_risk_inr"),
                "holding_sessions":row.get("holding_sessions") if (
                    type(row.get("holding_sessions")) is int and
                    row["holding_sessions"]>=0) else None,
                "r12_active": flag("r_1_2_activated") if (
                    "r_1_2_activated" in row) else None,
                "r15_active": flag("r_1_5_activated") if (
                    "r_1_5_activated" in row) else None,
                "below_sma200_consecutive":row.get(
                    "below_sma200_consecutive") if (
                    type(row.get("below_sma200_consecutive")) is int
                    and row["below_sma200_consecutive"]>=0) else None,
                "time_exit_at_ist":exit_clock,
                "pending_protective_sell_shares":(
                    protected_row.get("pending_exit_quantity") if (
                        type(protected_row.get("pending_exit_quantity")) is int
                        and protected_row["pending_exit_quantity"]>=0) else None),
                "pending_exit_reason":identity(pending),
                "monitor_quote_status":identity(
                    protected_row.get("market_mark_status")),
                "historical_guaranteed_execution":False,
                "paper_only":True,
            })
    return result


def _ranked_rows(research):
    original=research.get("ranked_top25")
    if not isinstance(original,list):
        original=research.get("ranked")
    if not isinstance(original,list):
        return None
    return original[:25]


def research_funnel(research, horizon, *, now=None):
    """Trace full official Nifty500 -> history eligible -> top25 -> source proof.

    A ranked score is not a next-session BUY authorization. Never show
    the official 500 as scanned if a report lacks explicit coverage proof.
    """
    if horizon not in ("swing","positional"):
        raise OperationalEvidenceError("NO_OVERNIGHT_RESEARCH_FOR_INTRADAY")
    if not isinstance(research,dict) or not research:
        return {"status":"NO_SAVED_RESEARCH", "horizon":horizon,
                "source_verified_top25_count":None,
                "next_session_execution_verified_count":None}
    asof=identity(research.get("as_of"),16)
    generated=identity(research.get("generated_at"),48)
    try:
        dated=datetime.fromisoformat(asof).date() if asof else None
        captured=datetime.fromisoformat(generated)
        if captured.tzinfo is None or captured.utcoffset() is None:
            raise ValueError("naive")
        captured=captured.astimezone(IST)
        now=(now or datetime.now(IST)).astimezone(IST)
        fresh=bool(-timedelta(seconds=30)<=now-captured <=timedelta(days=6)
                   and dated is not None and dated<=captured.date()
                   and dated<=now.date())
    except (TypeError,ValueError,AttributeError):
        dated=None;fresh=False
    coverage=research.get("universe_coverage")
    total=valid=excluded=None
    official=False
    if isinstance(coverage,dict):
        total,valid,excluded=(coverage.get(key) for key in (
            "total","valid","excluded"))
        official=(all(type(v) is int for v in (total,valid,excluded)) and
                  495<=total<=510 and valid>=0 and excluded>=0 and
                  total==valid+excluded)
    if not official:
        total=valid=excluded=None
    eligible=research.get("eligible")
    eligible=(eligible if official and type(eligible) is int and
              0<=eligible<=valid else None)
    ranking=research.get("ranked")
    count=(ranking if type(ranking) is int else len(ranking)
           if isinstance(ranking,list) else None)
    if not (type(count) is int and
            eligible is not None and 0<=count<=eligible):
        count=None
    raw_top=_ranked_rows(research)
    ranked=[]
    if count is not None and raw_top is not None:
        seen=set()
        for index,raw in enumerate(raw_top,1):
            if not isinstance(raw,dict) or identity(raw.get("ticker")) is None:
                ranked=[];break
            ticker=raw["ticker"]
            score=score_value(raw.get("rank_score"))
            if score is None:
                score=score_value(raw.get("momentum_score"))
            if score is None:
                score=score_value(raw.get("score"))
            rank=raw.get("rank",raw.get("momentum_rank"))
            if (ticker in seen or type(rank) is not int or
                    rank!=index or not ticker.endswith(".NS") or
                    score is None):
                ranked=[];break
            seen.add(ticker)
            ranked.append({"ticker":ticker,"rank":rank,"score":score})
    complete_ranks=bool(
        count is not None and raw_top is not None and
        len(ranked)==min(count,25))
    quality=research.get("source_quality")
    verified=None
    if (complete_ranks and isinstance(quality,dict) and
            all(isinstance(quality.get(row["ticker"]),dict) and
                quality[row["ticker"]].get("provider") in BROKERS and
                quality[row["ticker"]].get("latest_date")==asof and
                all(flag in quality[row["ticker"]] for flag in (
                    "corporate_actions_verified","surveillance_verified",
                    "circuit_history_verified"))
                for row in ranked)):
        verified=sum(
            quality[row["ticker"]]["corporate_actions_verified"] is True and
            quality[row["ticker"]]["surveillance_verified"] is True and
            quality[row["ticker"]]["circuit_history_verified"] is True
            for row in ranked)
    metadata_ready = (official and fresh and eligible is not None and
                      dated is not None and research.get("status") in (
                          "SCANNED", "RISK_OFF", "DRAWDOWN_PAUSED"))
    # Older reports saved only a ranking count. That missing original
    # ranking is not proof the reported price histories were unavailable.
    source_status = (
        "RANKING_NOT_RECORDED" if metadata_ready and count is not None and raw_top is None else
        "CURRENT_ASOF_RANKING_SOURCE_REPORTED" if metadata_ready and complete_ranks else
        "RESEARCH_SOURCE_DATA_INCOMPLETE")
    return {
        "status":source_status, "horizon":horizon,
        "as_of":asof, "captured_at":generated,
        "report_status":identity(research.get("status")),
        "ranking_evidence_status": ("RECORDED" if complete_ranks else
                                    "NOT_RECORDED" if raw_top is None else "INVALID"),
        "official_nifty500_count":total,
        "history_available_count":valid,
        "history_excluded_count":excluded,
        "eligible_strategy_candidates":eligible,
        "fully_ranked_count":count,
        "top25_count":len(ranked) if complete_ranks else None,
        "top25":ranked if complete_ranks else [],
        "source_verified_top25_count":verified,
        "next_session_execution_verified_count":None,
        "next_session_verified_buy_is_not_inferred":True,
        "research_capture_fresh":fresh,
        "asof_constituents_complete":bool(official and excluded==0),
        "trading_entry_allowed_from_funnel":False,
    }


def intraday_funnel(premarket, *, now=None):
    """Project only the saved exact Gemini ORB NIGHTLY Nifty500 top25.

    A verified completed-EOD selection is not a live market buy approval.
    Candidate live-quote gates still occur in the original market engine.
    """
    if not isinstance(premarket,dict):
        return {"status":"NO_SAVED_RESEARCH","horizon":"intraday",
                "eligible_strategy_candidates":None,
                "fully_ranked_count":None,"top25_count":None,"top25":[],
                "source_verified_top25_count":None,
                "next_session_execution_verified_count":None}
    from .strategy_contracts import CANDIDATES
    coverage=premarket.get("coverage")
    if (not isinstance(coverage,dict) or
            premarket.get("profile")!=CANDIDATES["intraday"] or
            premarket.get("source")!="VERIFIED_NIFTY500_UPSTOX_EOD"):
        return {"status":"ORIGINAL_NIFTY500_ORB_SOURCE_UNVERIFIED",
                "horizon":"intraday",
                "eligible_strategy_candidates":None,
                "fully_ranked_count":None,"top25_count":None,"top25":[],
                "source_verified_top25_count":None,
                "next_session_execution_verified_count":None}
    members=coverage.get("universe")
    checked=coverage.get("checked")
    qualified=coverage.get("qualified")
    excluded=coverage.get("excluded")
    missing=coverage.get("source_failures")
    selected=coverage.get("selected")
    if (any(type(x) is not int for x in (
            members,checked,qualified,excluded,missing,selected))
            or not 495<=members<=510 or checked!=members or
            min(qualified,excluded,missing,selected)<0 or
            qualified+excluded+missing!=members or
            selected!=min(25,qualified)):
        return {"status":"INVALID_INTRADAY_FULL_UNIVERSE_FUNNEL_COUNTS",
                "horizon":"intraday",
                "eligible_strategy_candidates":None,
                "fully_ranked_count":None,"top25_count":None,"top25":[],
                "source_verified_top25_count":None,
                "next_session_execution_verified_count":None}
    original=premarket.get("watchlist")
    asof=identity(premarket.get("research_date"),16)
    captured=identity(premarket.get("at"),48)
    fresh=False
    try:
        from datetime import date
        d=date.fromisoformat(asof)
        at=datetime.fromisoformat(captured)
        if at.tzinfo is None or at.utcoffset() is None:
            raise ValueError("naive")
        now=(now or datetime.now(IST)).astimezone(IST)
        fresh=bool(-timedelta(seconds=30)<=now-at.astimezone(IST)
                   <=timedelta(days=6) and d<=now.date())
    except (ValueError,TypeError):
        pass
    ranked=[]
    if isinstance(original,list) and len(original)==selected:
        for i,row in enumerate(original,1):
            if not isinstance(row,dict) or not identity(row.get("ticker")):
                ranked=[];break
            weight=score_value(row.get("prior_day_relative_volume"))
            if (weight is None or weight<0 or
                    not row["ticker"].endswith(".NS") or
                    row.get("report_date")!=asof or
                    any(r["ticker"]==row["ticker"] for r in ranked)):
                ranked=[];break
            ranked.append({
                "rank":i,"ticker":row["ticker"],"score":weight})
    complete=(len(ranked)==selected and (selected==0 or bool(ranked)) and
              premarket.get("status")=="READY" and missing==0 and fresh)
    return {
        "status":("SOURCE_VERIFIED_EOD_TOP25_RESEARCH_NOT_EXECUTION" if complete
                  else "INCOMPLETE_OR_STALE_INTRADAY_EOD_SOURCE"),
        "horizon":"intraday","as_of":asof,"captured_at":captured,
        "report_status":identity(premarket.get("status")),
        "official_nifty500_count":members,
        "history_available_count":members-missing,
        "history_excluded_count":missing,
        "eligible_strategy_candidates":qualified,
        "fully_ranked_count":qualified,
        "top25_count":len(ranked) if complete else None,
        "top25":ranked if complete else [],
        "source_verified_top25_count":len(ranked) if complete else None,
        "next_session_execution_verified_count":None,
        "next_session_verified_buy_is_not_inferred":True,
        "research_capture_fresh":fresh,
        "asof_constituents_complete":missing==0,
        "trading_entry_allowed_from_funnel":False,
    }


def cancellations(state,horizon,*,max_events=100):
    """Reconstruct event-linked paper cancellations, not guessed order status.

    Every CANCELLED order must have its matching original journal event;
    separately surface intentional BUY tombstones and staged-batch revocations.
    Do not count a REJECTED proposal as an actual reserved order release.
    """
    if horizon not in HORIZONS:
        raise OperationalEvidenceError("UNKNOWN_PAPER_CANCEL_SLEEVE")
    if not isinstance(state,dict) or (
            state.get("mode")!="PAPER_ONLY" or
            state.get("orders_possible") is not False or
            not isinstance(state.get("orders"),list) or
            not isinstance(state.get("events"),list)):
        return {"status":"SOURCE_UNAVAILABLE","horizon":horizon}
    by_order={}
    for order in state["orders"]:
        if (not isinstance(order,dict) or
                identity(order.get("id"),160) is None or
                order["id"] in by_order):
            return {"status":"ORDER_RECORDS_INVALID","horizon":horizon}
        by_order[order["id"]]=order
    entries=[]
    source_mismatches=0
    seen=set()
    for row in state["events"]:
        if not isinstance(row,dict):
            source_mismatches+=1;continue
        kind=row.get("kind")
        if kind not in ("CANCELLED","REJECTED","EXPIRED"):
            continue
        order=by_order.get(row.get("order_id"))
        if (order is None or row.get("ticker")!=order.get("ticker") or
                (kind=="CANCELLED" and
                 order.get("status")!="CANCELLED") or
                (kind=="REJECTED" and
                 order.get("status")!="REJECTED") or
                (kind=="EXPIRED" and
                 order.get("status")!="EXPIRED")):
            source_mismatches+=1;continue
        key=(row.get("order_id"),kind)
        if key in seen:
            source_mismatches+=1;continue
        seen.add(key)
        side=order.get("side")
        if side not in ("BUY","SELL"):
            source_mismatches+=1;continue
        shares=order.get("quantity")
        filled=order.get("filled_quantity")
        if (type(shares) is not int or type(filled) is not int or
                not 0<=filled<=shares):
            source_mismatches+=1;continue
        reason=(row.get("reason") if kind!="REJECTED" else
                ",".join(row.get("reasons") or []))
        if not identity(reason,200):
            reason="REASON_NOT_RECORDED"
        entries.append({
            "at":identity(row.get("at"),48),
            "horizon":horizon,
            "ticker":identity(order.get("ticker"),100),
            "side":side, "kind":kind,
            "reason":reason[:140],
            "order_was_partially_filled":filled>0,
            "remaining_shares":shares-filled,
            "source_recorded":True,
            "cancelled_protective_sell":bool(
                side=="SELL" and kind=="CANCELLED"),
        })
    for order in by_order.values():
        if (order.get("status")=="CANCELLED" and
                (order["id"],"CANCELLED") not in seen):
            source_mismatches+=1
    records=sorted(entries,key=lambda x:x.get("at") or "",reverse=True)
    by_kind=Counter(x["kind"] for x in entries)
    by_reason=Counter(x["reason"] for x in entries)
    intentional=[]
    for row in (state.get("entry_cancel_audit") or [])[-100:]:
        if (not isinstance(row,dict) or row.get("paper_only") is not True):
            source_mismatches+=1;continue
        intentional.append({
            "at":identity(row.get("at"),48),
            "reason":identity(row.get("reason"),100),
            "affected_pending_buy_orders":len(
                row.get("cancelled_pending_order_ids") or []),
            "blocked_new_buy_intents":len(row.get("blocked_order_ids") or []),
            "cancelled_remaining_shares":row.get("cancelled_remaining_shares")
                if type(row.get("cancelled_remaining_shares")) is int else None,
            "protective_sells_cancelled":row.get(
                "protective_sell_orders_cancelled"),
        })
    batches=state.get("overnight_batches") or []
    if horizon=="intraday":
        batches=[]
    batch_cancels=[{
        "at":identity(b.get("cancelled_at"),48),
        "reason":identity(b.get("cancel_reason"),100),
        "status":"STAGED_BATCH_CANCELLED",
    } for b in batches if isinstance(b,dict) and b.get("status")=="CANCELLED"]
    return {
        "status":("ORIGINAL_EVENT_CROSSCHECK_INCOMPLETE" if source_mismatches
                  else "ORIGINAL_PAPER_EVENT_CROSSCHECK_COMPLETE"),
        "horizon":horizon,"paper_only":True,
        "counts":{"cancelled":by_kind["CANCELLED"],
                  "rejected":by_kind["REJECTED"],
                  "expired":by_kind["EXPIRED"],
                  "cancelled_protective_sells":sum(
                      r["cancelled_protective_sell"] for r in entries),
                  "source_discrepancies":source_mismatches,
                  "pending_buys":sum(1 for x in by_order.values()
                     if x.get("side")=="BUY" and
                     x.get("status") in ("PENDING","PARTIAL"))},
        "reason_counts":[{"reason":key,"count":count}
                         for key,count in by_reason.most_common(12)],
        "events":records[:max_events],
        "intent_revocations":intentional[-12:],
        "staged_batch_cancellations":batch_cancels[-12:],
        "original_order_and_event_sources_only":True,
        "cancelled_sell_count_not_assumed_zero":True,
    }
