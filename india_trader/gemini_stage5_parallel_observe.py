"""F11: append-only, source-hashed observations from six isolated paper ledgers.

Does not create orders, infer absent fills or claim a profitable strategy.
A bounded run mode takes periodic real snapshots without overwriting
previous ones. Original accounts and existing observations are READ ONLY.
"""
from __future__ import annotations

import argparse
import csv
from datetime import datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import time

from .core import IST
from .gemini_stage5_capture import capture, CaptureError, _read as ledger_read
from .gemini_stage5_observer import observe
from .gemini_stage5_parallel_compose import verified_study, _safe
from .gemini_costs_stage5 import D, rup
from .private_files import write_private_new


class ParallelObservationError(ValueError):
    pass


def fail(reason):
    raise ParallelObservationError(reason)


def _restrict_private_file(path):
    if os.name != "nt":
        path.chmod(0o600)
        return
    try:
        identity=subprocess.run(
            ["whoami","/user","/fo","csv","/nh"],
            check=True,capture_output=True,text=True,
            encoding="utf-8",errors="replace",timeout=5)
        sid=next(csv.reader(identity.stdout.splitlines()))[-1]
        if not re.fullmatch(r"S-1-[0-9-]+",sid):
            fail("F11_PRIVATE_OUTPUT_ACCOUNT_ID_UNAVAILABLE")
        subprocess.run(
            ["icacls",str(path),"/inheritance:r","/grant:r",
             f"*{sid}:(F)","*S-1-5-18:(F)","*S-1-5-32-544:(F)"],
            check=True,capture_output=True,text=True,
            encoding="utf-8",errors="replace",timeout=10)
    except (OSError,ValueError,subprocess.SubprocessError,StopIteration) as exc:
        raise ParallelObservationError(
            "F11_PRIVATE_OUTPUT_ACL_RESTRICTION_FAILED") from exc


