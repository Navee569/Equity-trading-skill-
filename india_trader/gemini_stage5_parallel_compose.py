"""F11: explicit-only Docker Compose launcher for two isolated PAPER studies.

Reuses the existing full paper-trading Compose graph, preserving verified
NSE membership, quotes, protective monitors and the same market clocks.
Each profile's Docker project and /app/trader volume is physically separate.
Does not start, stop or modify ANY project until explicit operator approval.
"""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess

from .strategy_contracts import LEGACY, CANDIDATES
from .gemini_costs_stage5 import D, rup
from .gemini_stage5_capture import _read as read_ledger
from .overnight_settings import load as load_overnight
from .private_files import write_private_new

HORIZONS = ("intraday", "swing", "positional")
PROFILES = {"baseline": LEGACY, "gemini": CANDIDATES}
KIND = "ISOLATED_SIX_LEDGER_BASELINE_GEMINI_STUDY"
BUILD_ROOT = Path(__file__).resolve().parents[1]
# Pin the exact reviewed source Compose graph. If new production services
# appear in that file later, F11 must be reviewed again to ensure NONE
# can inherit the production image tag or host data volumes.
SOURCE_SERVICES = frozenset((
    "session_runtime","database","orchestrator","nifty500_refresh",
    "macro_source",
    "market_stream","scanner","committee","paper","swing_monitor",
    "positional_monitor","overnight","positional_evidence",
    "swing_corporate_preopen","intraday_orb_preselect","universe",
    "notifications","backend","frontend","maintenance",
))


class ParallelWorkerError(ValueError):
    pass


def fail(reason):
    raise ParallelWorkerError(reason)


def _safe(path):
    path = Path(path).expanduser().absolute()
    if any(part.is_symlink() for part in (path, *path.parents)):
        fail("F11_SYMLINKED_PATH_UNSAFE")
    return path


def _read(path, limit=65536):
    path = _safe(path)
    if not path.is_file() or not 0 < path.stat().st_size <= limit:
        fail("F11_MISSING_OR_OVERSIZED_STUDY_SOURCE")
    try:
        doc = json.loads(path.read_text(encoding="utf8"))
    except (OSError, UnicodeError, ValueError) as exc:
        raise ParallelWorkerError("F11_INVALID_STUDY_JSON") from exc
    if not isinstance(doc, dict):
        fail("F11_STUDY_DOCUMENT_NOT_AN_OBJECT")
    return doc


def _account(root, label, horizon):
    if horizon == "intraday":
        return root / label / "trader/state/paper-lifecycle.json"
    return root / label / "trader/state/overnight" / horizon / "ledger.json"


