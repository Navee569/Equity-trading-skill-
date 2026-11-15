"""Stage 5: explicitly create TWO independent offline paper research workspaces.

This tool never reads, copies, resets or edits deployment portfolios. It
creates six NEW empty, simulated paper ledgers under a previously nonexistent
destination. No orders run until the operator starts the existing paper
workers separately in each workspace with their existing data prerequisites.
"""
from __future__ import annotations

from decimal import Decimal
from pathlib import Path
import shutil
import argparse
import json
import os
import hashlib

from .gemini_costs_stage5 import D, rup
from .strategy_contracts import LEGACY, CANDIDATES, contract
from .paper_lifecycle import (
    _blank, _save, load_config, LifecycleError)
from .overnight_paper import (
    initialize as overnight_initialize,
    activate_swing_donchian, activate_positional_momentum)

HORIZONS = ("intraday","swing","positional")


class ParallelSetupError(ValueError):
    pass


def _exclusive_json(path, value):
    path.parent.mkdir(parents=True,exist_ok=True)
    descriptor = os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(descriptor,"w",encoding="utf8") as writer:
        writer.write(json.dumps(value,indent=2,sort_keys=True)+"\n")


def prepare(destination, template_path, capital, sleeves, *, explicit=False):
    if not explicit:
        raise ParallelSetupError("EXPLICIT_NEW_PAPER_SANDBOX_APPROVAL_REQUIRED")
    output=Path(destination).expanduser()
    if (not output.is_absolute() or output.exists() or output.is_symlink() or
            any(parent.is_symlink() for parent in output.parents)):
        raise ParallelSetupError("DESTINATION_MUST_BE_NEW_ABSOLUTE_NON_SYMLINK")
    if not isinstance(sleeves,dict) or set(sleeves)!=set(HORIZONS):
        raise ParallelSetupError("MISSING_THREE_EXPLICIT_PAPER_ALLOCATIONS")
    amounts={h:rup(D(sleeves[h])) for h in HORIZONS}
    total=rup(D(capital))
    if (not 3000<=total<=100000000 or
            any(v<1000 for v in amounts.values()) or
            sum(amounts.values())!=total):
        raise ParallelSetupError("ISOLATED_PAPER_SLEEVES_MUST_SUM_TO_CAPITAL")
    template=Path(template_path).expanduser()
    if not template.is_file() or template.is_symlink():
        raise ParallelSetupError("PAPER_CONFIG_TEMPLATE_MISSING")
    try:
        cfg=json.loads(template.read_text(encoding="utf8"))
    except (OSError,ValueError,UnicodeError) as exc:
        raise ParallelSetupError("INVALID_PAPER_CONFIG_TEMPLATE") from exc
    if cfg.get("mode")!="PAPER_ONLY":
        raise ParallelSetupError("REFUSE_NON_PAPER_TEMPLATE")
    # Validate BOTH intraday configurations BEFORE writing any filesystem
    # changes. No old cost schedules or strategy IDs are rewritten.
    variants={}
    for label, profile in (("baseline",LEGACY),("gemini",CANDIDATES)):
        configured=dict(cfg)
        configured["initial_capital_inr"]=float(amounts["intraday"])
        configured["intraday_strategy_version"]=profile["intraday"]
        configured["ai_debate_enabled"]=False
        if label=="gemini":
            configured["max_open_positions"]=min(2,configured["max_open_positions"])
        try:
            # Validate source constraints without touching an original
            # lifecycle config. The ordinary workers still validate again.
            from .paper_costs import validate_schedule, estimated_roundtrip
            from .risk_manager import limits
            validate_schedule(configured["cost_schedule"])
            if (configured["mode"]!="PAPER_ONLY" or
                    D(configured["risk_fee_buffer_inr"]) <
                    estimated_roundtrip(configured["cost_schedule"],
                                        configured["risk_limits"]["max_order_inr"])):
                raise ParallelSetupError("FEE_BUFFER_BELOW_CONFIGURED_MAX_ORDER")
            limits({**configured["risk_limits"],"paper":True,
                    "budget_inr":configured["initial_capital_inr"],
                    "slippage_bps_per_side":configured["slippage_bps_per_side"],
                    "fee_buffer_inr":configured["risk_fee_buffer_inr"]})
        except (KeyError,TypeError,ValueError) as exc:
            raise ParallelSetupError("TEMPLATE_RISK_OR_FEE_VALIDATION_FAILED") from exc
        variants[label]=configured
    if not output.parent.is_dir():
        raise ParallelSetupError("ISOLATED_DESTINATION_PARENT_NOT_FOUND")
    output.mkdir(parents=False,exist_ok=False,mode=0o700)
    paths={}
    try:
        for label,profile in (("baseline",LEGACY),("gemini",CANDIDATES)):
            root=output/label
            root.mkdir(mode=0o700)
            state_path=root/"trader/state/paper-lifecycle.json"
            state_path.parent.mkdir(parents=True,exist_ok=True)
            config_path=root/"trader/settings/paper_lifecycle.json"
            engine_path=root/"trader/settings/market_engine.json"
            _exclusive_json(config_path,variants[label])
            _exclusive_json(engine_path,
                            {"intraday_strategy_version":profile["intraday"]})
            state=_blank({"initial_capital_inr":float(amounts["intraday"])})
            state["active_strategy_version"]=profile["intraday"]
            state["active_policy_versions"]=contract("intraday",profile["intraday"])
            _save(state_path,state)
            overnight_initialize(root,"swing",float(amounts["swing"]))
            overnight_initialize(root,"positional",float(amounts["positional"]))
            if label=="gemini":
                activate_swing_donchian(root)
                activate_positional_momentum(root)
            paths[label]={
                "intraday":str(state_path),
                "swing":str(root/"trader/state/overnight/swing/ledger.json"),
                "positional":str(root/"trader/state/overnight/positional/ledger.json"),
            }
        manifest={"mode":"PAPER_ONLY","capital_inr":float(total),
                  "sleeves_inr":{h:float(amounts[h]) for h in HORIZONS},
                  "accounts":paths}
        manifest_file=output/"six-paper-ledgers-manifest.json"
        _exclusive_json(manifest_file,manifest)
        # F11 safety marker: only a NEW, deliberately created sandbox can
        # become a two-profile worker study. Existing deployment folders
        # without this matching manifest binding cannot be auto-enrolled.
        _exclusive_json(output/"parallel-paper-study.json",{
            "schema":1,"mode":"PAPER_ONLY",
            "study_kind":"ISOLATED_SIX_LEDGER_BASELINE_GEMINI_STUDY",
            "study_root":str(output.resolve()),
            "manifest_sha256":hashlib.sha256(
                manifest_file.read_bytes()).hexdigest(),
            "profile_versions":{"baseline":LEGACY,"gemini":CANDIDATES},
            "workers_started_during_preparation":False,
            "worker_activation":"REQUIRES_F11_EXPLICIT_COMMAND",
        })
    except Exception:
        # The destination was verified nonexistent and we start NO workers.
        # No operator account or pre-existing data can be inside it.
        shutil.rmtree(output)
        raise
    return {
        "status":"NEW_EMPTY_ISOLATED_PAPER_SANDBOXES_CREATED_NO_WORKERS_STARTED",
        "mode":"PAPER_ONLY","six_account_manifest":
            str(output/"six-paper-ledgers-manifest.json"),
        "capital_per_independent_comparison_profile_inr":float(total),
        "existing_portfolios_modified":False,
        "workers_started":False,
        "sandbox_study_marker":str(output/"parallel-paper-study.json"),
        "notes":["New standalone replay observation only; NOT deployment",
                 "Run each worker against its own root and settings after Codex QA",
                 "Historical perf cannot be inferred from brand new ledgers"],
    }


def main(argv=None):
    parser=argparse.ArgumentParser(description="Prepare isolated Stage5 paper accounts")
    parser.add_argument("--new-destination",required=True)
    parser.add_argument("--lifecycle-template",required=True)
    parser.add_argument("--total",type=str,required=True)
    parser.add_argument("--intraday",type=str,required=True)
    parser.add_argument("--swing",type=str,required=True)
    parser.add_argument("--positional",type=str,required=True)
    parser.add_argument("--create-new-sandboxes",action="store_true")
    args=parser.parse_args(argv)
    report=prepare(args.new_destination,args.lifecycle_template,args.total,
                   {"intraday":args.intraday,"swing":args.swing,
                    "positional":args.positional},
                   explicit=args.create_new_sandboxes)
    print(json.dumps(report,indent=2,sort_keys=True))
    return 0


if __name__=="__main__":
    raise SystemExit(main())