def _new_file(path, doc):
    content=(json.dumps(doc,sort_keys=True,indent=2,allow_nan=False)+"\n").encode("utf8")
    fd=os.open(path,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
    try:
        with os.fdopen(fd,"wb") as destination:
            destination.write(content)
        _restrict_private_file(Path(path))
    except Exception:
        Path(path).unlink(missing_ok=True)
        raise
    return sha256(content).hexdigest()


def _previous(path,study_id):
    if path is None:
        return None
    path=_safe(path)
    if not path.is_file() or path.stat().st_size > 100_000_000:
        fail("F11_PREVIOUS_SNAPSHOT_MISSING_OR_OVERSIZED")
    try:
        record=json.loads(path.read_text(encoding="utf8"))
    except (OSError,ValueError,UnicodeError) as exc:
        raise ParallelObservationError("F11_PREVIOUS_OBSERVATION_INVALID") from exc
    if (not isinstance(record,dict) or
            record.get("study_identity_sha256") != study_id or
            record.get("mode") != "PAPER_ONLY"):
        fail("F11_REFUSE_OBSERVATION_FROM_UNRELATED_STUDY")
    return record


def compare_marked_equity(report,capital):
    """DESCRIPTIVE same-capital comparison, never trading-edge certification.

    Existing Stage5 internal marks may be stale or unverified, and the two
    simulations do not share a funded account. No Sharpe, p-values,
    profitability claim or contract-note reconciliation is inferred.
    """
    if not isinstance(report,dict) or set(report.get("profiles",{}))!={
            "baseline","gemini"}:
        fail("F11_SIX_PROFILE_COMPARISON_INCOMPLETE")
    by_horizon={}
    for horizon in ("intraday","swing","positional"):
        baseline=report["profiles"]["baseline"][horizon]
        candidate=report["profiles"]["gemini"][horizon]
        b=rup(D(baseline["marked_equity_inr"]))
        g=rup(D(candidate["marked_equity_inr"]))
        by_horizon[horizon]={
            "baseline_marked_equity_inr":float(b),
            "gemini_marked_equity_inr":float(g),
            "gemini_minus_baseline_inr":float(rup(g-b)),
            "baseline_complete_trades":baseline[
                "completed_flat_to_flat_trades_with_proof"],
            "gemini_complete_trades":candidate[
                "completed_flat_to_flat_trades_with_proof"],
            "marked_equity_is_not_a_verified_fill_or_a_profit_claim":True,
        }
    aggregate_b=sum((
        D(by_horizon[h]["baseline_marked_equity_inr"])
        for h in by_horizon),D(0))
    aggregate_g=sum((
        D(by_horizon[h]["gemini_marked_equity_inr"])
        for h in by_horizon),D(0))
    return {
        "mode":"PAPER_ONLY",
        "comparison":"TWO_SEPARATELY_FUNDED_RESEARCH_SIMULATIONS",
        "equal_paper_capital_per_profile_inr":float(rup(D(capital))),
        "by_horizon":by_horizon,
        "baseline_total_marked_equity_inr":float(rup(aggregate_b)),
        "gemini_total_marked_equity_inr":float(rup(aggregate_g)),
        "gemini_minus_baseline_marked_equity_inr":float(rup(
            aggregate_g-aggregate_b)),
        "same_cost_model_and_realized_execution_NOT_INDEPENDENTLY_VERIFIED":True,
        "net_outperformance_NOT_CLAIMED":True,
        "mark_freshness_and_source_QA_REQUIRED":True,
    }


def once(study_root,output_dir,*,previous=None,now=None,
         include_replay_journals=False):
    root,manifest=verified_study(study_root)
    target=_safe(output_dir)
    if not target.is_dir():
        fail("F11_PRIVATE_EXISTING_OUTPUT_DIRECTORY_REQUIRED")
    # The study identity is fixed at creation. No previous observation with
    # equal-sized capital but a DIFFERENT sandbox may join the series.
    marker=(root/"parallel-paper-study.json").read_bytes()
    study_id=sha256(marker).hexdigest()
    older=_previous(previous,study_id)
    at=now or datetime.now(IST)
    if at.tzinfo is None or at.utcoffset() is None:
        fail("F11_TIMEZONE_AWARE_OBSERVATION_CLOCK_REQUIRED")
    snapshot, hashes=capture(
        manifest,previous=older,now=at,
        include_replay_journals=include_replay_journals,
        classification_roots={label: root / label for label in ("baseline", "gemini")})
    # Re-read all original bytes to detect an account changed *after*
    # its own read but before finishing the last of the six accounts.
    for label,accounts in manifest["accounts"].items():
        for horizon,path in accounts.items():
            _, rechecked=ledger_read(path)
            if rechecked!=hashes[label][horizon]:
                fail("F11_SIX_ACCOUNT_SNAPSHOT_CHANGED_DURING_CAPTURE")
    snapshot["study_identity_sha256"]=study_id
    report=observe(snapshot)
    report["study_identity_sha256"]=study_id
    report["six_source_ledger_sha256"]=hashes
    report["observer_did_not_start_or_control_any_workers"]=True
    report["not_a_simultaneous_exchange_price_snapshot"]=True
    report["marked_equity_comparison"]=compare_marked_equity(
        report,manifest["capital_inr"])
    timestamp=at.astimezone(IST).strftime("%Y%m%dT%H%M%S%f")
    source_path=target/("f11-capture-"+timestamp+".json")
    summary_path=target/("f11-summary-"+timestamp+".json")
    if (source_path.exists() or summary_path.exists() or
            source_path.is_symlink() or summary_path.is_symlink()):
        fail("F11_REFUSE_REPLACE_EXISTING_PAPER_OBSERVATION")
    created=[]
    try:
        source_hash=_new_file(source_path,snapshot)
        created.append(source_path)
        report["source_capture_sha256"]=source_hash
        _new_file(summary_path,report)
        created.append(summary_path)
    except Exception:
        # Only own newly created observation outputs may be removed.
        for path in created:
            path.unlink(missing_ok=True)
        raise
    return {
        "status":"F11_SIX_REAL_PAPER_ACCOUNT_OBSERVATIONS_CAPTURED",
        "mode":"PAPER_ONLY",
        "source_capture_file":str(source_path),
        "summary_file":str(summary_path),
        "source_capture_sha256":source_hash,
        "study_identity_sha256":study_id,
        "observation_count":report["observations"],
        "sample_progress":report["sample_progress"],
        "worker_health_not_certified_by_observation":True,
        "existing_accounts_modified":False,
    }


def run(study_root,output_dir,*,initial_previous=None,
        interval_minutes=1440,max_observations=None):
    if (type(interval_minutes) is not int or
            not 60<=interval_minutes<=1440 or
            max_observations is not None and (
                type(max_observations) is not int or max_observations<1)):
        fail("F11_OBSERVATION_INTERVAL_OR_RUN_LIMIT_INVALID")
    last=initial_previous
    done=0
    while max_observations is None or done<max_observations:
        receipt=once(study_root,output_dir,previous=last)
        print(json.dumps({
            "status":receipt["status"],
            "observation_count":receipt["observation_count"],
            "source_capture_file":receipt["source_capture_file"],
            "paper_only":True},sort_keys=True),flush=True)
        last=receipt["source_capture_file"]
        done+=1
        if max_observations is None or done<max_observations:
            time.sleep(interval_minutes*60)
    return {"status":"F11_PAPER_OBSERVATION_RUN_COMPLETED",
            "snapshots_taken":done,
            "last_source_capture_file":last,"mode":"PAPER_ONLY"}


def main(argv=None):
    cli=argparse.ArgumentParser(
        description="F11 actual six-account paper snapshot observer, no orders")
    cli.add_argument("command",choices=("once","run"))
    cli.add_argument("--study-root",required=True)
    cli.add_argument("--output-dir",required=True)
    cli.add_argument("--previous")
    cli.add_argument("--include-replay-journals",action="store_true")
    cli.add_argument("--interval-minutes",type=int,default=1440)
    cli.add_argument("--max-observations",type=int)
    args=cli.parse_args(argv)
    if args.command=="once":
        data=once(args.study_root,args.output_dir,
                  previous=args.previous,
                  include_replay_journals=args.include_replay_journals)
        print(json.dumps(data,indent=2,sort_keys=True))
    else:
        if args.include_replay_journals:
            fail("F11_CONTINUOUS_EXPORT_OF_PRIVATE_RAW_ORDER_JOURNALS_DISABLED")
        data=run(args.study_root,args.output_dir,
                 initial_previous=args.previous,
                 interval_minutes=args.interval_minutes,
                 max_observations=args.max_observations)
        print(json.dumps(data,indent=2,sort_keys=True))
    return 0


if __name__=="__main__":
    raise SystemExit(main())