def verified_study(study_root):
    """Only a newly prepared six-ledger study can be started, NEVER a VM root."""
    root = _safe(study_root)
    marker = _read(root / "parallel-paper-study.json")
    manifest_file = root / "six-paper-ledgers-manifest.json"
    manifest = _read(manifest_file)
    if (set(marker) != {
            "schema", "mode", "study_kind", "study_root",
            "manifest_sha256", "profile_versions", "workers_started_during_preparation",
            "worker_activation"} or
            marker["schema"] != 1 or marker["mode"] != "PAPER_ONLY" or
            marker["study_kind"] != KIND or
            marker["study_root"] != str(root.resolve()) or
            marker["profile_versions"] != PROFILES or
            marker["workers_started_during_preparation"] is not False or
            marker["worker_activation"] != "REQUIRES_F11_EXPLICIT_COMMAND" or
            marker["manifest_sha256"] !=
            sha256(manifest_file.read_bytes()).hexdigest()):
        fail("F11_UNVERIFIED_OR_NONISOLATED_STUDY_MARKER")
    if (set(manifest) != {
            "mode", "capital_inr", "sleeves_inr", "accounts"} or
            manifest["mode"] != "PAPER_ONLY" or
            not isinstance(manifest["sleeves_inr"], dict) or
            set(manifest["sleeves_inr"]) != set(HORIZONS) or
            not isinstance(manifest["accounts"], dict) or
            set(manifest["accounts"]) != set(PROFILES)):
        fail("F11_INCOMPLETE_SIX_PAPER_LEDGER_MANIFEST")
    total = rup(D(manifest["capital_inr"]))
    sleeves = {h: rup(D(manifest["sleeves_inr"][h])) for h in HORIZONS}
    if (total < 3000 or total != sum(sleeves.values()) or
            any(amount < 1000 for amount in sleeves.values())):
        fail("F11_DOUBLE_SPENT_OR_INVALID_PAPER_CAPITAL")
    paths = []
    inodes = []
    for label, versions in PROFILES.items():
        if (not isinstance(manifest["accounts"][label], dict) or
                set(manifest["accounts"][label]) != set(HORIZONS)):
            fail("F11_MISSING_PAPER_SLEEVE")
        root_profile = _safe(root / label)
        lifecycle = _read(root_profile / "trader/settings/paper_lifecycle.json")
        engine = _read(root_profile / "trader/settings/market_engine.json")
        if (lifecycle.get("mode") != "PAPER_ONLY" or
                lifecycle.get("ai_debate_enabled") is not False or
                lifecycle.get("intraday_strategy_version") != versions["intraday"] or
                engine.get("intraday_strategy_version") != versions["intraday"]):
            fail("F11_INTRADAY_PROFILE_OR_AI_SWITCH_INVALID")
        cfg = load_overnight(root_profile)
        if (cfg.get("mode") != "PAPER_ONLY" or
                cfg.get("ai_veto_enabled") is not False or
                cfg.get("monitor_stops") is not True or
                cfg.get("universe_enabled") is not True or
                cfg.get("automation_enabled") is not True or
                any(cfg[h]["enabled"] is not True for h in
                    ("swing", "positional"))):
            fail("F11_OVERNIGHT_PAPER_PROTECTION_OR_SCAN_DISABLED")
        for horizon in HORIZONS:
            expected = _account(root, label, horizon)
            real = _safe(manifest["accounts"][label][horizon])
            if real != expected or real.resolve() != expected.resolve():
                fail("F11_LEDGER_NOT_WITHIN_PROPER_NEW_SANDBOX")
            ledger, _ = read_ledger(real)
            if (ledger.get("mode") != "PAPER_ONLY" or
                    ledger.get("orders_possible") is not False or
                    ledger.get("active_strategy_version") != versions[horizon] or
                    rup(D(ledger.get("initial_capital_inr"))) != sleeves[horizon] or
                    (horizon == "intraday" and
                     ledger.get("account_kind") == "OVERNIGHT_PAPER") or
                    (horizon != "intraday" and
                     (ledger.get("account_kind") != "OVERNIGHT_PAPER" or
                      ledger.get("overnight_strategy") != horizon))):
                fail("F11_PAPER_ACCOUNT_VERSION_OR_CAPITAL_MISMATCH")
            st = real.stat()
            paths.append(real)
            inodes.append((st.st_dev, st.st_ino))
    if len(set(paths)) != 6 or len(set(inodes)) != 6:
        fail("F11_ONE_PAPER_LEDGER_SHARED_ACROSS_PROFILES")
    return root, manifest


def project(root, label):
    if label not in PROFILES:
        fail("F11_UNKNOWN_PROFILE")
    unique = sha256(str(root.resolve()).encode("utf8")).hexdigest()[:12]
    return "gpaper-" + unique + "-" + label


def override_path(root, label):
    return root / ("f11-" + label + ".override.json")


def override(root, label):
    if label not in PROFILES:
        fail("F11_UNKNOWN_PROFILE")
    # Compose accepts JSON documents as YAML. No PyYAML dependency.
    # Crucially also override EVERY original fixed image name. Building
    # a study must never retag day-trader-india-paper:stage7, which the
    # current deployed compose.yaml may still use on a future restart.
    tag = project(root,label)
    services = {
        role:{"image":tag+("-frontend:f11" if role=="frontend" else
                            "-backend:f11")}
        for role in SOURCE_SERVICES
    }
    services["frontend"]["profiles"]=["ui"]
    services["backend"]["profiles"]=["ui"]
    services["committee"]["profiles"]=["disabled-ai"]
    services["positional_evidence"]["profiles"]=(
        ["candidate-data"] if label=="gemini" else
        ["baseline-unused-candidate-data"])
    services["intraday_orb_preselect"]["profiles"]=(
        ["candidate-data"] if label=="gemini" else
        ["baseline-unused-candidate-data"])
    # All /app/trader paths of the isolated project refer to ONE new
    # profile-specific bind-backed Docker volume, never the production
    # project volume or the other profile's paper account.
    return {
        "name":tag,
        "services":services,
        "volumes":{
            "trader_data":{
                "driver":"local",
                "driver_opts":{
                    "type":"none","o":"bind",
                    "device":str((root/label/"trader").resolve()),
                },
            },
        },
    }

