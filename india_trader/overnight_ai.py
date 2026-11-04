"""Veto-only after-hours adapter for the EXISTING configurable AI1–AI4 committee.

Reuses AICommittee._ask budgets, RoutedAdapter, original validation schemas,
and the configured analysts/judge. It cannot turn rejected research into a buy,
change stop/target/quantity or approve actual orders. Missing AI means no buys.
"""
from __future__ import annotations

from datetime import datetime
import hashlib
import json
from pathlib import Path

from .ai_committee import (AICommittee, CommitteeError, _schema_analysis,
                           _schema_judge, _validate_analysis,
                           _validate_judge, _state, _save, load_config)
from .paper_lifecycle import _state_lock
from .core import IST

ROOT_STATE = "trader/state/overnight-ai-usage.json"


def _active_buy(row, strategy):
    return strategy == "swing" or (row.get("action") == "BUY" or
        (row.get("action") == "RESIZE" and row.get("change_shares", 0) > 0))


def _clean_candidate(row, strategy, session):
    ticker=row["ticker"]
    evidence={
        "ticker":ticker,"strategy":strategy,"session":session,
        "side":"BUY", "orders_possible":False,
        "point_in_time_verified":False,
        "corporate_actions_verified":False,
    }
    for key in ("setup","entry","stop","t1","t2","reference_close",
                "target_shares","change_shares"):
        if key in row and type(row[key]) in (float,int,str):
            evidence[key]=row[key]
    return evidence


