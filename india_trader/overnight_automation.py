"""Existing orchestrator overnight worker: EOD scan, paper settlement, stops.

Runs ONE bounded pass, lease/retry handled by deployment.orchestrator.
Data and ledgers remain authoritative. Disabled by default; no AI on idle days.
"""
from __future__ import annotations
import argparse
from datetime import datetime, time
import json
from pathlib import Path
import sys

from .core import IST
from .market_scanner import trading_day
from .overnight_settings import load as load_settings
from .overnight_paper import (_path, _load, initialize, monitor_eod,
                              overview, settle, snapshot, stage, OvernightError)
from .paper_lifecycle import _read, _state_lock
from .paper_portfolios import _atomic_bytes
from . import swing_scan, positional_scan


from .failure_diagnostics import exception_details

ROOT_STATE="trader/state/overnight-automation.json"
REPORT_DIR="trader/state/overnight/research"
STRATEGIES=("swing","positional")


def _clock(now=None):
    value=datetime.now(IST) if now is None else now
    if not isinstance(value,datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("timezone-aware IST clock required")
    return value.astimezone(IST)


def _existing(root, strategy):
    return _path(root,strategy).is_file()


def _empty():
    return {"version":1,"mode":"PAPER_ONLY","orders_possible":False,
            "last_scan":{},"last_cycle":None,
            "recent_events":[]}


def _restore(path):
    if not path.exists():
        return _empty()
    obj=_read(path,"overnight automation",2_000_000)
    if obj.get("version")!=1 or obj.get("mode")!="PAPER_ONLY" or obj.get("orders_possible") is not False or (
        not isinstance(obj.get("last_scan"),dict) or
        not isinstance(obj.get("recent_events"),list) or
        len(obj["recent_events"])>80):
        raise ValueError("overnight automation state invalid")
    return obj


def _persist_report(root,strategy,report):
    if not isinstance(report,dict) or report.get("orders_possible") is not False:
        raise ValueError("untrusted research report")
    raw=json.dumps(report,sort_keys=True,allow_nan=False).encode()
    if len(raw)>2_000_000:
        raise ValueError("overnight research report oversized")
    target=Path(root)/REPORT_DIR/(strategy+".json")
    _atomic_bytes(target,raw)


def _scan(root,strategy,config,now,manager=None,history_fetcher=None,*,as_of=None):
    held=snapshot(root,strategy)
    # Legacy per-strategy symbol settings are only sublists of the current
    # index; never let manual configuration widen new EOD BUY selection.
    from .nifty500_universe import current_nifty500_master
    members = current_nifty500_master(root, now=now)
    from .strategy_contracts import CANDIDATES, PARTICIPATION
    if ((strategy == "positional" and
            held.get("active_strategy_version") == CANDIDATES["positional"]) or
        (strategy == "swing" and
            held.get("active_strategy_version") in (CANDIDATES["swing"],PARTICIPATION))):
        # Both new profiles research every verified Nifty 500 member, never
        # a user-configured two-ticker legacy sublist.
        eligible = sorted(members)
    else:
        eligible = [ticker for ticker in config["symbols"] if ticker in members]
    if not eligible:
        raise OvernightError("NIFTY500_MEMBERSHIP_REQUIRED")
    common={"now":now,"manager":manager,"history_fetcher":history_fetcher}
    if strategy=="swing":
        return swing_scan.screen_swing(
            eligible,capital=held["initial_capital_inr"],
            held_tickers=list(held["positions"]),
            paper_snapshot=held,root=root,
            max_signals=(30 if held.get("active_strategy_version") ==
                         CANDIDATES["swing"] else 5),**common)
    return positional_scan.screen_positional(
        eligible,capital=held["initial_capital_inr"],
        paper_snapshot=held,root=root,as_of=as_of,**common)


def once(root,*,now=None,settings=None,manager=None,history_fetcher=None,
         ai_adapter=None):
    clock=_clock(now)
    root=Path(root)
    cfg=load_settings(root) if settings is None else settings
    from .overnight_settings import validate
    cfg=validate(cfg)
    from .strategy_controls import explicit, synchronize
    preferences=explicit(root)
    if preferences is not None:
        for horizon in STRATEGIES:
            synchronize(root,horizon,clock)
            cfg[horizon]={**cfg[horizon],"enabled":preferences[horizon]["enabled"]}
        cfg["automation_enabled"]=True

    path=root/ROOT_STATE
    with _state_lock(path):
        state=_restore(path)
        details=[]
        is_session,_=trading_day(clock.date(), now=clock, root=root)
        completed=is_session and clock.time()>=time(18,0)
        for strategy in STRATEGIES:
            enabled=cfg["automation_enabled"] and cfg[strategy]["enabled"]
            exists=_existing(root,strategy)
            if not exists:
                if enabled:
                    details.append({"strategy":strategy,"status":"ACCOUNT_NOT_INITIALIZED"})
                continue
            if strategy == "swing":
                # Full held-policy protection precedes staged-entry/settlement
                # waits and can recover a missed completed EOD after restart.
                try:
                    from .participation_swing_runtime import catchup_eod
                    participation = catchup_eod(root, now=clock, manager=manager)
                    if participation["status"] not in (
                            "NO_PARTICIPATION_POSITIONS",
                            "ALREADY_MONITORED_PARTICIPATION_EOD",
                            "WAIT_COMPLETED_HELD_SESSION"):
                        details.append({"strategy": strategy, **participation})
                    if participation["status"].startswith("BLOCKED"):
                        details.append({"strategy": strategy,
                                        "status": "MONITOR_DATA_BLOCKED"})
                        continue
                except (ValueError, OSError, KeyError, TypeError) as exc:
                    details.append({"strategy": strategy,
                                    "status": "EOD_RISK_CHECK_FAILED",
                                    "error_category": type(exc).__name__,
                                    "failure": exception_details(exc, "EOD_RISK_CHECK")})
                    continue
            if not completed:
                details.append({"strategy":strategy,"status":"WAIT_FOR_FINAL_EOD"})
                continue
            # Stage8 idempotent settlement happens FIRST, but NEVER for
            # the just-generated signal day (no same-close paper fills).
            portfolio=_load(_path(root,strategy),strategy)
            open_batches=[b for b in portfolio["overnight_batches"] if b["status"]=="STAGED"]
            # Risk inspection ALWAYS precedes early WAIT_INTRADAY / staged-day
            # exits. No in-flight entry batch is overwritten or settled here.
            if open_batches and portfolio["positions"]:
                try:
                    from .overnight_eod_guard import observe_staged_eod_risk
                    risk_check = observe_staged_eod_risk(
                        root, strategy, manager=manager, now=clock)
                except Exception as exc:
                    details.append({"strategy": strategy,
                                    "status": "EOD_RISK_CHECK_FAILED",
                                    "error_category": type(exc).__name__})
                    continue
                if risk_check["status"] in (
                        "EOD_PROTECTIVE_RISK_DETECTED", "EOD_RISK_EVIDENCE_UNAVAILABLE"):
                    details.append({
                        "strategy": strategy,
                        "status": ("EOD_PROTECTIVE_RISK_UNRESOLVED"
                                   if risk_check["status"] == "EOD_PROTECTIVE_RISK_DETECTED"
                                   else "EOD_RISK_EVIDENCE_UNAVAILABLE"),
                        "confirmed_stops": len(risk_check["confirmed_stops"]),
                        "unverified_tickers": len(risk_check["missing_evidence_tickers"]),
                        "protective_sell_intents": len(risk_check["protected_sell_intents"]),
                        "pending_protective_tickers": risk_check["pending_protective_tickers"],
                    })
                    continue
            if open_batches and open_batches[0]["source_date"]==clock.date().isoformat():
                details.append({"strategy":strategy,"status":"WAIT_NEXT_COMPLETED_SESSION"})
                continue
            settlement=settle(root,strategy,manager=manager,now=clock)
            if settlement["status"]=="BLOCKED":
                details.append({"strategy":strategy,"status":"SETTLEMENT_BLOCKED",
                                "reason":settlement.get("reason","UNAVAILABLE")})
                continue
            if settlement["status"]=="WAIT_INTRADAY_PROTECTIVE_EXIT":
                details.append({"strategy":strategy,"status":"PROTECTIVE_EXIT_PENDING"})
                continue
            if settlement["status"] in ("WAIT_INTRADAY_SWING_ENTRY",
                                         "WAIT_INTRADAY_POSITIONAL_REBALANCE"):
                details.append({"strategy":strategy,"status":
                    ("SWING_INTRADAY_ENTRY_PENDING" if strategy=="swing" else
                     "POSITIONAL_INTRADAY_REBALANCE_PENDING")})
                continue
            from .strategy_contracts import CANDIDATES, PARTICIPATION
            candidate_holding_requires_monitor = (
                strategy in ("swing", "positional") and any(
                    p.get("strategy_version") in (CANDIDATES[strategy],PARTICIPATION)
                    for p in _load(_path(root, strategy), strategy)["positions"]))
            if not cfg["monitor_stops"] and not candidate_holding_requires_monitor:
                # Never create a new holding whose protective EOD monitor is
                # disabled. Existing holdings require visible attention, even
                # when entry automation itself is switched off.
                held=bool(_load(_path(root,strategy),strategy)["positions"])
                details.append({"strategy":strategy,"status":
                    "MONITOR_DISABLED_OPEN_POSITION" if held else
                    "ENTRY_BLOCKED_MONITOR_DISABLED" if enabled else
                    "ENTRY_AUTOMATION_DISABLED"})
                continue
            if cfg["monitor_stops"] or candidate_holding_requires_monitor:
                monitor=monitor_eod(root,strategy,manager=manager,now=clock)
                if monitor["status"].startswith("BLOCKED"):
                    details.append({"strategy":strategy,"status":"MONITOR_DATA_BLOCKED"})
                    continue
                if monitor["status"] in (
                        "STOP_EXITS_STAGED","TARGET_EXITS_STAGED",
                        "MIXED_EOD_EXITS_STAGED"):
                    details.append({"strategy":strategy,"status":"PROTECTIVE_EXITS_STAGED",
                                    "triggers":monitor["triggers"]})
                    continue
                if monitor["status"]=="STAGED_BATCH_PRIORITY":
                    details.append({"strategy":strategy,"status":"PENDING_ORDER_PRIORITY"})
                    continue
                if monitor["status"]=="INTRADAY_PROTECTION_PENDING":
                    details.append({"strategy":strategy,"status":"PROTECTIVE_EXIT_PENDING"})
                    continue
            if not enabled:
                details.append({"strategy":strategy,"status":"ENTRY_AUTOMATION_DISABLED"})
                continue
            if cfg["universe_enabled"]:
                details.append({"strategy":strategy,"status":"WAIT_UNIVERSE_PASS"})
                continue
            research_day = clock.date()
            if strategy == "positional":
                from .strategy_contracts import CANDIDATES
                if portfolio.get("active_strategy_version") == CANDIDATES["positional"]:
                    from .positional_momentum_scan import recoverable_month_end
                    research_day = recoverable_month_end(clock, root=root)
                    if research_day is None:
                        details.append({"strategy": strategy, "status": "WAIT_MONTH_END"})
                        continue
                elif clock.weekday() != cfg["positional"]["review_weekday"]:
                    details.append({"strategy": strategy, "status": "WAIT_WEEKLY_REVIEW_DAY"})
                    continue
            if state["last_scan"].get(strategy) == research_day.isoformat():
                details.append({"strategy":strategy,"status":"EOD_ALREADY_SCANNED"})
                continue
            try:
                report=_scan(root,strategy,cfg[strategy],clock,manager,history_fetcher,
                             as_of=research_day if strategy == "positional" else None)
                _persist_report(root,strategy,report)
                ai_status="DISABLED"
                if report.get("as_of")!=research_day.isoformat():
                    details.append({"strategy":strategy,"status":"SCREEN_STALE_EOD"})
                    continue
                if report.get("status") not in (
                    ("SCANNED",) if strategy=="swing" else ("SCANNED","RISK_OFF")):
                    details.append({"strategy":strategy,"status":"SCREEN_NOT_ELIGIBLE",
                                    "screen_status":report.get("status"),
                                    "reason":report.get("reason") or report.get("status"),
                                    "error_category":report.get("benchmark_error_category")})
                    # An unavailable benchmark or incomplete history may recover
                    # later in this same completed session.
                    continue
                from .entry_control import control_path, read_control
                halted=read_control(control_path(root / "trader/state/paper-lifecycle.json"))
                if halted["halted"]:
                    field="signals" if strategy=="swing" else "proposals"
                    source_rows=report[field]
                    if strategy=="swing":
                        report[field]=[]
                    else:
                        report[field]=[row for row in source_rows
                            if row.get("action")=="NOTE" or row.get("action")=="SELL" or
                            row.get("action")=="RESIZE" and row.get("change_shares",0)<0]
                    ai_status="GLOBAL_ENTRY_HALT"
                if cfg["ai_veto_enabled"] and not halted["halted"]:
                    from .overnight_ai import veto_buys, _active_buy
                    field="signals" if strategy=="swing" else "proposals"
                    to_review=[row for row in report[field]
                               if _active_buy(row,strategy)]
                    if len(to_review)>cfg["max_report_candidates"]:
                        # A configured EOD cap must never silently truncate
                        # the committee's risk view or permit unreviewed buys.
                        report[field]=[row for row in report[field]
                                       if not _active_buy(row,strategy)]
                        ai_status="AI_EOD_CANDIDATE_LIMIT_NO_NEW_BUYS"
                    else:
                        report,decision=veto_buys(root,strategy,report,
                            now=clock,adapter=ai_adapter)
                        ai_status=decision["status"]
                # Retain report *after* vetos for displaying what reached
                # the authoritative paper stage gate, not just its initial ideas.
                _persist_report(root,strategy,report)
                outcome=stage(root,strategy,report,now=clock)
                state["last_scan"][strategy]=research_day.isoformat()
                details.append({"strategy":strategy,"status":outcome["status"],
                                "ai_status":ai_status,
                                "batch_id":outcome.get("batch_id")})
            except Exception as exc:
                # No credentials/error text in this persistent status or UI.
                details.append({"strategy":strategy,"status":"EOD_ERROR",
                                "error_category":type(exc).__name__,
                                "failure": exception_details(exc, "EOD_SCAN")})
        status="OVERNIGHT_CYCLE_OK"
        if any(d["status"] in ("SETTLEMENT_BLOCKED","MONITOR_DATA_BLOCKED","EOD_ERROR",
                               "SCREEN_STALE_EOD","SCREEN_NOT_ELIGIBLE",
                               "ACCOUNT_NOT_INITIALIZED","MONITOR_DISABLED_OPEN_POSITION",
                               "ENTRY_BLOCKED_MONITOR_DISABLED",
                               "PROTECTIVE_EXIT_PENDING",
                               "EOD_PROTECTIVE_RISK_UNRESOLVED",
                               "EOD_RISK_EVIDENCE_UNAVAILABLE",
                               "EOD_RISK_CHECK_FAILED") for d in details):
            status="OVERNIGHT_ATTENTION_REQUIRED"
        response={"at":clock.isoformat(),"status":status,
                  "day":clock.date().isoformat(),"completed_session":completed,
                  "strategies":details,"mode":"PAPER_ONLY",
                  "paper_only":True,"orders_possible":False}
        state["last_cycle"]=response
        state["recent_events"]=(state["recent_events"]+[{
            "at":clock.isoformat(),"strategies":details}])[-40:]
        _atomic_bytes(path,json.dumps(state,sort_keys=True,allow_nan=False).encode('utf-8'))
        return response


def main(argv=None):
    parser=argparse.ArgumentParser(prog="python -m india_trader overnight-automation",
        description="One bounded, existing-orchestrator overnight paper EOD cycle")
    parser.add_argument("command",choices=["once"])
    parser.add_argument("--root",default=".")
    args=parser.parse_args(argv)
    try:
        response=once(args.root)
        print(json.dumps(response,sort_keys=True,allow_nan=False))
        return 0 if response["status"]=="OVERNIGHT_CYCLE_OK" else 2
    except (OSError,ValueError,TypeError,KeyError) as exc:
        print(json.dumps({"status":"OVERNIGHT_CYCLE_FAILED",
                          "reason":type(exc).__name__,
                          "failure": exception_details(exc, "OVERNIGHT_CYCLE"),
                          "paper_only":True, "mode":"PAPER_ONLY",
                          "orders_possible":False},sort_keys=True))
        return 2


if __name__=="__main__":
    sys.exit(main())