def base_compose(path):
    base = _safe(path)
    if (base.name != "compose.yaml" or not base.is_file() or
            base.stat().st_size > 262144):
        fail("F11_ORIGINAL_COMPOSE_GRAPH_NOT_AVAILABLE")
    body = base.read_text(encoding="utf8")
    # Deliberately fail closed if the original source Compose adds a new
    # worker: an unknown service could retain a fixed production image.
    lines=body.splitlines()
    try:
        first=lines.index("services:")
    except ValueError as exc:
        raise ParallelWorkerError("F11_SOURCE_COMPOSE_SERVICES_MISSING") from exc
    declared=set()
    for line in lines[first+1:]:
        if line and not line.startswith(" ") and not line.startswith("#"):
            break
        if line.startswith("  ") and not line.startswith("    ") and (
                line.endswith(":") and line.strip()!="-"):
            declared.add(line.strip()[:-1])
    if declared != SOURCE_SERVICES:
        fail("F11_UNEXPECTED_PRODUCTION_SERVICE_REQUIRES_IMAGE_ISOLATION_REVIEW")
    for required in (
        "name: day-trader-india-paper", "  trader_data:",
        "  session_runtime:", "  market_stream:", "  macro_source:", "  scanner:",
        "  paper:", "  overnight:", "  universe:", "  swing_monitor:",
        "  positional_monitor:", "  intraday_orb_preselect:",
        "  positional_evidence:"):
        if required not in body:
            fail("F11_UNEXPECTED_SOURCE_WORKER_COMPOSE_GRAPH")
    return base


def plan(study_root, compose_path):
    root, manifest = verified_study(study_root)
    source = base_compose(compose_path)
    profiles = []
    for label, versions in PROFILES.items():
        argv = [
            "docker", "compose", "--project-directory", str(BUILD_ROOT),
            "--project-name", project(root,label),
            "-f", str(source), "-f", str(override_path(root,label))]
        if label == "gemini":
            argv += ["--profile", "candidate-data"]
        argv += ["up", "-d", "--build"]
        profiles.append({
            "profile": label, "project": project(root,label),
            "ledger_root": str(root/label/"trader"),
            "compose_override": str(override_path(root,label)),
            "command_for_explicit_operator_review": argv,
            "active_strategy_versions": versions,
        })
    return {
        "status": "F11_SIX_ACCOUNT_PAPER_WORKER_PLAN_ONLY",
        "paper_only": True, "started": False,
        "capital_per_independent_profile_inr": manifest["capital_inr"],
        "sleeves_per_profile_inr": manifest["sleeves_inr"],
        "independent_parallel_profiles": profiles,
        "no_deployed_accounts_touched": True,
        "source_and_monitor_readiness_not_yet_verified": True,
        "warning": "Two independent Upstox/NSE feeds can double API usage",
    }


def generate(study_root, compose_path):
    result = plan(study_root,compose_path)
    root=Path(study_root).expanduser().absolute()
    paths=[override_path(root,l) for l in PROFILES]
    if any(path.exists() or path.is_symlink() for path in paths):
        fail("F11_ALREADY_GENERATED_PLAN_REFUSE_OVERWRITE")
    created=[]
    try:
        for label,path in zip(PROFILES,paths):
            content=json.dumps(override(root,label),indent=2,sort_keys=True)+"\n"
            created.append(path)
            write_private_new(path,content.encode("utf8"))
    except Exception:
        for path in created:
            path.unlink(missing_ok=True)
        raise
    return {**result, "status":"F11_ISOLATED_COMPOSE_PLANS_CREATED",
            "created_overrides":[str(p) for p in paths]}