def veto_buys(root, strategy, report, *, now=None, adapter=None):
    """Return a deep-copied report with only AI4-SELECT BUYs kept.

    Any error/partial AI result becomes NO_NEW_BUYS. SELL, risk exits and
    replayed protective actions are never sent to AI or delayed by it.
    """
    if strategy not in ("swing","positional") or report.get("orders_possible") is not False:
        raise CommitteeError("INVALID_OVERNIGHT_AI_SOURCE")
    clock=(datetime.now(IST) if now is None else now.astimezone(IST))
    if not isinstance(now,datetime) and now is not None:
        raise CommitteeError("INVALID_CLOCK")
    if clock.tzinfo is None:
        raise CommitteeError("INVALID_CLOCK")
    import copy
    from datetime import time
    from .market_scanner import trading_day
    from .swing_scan import _cutoff
    try:
        source_day=datetime.fromisoformat(report['as_of']).date()
    except (KeyError, TypeError, ValueError) as exc:
        raise CommitteeError('INVALID_EOD_AI_SOURCE_DATE') from exc
    midnight_window=clock.time()<time(8,45) and source_day==_cutoff(clock)
    same_day_window=(source_day==clock.date() and trading_day(clock.date())[0]
                     and clock.time()>=time(18,0))
    if not (same_day_window or midnight_window) or not trading_day(source_day)[0]:
        raise CommitteeError("EOD_AI_REQUIRES_COMPLETED_NSE_SESSION")
    safe=copy.deepcopy(report)
    field="signals" if strategy=="swing" else "proposals"
    rows=safe.get(field)
    if not isinstance(rows,list) or any(not isinstance(r,dict) for r in rows):
        raise CommitteeError("INVALID_OVERNIGHT_AI_CANDIDATES")
    buys=[row for row in rows if isinstance(row,dict) and _active_buy(row,strategy)]
    if not buys:
        return safe,{"status":"NO_BUY_CANDIDATES_NO_AI_CALL","calls":0,
                      "orders_possible":False,"selected":[]}
    cfg_path=Path(root)/"trader/settings/ai_committee.json"
    config=load_config(cfg_path if cfg_path.is_file() else
                       Path(root)/"examples/ai_committee_config.json")
    if len(buys)>config["max_candidates_per_cycle"]:
        # Bound calls and fail closed rather than silently truncate a portfolio.
        return _reject(safe,field,strategy,"AI_CANDIDATE_BATCH_LIMIT")
    # Share the effective per-day budget with the original intraday committee.
    # EOD runs only after intraday admission is closed, so read its final
    # usage snapshot without ever mutating intraday decisions or state.
    intraday_path=Path(root)/"trader/state/ai-committee.json"
    try:
        intraday=_state(intraday_path,clock.date().isoformat())
        used=intraday["usage"]
        config=copy.deepcopy(config)
        config["max_calls_per_day"]-=used["calls"]
        config["max_estimated_tokens_per_day"]-=used["tokens"]
        for spec in config["analysts"]+[config["judge"]]:
            agent=used["by_agent"].get(spec["id"],{})
            spec["max_calls_per_day"]-=agent.get("calls",0)
            spec["max_tokens_per_day"]-=agent.get("tokens",0)
        if config["max_calls_per_day"] < 2 or (
                config["max_estimated_tokens_per_day"] < 1000):
            return _reject(safe,field,strategy,"COMBINED_AI_USAGE_BUDGET_EXHAUSTED")
        if any(spec["max_calls_per_day"]<=0 or
               spec["max_tokens_per_day"]<1000 for spec in
               [s for s in config["analysts"] if s["enabled"]]+[config["judge"]]):
            return _reject(safe,field,strategy,"COMBINED_AI_USAGE_BUDGET_EXHAUSTED")
    except (CommitteeError,KeyError,TypeError,ValueError):
        return _reject(safe,field,strategy,"COMBINED_AI_USAGE_STATE_UNAVAILABLE")
    state_path=Path(root)/ROOT_STATE
    digest=hashlib.sha256(json.dumps({
        "strategy":strategy,"as_of":report.get("as_of"),"buys":buys},
        sort_keys=True,allow_nan=False).encode()).hexdigest()[:24]
    candidates=[]
    for row in buys:
        if not isinstance(row.get("ticker"),str) or len(row["ticker"])>30:
            return _reject(safe,field,strategy,"AI_INVALID_TICKER")
        candidates.append({"candidate_id":strategy+"|"+digest+"|"+row["ticker"],
                          "ticker":row["ticker"],"market":_clean_candidate(
                              row,strategy,report.get("as_of"))})
    if len({x["candidate_id"] for x in candidates})!=len(candidates):
        return _reject(safe,field,strategy,"AI_DUPLICATE_BUY")
    ids={c["candidate_id"]:{"MARKET_"+c["candidate_id"]} for c in candidates}
    with _state_lock(state_path):
        state=_state(state_path,clock.date().isoformat())
        prior={d["signal_id"]:d for d in state["decisions"]
               if isinstance(d,dict) and isinstance(d.get("signal_id"),str)}
        if all(c["candidate_id"] in prior for c in candidates):
            selected={d["ticker"] for c in candidates
                      for d in [prior[c["candidate_id"]]] if d.get("outcome")=="SELECT"}
            safe[field]=[r for r in rows if not _active_buy(r,strategy) or r["ticker"] in selected]
            return safe,{"status":"CACHED_AI4_VETO","calls":0,"selected":sorted(selected),
                         "orders_possible":False}
        if any(c["candidate_id"] in prior for c in candidates):
            return _reject(safe,field,strategy,"AI_PARTIAL_PREVIOUS_DECISION")
        committee=AICommittee(config,state_path=state_path,adapter=adapter)
        evidence={
            "as_of":clock.isoformat(),
            "candidates":candidates,
            "evidence_ids":{k:sorted(v) for k,v in ids.items()},
            "warning":"Unadjusted research data, no confirmed execution, "
                      "unverified filings/corporate actions and next-day gap risk. "
                      "Only challenge/veto these existing paper ideas.",
        }
        active=[spec for spec in config["analysts"] if spec["enabled"]]
        analyses=[]
        try:
            for spec in active:
                analyses.append(committee._ask(
                    spec,"independent",evidence,_schema_analysis(),
                    clock,state,lambda answer,spec=spec:_validate_analysis(
                        answer,spec,"independent",candidates,ids)))
            # Exact AI4 final judge; no order authority, no schema weakening.
            judge=committee._ask(config["judge"],"final_judgment",
                {"evidence":evidence,"independent_analyses":analyses,
                 "debate":[],"instruction":"Only SELECT or reject supplied "
                 "research ideas. Risk gates and source history cannot be overridden."},
                _schema_judge(),clock,state,lambda answer:_validate_judge(
                    answer,candidates,ids,config["max_decision_valid_seconds"]))
        except (CommitteeError,ValueError,TypeError,KeyError):
            _save(state_path,state)
            return _reject(safe,field,strategy,"AI_UNAVAILABLE_NO_NEW_BUYS")
        selected=set()
        decisions=[]
        for item in judge["decisions"]:
            candidate=next(c for c in candidates if c["candidate_id"]==item["candidate_id"])
            decisions.append({"signal_id":candidate["candidate_id"],
                              "ticker":candidate["ticker"],
                              "outcome":item["outcome"],"decided_at":clock.isoformat(),
                              "orders_possible":False,"final_judge":"AI4"})
            if item["outcome"]=="SELECT":
                selected.add(candidate["ticker"])
        state["decisions"].extend(decisions)
        state["decisions"]=state["decisions"][-100:]
        state["processed_ids"].extend(d["signal_id"] for d in decisions)
        _save(state_path,state)
        safe[field]=[r for r in rows if not _active_buy(r,strategy) or r["ticker"] in selected]
        return safe,{"status":"AI4_VETO_COMPLETE","selected":sorted(selected),
                     "calls":state["usage"]["calls"],"orders_possible":False}


def _reject(report,field,strategy,reason):
    report[field]=[r for r in report[field] if not _active_buy(r,strategy)]
    return report,{"status":reason,"selected":[],"orders_possible":False}