def compose_argv(root, source, label, *command):
    argv=[
        "docker","compose","--project-directory",str(BUILD_ROOT),
        "--project-name",project(root,label),
        "-f",str(source),"-f",str(override_path(root,label))]
    if label=="gemini":
        argv+=["--profile","candidate-data"]
    return argv+list(command)


def docker(root,source,label,*command):
    return subprocess.run(
        compose_argv(root,source,label,*command),
        cwd=source.parent,check=False,capture_output=True,
        text=True,encoding="utf-8",errors="replace",timeout=300)


def check_overrides(root):
    for label in PROFILES:
        saved=_read(override_path(root,label),32768)
        if saved != override(root,label):
            fail("F11_COMPOSE_PLAN_TAMPERED_OR_POINTS_TO_OTHER_DATA")


def start(study_root,compose_path,*,confirmed=False,quota_accepted=False):
    if not (confirmed and quota_accepted):
        fail("F11_REQUIRES_EXPLICIT_SANDBOX_START_AND_API_QUOTA_APPROVAL")
    proposal=plan(study_root,compose_path)
    root=Path(study_root).expanduser().absolute()
    source=base_compose(compose_path)
    check_overrides(root)
    for label in PROFILES:
        try:
            result=docker(root,source,label,"ps","--all","--format","json")
        except (OSError,subprocess.TimeoutExpired) as exc:
            raise ParallelWorkerError("F11_DOCKER_PRESTART_CHECK_UNAVAILABLE") from exc
        if result.returncode!=0 or result.stdout.strip() not in ("","[]"):
            fail("F11_COMPOSE_PROJECT_ALREADY_RUNNING_OR_UNVERIFIABLE")
        # A stale named volume can survive 'docker compose down' and point
        # to an unrelated old host directory. Never bind that volume to
        # a newly claimed six-account study by accident.
        volume=project(root,label)+"_trader_data"
        try:
            existing=subprocess.run(
                ["docker","volume","inspect",volume],
                cwd=source.parent,check=False,capture_output=True,
                text=True,encoding="utf-8",errors="replace",timeout=30)
        except (OSError,subprocess.TimeoutExpired) as exc:
            raise ParallelWorkerError(
                "F11_DOCKER_VOLUME_OWNERSHIP_CHECK_UNAVAILABLE") from exc
        if existing.returncode==0:
            fail("F11_EXISTING_DOCKER_VOLUME_REQUIRES_MANUAL_AUDIT")
        if (existing.returncode!=1 or
                not any(note in existing.stderr.lower() for note in (
                    "no such volume","not found"))):
            fail("F11_DOCKER_VOLUME_OWNERSHIP_CHECK_UNVERIFIABLE")
    launched=[]
    try:
        for label in PROFILES:
            launched.append(label)
            result=docker(root,source,label,"up","-d","--build")
            if result.returncode!=0:
                fail("F11_ISOLATED_PAPER_PROJECT_START_FAILED")
    except Exception:
        # Never delete volume or source accounts. Fail closed after partial
        # launch; only this invocation's project processes are stopped.
        for label in reversed(launched):
            try:
                docker(root,source,label,"stop")
            except (OSError,subprocess.TimeoutExpired):
                pass
        raise
    return {
        "status":"F11_BOTH_PAPER_PROJECTS_STARTED_HEALTH_UNVERIFIED",
        "paper_only":True,"started_projects":[project(root,l) for l in PROFILES],
        "live_trading_authorized":False,
        "independent_market_data_and_protective_health_must_be_checked":True,
        "existing_account_balances_and_trades_not_migrated":True,
    }


def status(study_root,compose_path):
    root,_=verified_study(study_root)
    source=base_compose(compose_path)
    projects=[]
    for label in PROFILES:
        filename=override_path(root,label)
        if not filename.is_file():
            projects.append({"profile":label,"status":"NOT_CONFIGURED"})
            continue
        if _read(filename,32768)!=override(root,label):
            projects.append({"profile":label,"status":"UNTRUSTED_OVERRIDE"})
            continue
        try:
            output=docker(root,source,label,"ps","--all","--format","json")
        except (OSError,subprocess.TimeoutExpired):
            projects.append({
                "profile":label,"status":"DOCKER_UNAVAILABLE",
                "market_and_monitor_ready":False})
            continue
        if output.returncode!=0:
            projects.append({
                "profile":label,"status":"DOCKER_UNAVAILABLE",
                "market_and_monitor_ready":False})
            continue
        try:
            # Docker Compose v2 uses one JSON object per line; some
            # versions return a single JSON array. Never infer healthy
            # monitors from missing fields.
            raw=output.stdout.strip()
            if not raw:
                containers=[]
            elif raw.startswith("["):
                containers=json.loads(raw)
            else:
                containers=[json.loads(line) for line in raw.splitlines()
                            if line.strip()]
            if not isinstance(containers,list) or any(
                    not isinstance(x,dict) for x in containers):
                raise ValueError("bad Docker ps envelope")
        except (ValueError,TypeError,KeyError):
            projects.append({
                "profile":label,"status":"DOCKER_HEALTH_SCHEMA_UNVERIFIED",
                "market_and_monitor_ready":False})
            continue
        required={
            "database","orchestrator","session_runtime","market_stream",
            "macro_source",
            "nifty500_refresh","scanner","paper","overnight","universe",
            "swing_monitor","positional_monitor","swing_corporate_preopen",
        }
        if label=="gemini":
            required.update(("positional_evidence","intraday_orb_preselect"))
        # A prior .git-free source-copy Compose invocation may have left
        # containers with the same project/service labels but a hash-prefixed
        # name. Compose reports both under `ps --all`; choose only containers
        # created from this exact source Compose file and this exact override.
        # Names are hash-prefixed when a stale duplicate already owns the
        # canonical name, so the Compose config-files label is authoritative.
        project_name=project(root,label)
        expected_config_label=(
            "com.docker.compose.project.config_files="+
            f"{source.resolve()},{override_path(root,label).resolve()}")
        entries={}
        for record in containers:
            service=record.get("Service")
            if not isinstance(service,str):
                continue
            labels=record.get("Labels","")
            if (record.get("Project")==project_name and
                    isinstance(labels,str) and
                    expected_config_label in labels):
                entries[service]=record
        absent=sorted(required-set(entries))
        unhealthy=sorted(name for name in required&set(entries)
                         if str(entries[name].get("State","")).lower()
                         != "running" or
                         str(entries[name].get("Health","")).lower()
                         == "unhealthy")
        # Service running is not equivalent to an NSE publisher audit,
        # independent bid/ask truth, or verified protective health.
        projects.append({
            "profile":label,
            "status":("WORKERS_RUNNING_SOURCE_READINESS_UNVERIFIED"
                      if not absent and not unhealthy else
                      "WORKERS_MISSING_OR_STOPPED"),
            "required_workers":len(required),
            "present_workers":len(required)-len(absent),
            "missing_workers":absent,
            "stopped_or_unhealthy_workers":unhealthy,
            "market_and_monitor_ready":False,
            "independent_data_proof_required":True,
        })
    return {"status":"F11_WORKER_CONTAINER_STATUS_NOT_TRADE_READINESS",
            "mode":"PAPER_ONLY","projects":projects}


def main(argv=None):
    p=argparse.ArgumentParser(description="F11 isolated six-ledger paper worker launcher")
    p.add_argument("command",choices=("plan","generate","start","status"))
    p.add_argument("--study-root",required=True)
    p.add_argument("--source-compose",default="compose.yaml")
    p.add_argument("--start-paper-workers",action="store_true")
    p.add_argument("--accept-double-data-source-load",action="store_true")
    a=p.parse_args(argv)
    if a.command=="start":
        result=start(a.study_root,a.source_compose,
                     confirmed=a.start_paper_workers,
                     quota_accepted=a.accept_double_data_source_load)
    elif a.command=="generate":
        result=generate(a.study_root,a.source_compose)
    elif a.command=="status":
        result=status(a.study_root,a.source_compose)
    else:
        result=plan(a.study_root,a.source_compose)
    print(json.dumps(result,sort_keys=True,indent=2,allow_nan=False))
    return 0


if __name__=="__main__":
    raise SystemExit(main())
