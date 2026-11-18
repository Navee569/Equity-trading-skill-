"""F11 new PAPER-only comparison worker isolation tests; delegated to Codex.

No tests contact Docker/NSE/Upstox, activate real workers or touch production
paper accounts. Docker command execution is replaced by a mock.
"""
from copy import deepcopy
from datetime import datetime, timedelta
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest

from india_trader.core import IST
from india_trader.strategy_contracts import LEGACY, CANDIDATES
from india_trader.gemini_stage5_parallel_prepare import prepare
from india_trader.gemini_stage5_parallel_compose import (
    verified_study, plan, generate, start, status, project, override,
    ParallelWorkerError)
from india_trader.gemini_stage5_parallel_observe import (
    once, run, ParallelObservationError)

SOURCE = Path(__file__).resolve().parents[1]
COMPOSE = SOURCE/"compose.yaml"
TEMPLATE = SOURCE/"examples"/"paper_lifecycle_config.json"
SLEEVES={"intraday":30000,"swing":35000,"positional":35000}


def study(tmp_path):
    destination=tmp_path/"new-isolated-study"
    result=prepare(destination,TEMPLATE,100000,dict(SLEEVES),explicit=True)
    assert result["workers_started"] is False
    return destination


def hashes(root):
    output={}
    manifest=json.loads(
        (root/"six-paper-ledgers-manifest.json").read_text())
    for label,rows in manifest["accounts"].items():
        for horizon,source in rows.items():
            output[(label,horizon)]=sha256(Path(source).read_bytes()).hexdigest()
    return output


def test_f11_sandbox_has_immutable_manifest_binding_and_no_auto_workers(tmp_path):
    root=study(tmp_path)
    marker=json.loads((root/"parallel-paper-study.json").read_text())
    assert marker["mode"]=="PAPER_ONLY"
    assert marker["workers_started_during_preparation"] is False
    assert len(marker["manifest_sha256"])==64
    before=hashes(root)
    inspected,manifest=verified_study(root)
    assert inspected==root
    assert manifest["sleeves_inr"]==SLEEVES
    assert hashes(root)==before


def test_f11_compose_projects_volume_roots_and_strategy_versions_are_disjoint(tmp_path):
    root=study(tmp_path)
    before=hashes(root)
    result=plan(root,COMPOSE)
    assert result["started"] is False
    assert result["capital_per_independent_profile_inr"]==100000
    baseline,candidate=result["independent_parallel_profiles"]
    assert baseline["project"]!=candidate["project"]
    assert baseline["ledger_root"]!=candidate["ledger_root"]
    assert baseline["active_strategy_versions"]==LEGACY
    assert candidate["active_strategy_versions"]==CANDIDATES
    assert "candidate-data" in candidate[
        "command_for_explicit_operator_review"]
    assert "candidate-data" not in baseline[
        "command_for_explicit_operator_review"]
    for profile in (baseline, candidate):
        command=profile["command_for_explicit_operator_review"]
        assert command[command.index("--project-directory") + 1] == str(SOURCE)
    assert not (root/"f11-baseline.override.json").exists()
    assert hashes(root)==before


def test_f11_generate_original_compose_bindings_and_refuses_second_generation(tmp_path):
    root=study(tmp_path)
    original=hashes(root)
    report=generate(root,COMPOSE)
    assert report["status"]=="F11_ISOLATED_COMPOSE_PLANS_CREATED"
    for label in ("baseline","gemini"):
        file=root/("f11-"+label+".override.json")
        data=json.loads(file.read_text())
        assert data==override(root,label)
        assert data["name"]==project(root,label)
        assert data["volumes"]["trader_data"]["driver_opts"]["device"]==(
            str(root/label/"trader"))
        assert data["services"]["frontend"]["profiles"]==["ui"]
        assert data["services"]["committee"]["profiles"]==["disabled-ai"]
        # Every service (including disabled UI and maintenance) must use
        # an isolated study-specific image. A Docker rebuild must never
        # retag the production application image.
        assert len(data["services"])==20
        assert all(row["image"].startswith(project(root,label))
                   for row in data["services"].values())
        assert "day-trader-india-paper:stage7" not in json.dumps(data)
        assert "day-trader-india-frontend:stage7" not in json.dumps(data)
    assert hashes(root)==original
    with pytest.raises(ParallelWorkerError,match="REFUSE_OVERWRITE"):
        generate(root,COMPOSE)


def test_f11_refuse_deployment_without_explicit_marker_or_with_tampered_manifest(tmp_path):
    root=study(tmp_path)
    marker=root/"parallel-paper-study.json"
    bytes_original=marker.read_bytes()
    marker.unlink()
    with pytest.raises(ParallelWorkerError,match="MISSING_OR_OVERSIZED"):
        plan(root,COMPOSE)
    marker.write_bytes(bytes_original)
    path=root/"six-paper-ledgers-manifest.json"
    manifest=json.loads(path.read_text())
    manifest["capital_inr"]=101000
    path.write_text(json.dumps(manifest))
    with pytest.raises(ParallelWorkerError,match="UNVERIFIED_OR_NONISOLATED"):
        plan(root,COMPOSE)


def test_f11_refuses_path_alias_and_duplicate_account_capital(tmp_path):
    root=study(tmp_path)
    manifest_file=root/"six-paper-ledgers-manifest.json"
    manifest=json.loads(manifest_file.read_text())
    source=manifest["accounts"]["baseline"]["swing"]
    manifest["accounts"]["gemini"]["swing"]=source
    manifest_file.write_text(json.dumps(manifest))
    marker=root/"parallel-paper-study.json"
    recorded=json.loads(marker.read_text())
    recorded["manifest_sha256"]=sha256(manifest_file.read_bytes()).hexdigest()
    marker.write_text(json.dumps(recorded))
    with pytest.raises(ParallelWorkerError,match="NOT_WITHIN_PROPER_NEW"):
        verified_study(root)


def test_f11_stop_before_docker_when_activation_not_approved(tmp_path,monkeypatch):
    root=study(tmp_path)
    generate(root,COMPOSE)
    docker_calls=[]
    def forbidden(*args,**kwargs):
        docker_calls.append(args)
        raise AssertionError("Docker must not be accessed without consent")
    import india_trader.gemini_stage5_parallel_compose as runner
    monkeypatch.setattr(runner.subprocess,"run",forbidden)
    with pytest.raises(ParallelWorkerError,match="EXPLICIT_SANDBOX_START"):
        start(root,COMPOSE,confirmed=False,quota_accepted=True)
    with pytest.raises(ParallelWorkerError,match="EXPLICIT_SANDBOX_START"):
        start(root,COMPOSE,confirmed=True,quota_accepted=False)
    assert not docker_calls


def test_f11_study_docker_processes_only_approved_isolated_projects(tmp_path,monkeypatch):
    root=study(tmp_path)
    generate(root,COMPOSE)
    import india_trader.gemini_stage5_parallel_compose as runner
    calls=[]
    def mocked(command,**kwargs):
        calls.append(list(command))
        assert kwargs["check"] is False
        assert kwargs["capture_output"] is True
        assert kwargs["encoding"] == "utf-8"
        assert kwargs["errors"] == "replace"
        assert "day-trader-india-paper" not in command
        if command[:3]==["docker","volume","inspect"]:
            assert str(COMPOSE) not in command
            return SimpleNamespace(returncode=1,stdout="",stderr="no such volume")
        assert str(COMPOSE) in command
        assert command[command.index("--project-directory") + 1] == str(SOURCE)
        assert "--project-name" in command
        return SimpleNamespace(returncode=0,stdout="",stderr="")
    monkeypatch.setattr(runner.subprocess,"run",mocked)
    done=start(root,COMPOSE,confirmed=True,quota_accepted=True)
    assert done["status"].endswith("HEALTH_UNVERIFIED")
    assert len(calls)==6  # two ps --all + volume guards + up
    assert sum(x[-3:]==["up","-d","--build"] for x in calls)==2
    expected={project(root,"baseline"),project(root,"gemini")}
    assert {c[c.index("--project-name")+1] for c in calls
            if "--project-name" in c}==expected


def test_f11_reject_existing_running_compose_project(tmp_path,monkeypatch):
    root=study(tmp_path)
    generate(root,COMPOSE)
    import india_trader.gemini_stage5_parallel_compose as runner
    commands=[]
    def mocked(args,**kwargs):
        commands.append(args)
        return SimpleNamespace(
            returncode=0,
            stdout='{"Service":"scanner","State":"running"}',
            stderr="")
    monkeypatch.setattr(runner.subprocess,"run",mocked)
    with pytest.raises(ParallelWorkerError,match="ALREADY_RUNNING"):
        start(root,COMPOSE,confirmed=True,quota_accepted=True)
    assert len(commands)==1
    assert all("up" not in cmd for cmd in commands)


def test_f11_failed_second_docker_study_stops_new_first_without_deleting_volumes(
        tmp_path,monkeypatch):
    root=study(tmp_path)
    generate(root,COMPOSE)
    import india_trader.gemini_stage5_parallel_compose as runner
    commands=[]
    def mocked(args,**kwargs):
        commands.append(args)
        if args[:3]==["docker","volume","inspect"]:
            return SimpleNamespace(returncode=1,stdout="",stderr="no such volume")
        second=("gemini" in args[args.index("--project-name")+1])
        bad=second and args[-3:]==["up","-d","--build"]
        return SimpleNamespace(
            returncode=2 if bad else 0,stdout="",stderr="")
    monkeypatch.setattr(runner.subprocess,"run",mocked)
    with pytest.raises(ParallelWorkerError,match="PROJECT_START_FAILED"):
        start(root,COMPOSE,confirmed=True,quota_accepted=True)
    assert len(commands)==8  # 2 ps + 2 volume checks + 2 start + 2 stop
    assert all("down" not in x and "-v" not in x for x in commands)
    assert sum(x[-1]=="stop" for x in commands)==2


def test_f11_continuous_paper_observer_never_rewrites_ledger_and_appends_exactly(
        tmp_path):
    root=study(tmp_path)
    reports=tmp_path/"private-reports"
    reports.mkdir()
    original=hashes(root)
    at=datetime(2026,11,15,10,0,tzinfo=IST)
    first=once(root,reports,now=at)
    assert first["observation_count"]==1
    assert first["sample_progress"]["gemini"]["swing"]["count"]==0
    assert first["existing_accounts_modified"] is False
    second=once(root,reports,
                now=at+timedelta(minutes=60),
                previous=first["source_capture_file"])
    assert second["observation_count"]==2
    assert second["study_identity_sha256"]==first["study_identity_sha256"]
    assert hashes(root)==original
    for output in (first["source_capture_file"],
                   first["summary_file"],second["source_capture_file"],
                   second["summary_file"]):
        assert Path(output).is_file()
        if os.name=="nt":
            acl=subprocess.run(
                ["icacls",output],check=True,capture_output=True,
                text=True,encoding="utf-8",errors="replace")
            permissions=acl.stdout.casefold()
            assert "codexsandboxusers" not in permissions
            assert "system" in permissions
            assert "administrators" in permissions
        else:
            assert os.stat(output).st_mode & 0o777 == 0o600


def test_f11_refuse_previous_history_from_another_study(tmp_path):
    first_root=study(tmp_path)
    private=tmp_path/"qa-output"
    private.mkdir()
    at=datetime(2026,11,15,9,0,tzinfo=IST)
    first=once(first_root,private,now=at)
    record=json.loads(Path(first["source_capture_file"]).read_text())
    record["study_identity_sha256"]="0"*64
    alternate=private/"forged-history.json"
    alternate.write_text(json.dumps(record))
    with pytest.raises(ParallelObservationError,
                       match="UNRELATED_STUDY"):
        once(first_root,private,previous=alternate,
             now=at+timedelta(minutes=60))


def test_f11_replay_journals_only_when_selected_and_never_during_recurring_run(
        tmp_path):
    root=study(tmp_path)
    folder=tmp_path/"private"
    folder.mkdir()
    at=datetime(2026,11,15,11,0,tzinfo=IST)
    normal=once(root,folder,now=at)
    assert "replay_journals" not in json.loads(
        Path(normal["source_capture_file"]).read_text())
    detailed=once(root,folder,
                  now=at+timedelta(seconds=1),
                  include_replay_journals=True)
    assert "replay_journals" in json.loads(
        Path(detailed["source_capture_file"]).read_text())
    import india_trader.gemini_stage5_parallel_observe as watcher
    with pytest.raises(ParallelObservationError,
                       match="INTERVAL_OR_RUN_LIMIT"):
        run(root,folder,interval_minutes=15,max_observations=1)


def test_f11_existing_named_volume_can_never_be_silently_reused(
        tmp_path,monkeypatch):
    root=study(tmp_path)
    generate(root,COMPOSE)
    import india_trader.gemini_stage5_parallel_compose as runner
    commands=[]
    def mocked(args,**kwargs):
        commands.append(args)
        if args[:3]==["docker","volume","inspect"]:
            return SimpleNamespace(
                returncode=0,stdout='[{"Name":"old-study-volume"}]',stderr="")
        return SimpleNamespace(returncode=0,stdout="",stderr="")
    monkeypatch.setattr(runner.subprocess,"run",mocked)
    with pytest.raises(ParallelWorkerError,
                       match="EXISTING_DOCKER_VOLUME_REQUIRES_MANUAL"):
        start(root,COMPOSE,confirmed=True,quota_accepted=True)
    assert all("up" not in cmd for cmd in commands)
    assert any("--all" in cmd for cmd in commands)


def test_f11_docker_volume_unknown_error_is_not_mistaken_for_missing(tmp_path,monkeypatch):
    root=study(tmp_path)
    generate(root,COMPOSE)
    import india_trader.gemini_stage5_parallel_compose as runner
    calls=[]
    def mocked(command,**kwargs):
        calls.append(command)
        if command[:3]==["docker","volume","inspect"]:
            return SimpleNamespace(
                returncode=1,stdout="",stderr="permission denied")
        return SimpleNamespace(returncode=0,stdout="",stderr="")
    monkeypatch.setattr(runner.subprocess,"run",mocked)
    with pytest.raises(ParallelWorkerError,
                       match="OWNERSHIP_CHECK_UNVERIFIABLE"):
        start(root,COMPOSE,confirmed=True,quota_accepted=True)
    assert not any("up" in c for c in calls)


def test_f11_worker_status_distinguishes_liveness_from_trading_readiness(
        tmp_path,monkeypatch):
    root=study(tmp_path)
    generate(root,COMPOSE)
    import india_trader.gemini_stage5_parallel_compose as runner
    def mocked(command,**kwargs):
        if "ps" in command:
            return SimpleNamespace(returncode=0,stdout=json.dumps({
                "Service":"paper","State":"running","Health":"healthy"}),
                stderr="")
        return SimpleNamespace(returncode=1,stdout="",stderr="")
    monkeypatch.setattr(runner.subprocess,"run",mocked)
    details=status(root,COMPOSE)
    assert details["status"]=="F11_WORKER_CONTAINER_STATUS_NOT_TRADE_READINESS"
    assert details["projects"][0]["status"]=="WORKERS_MISSING_OR_STOPPED"
    assert details["projects"][0]["market_and_monitor_ready"] is False
    assert details["projects"][1]["missing_workers"]


def test_f11_status_ignores_stale_source_copy_container_duplicates(
        tmp_path,monkeypatch):
    root=study(tmp_path)
    generate(root,COMPOSE)
    import india_trader.gemini_stage5_parallel_compose as runner
    required={
        "baseline":(
            "database","orchestrator","session_runtime","market_stream",
            "nifty500_refresh","scanner","paper","overnight","universe",
            "swing_monitor","positional_monitor","swing_corporate_preopen","macro_source"),
        "gemini":(
            "database","orchestrator","session_runtime","market_stream",
            "nifty500_refresh","scanner","paper","overnight","universe",
            "swing_monitor","positional_monitor","swing_corporate_preopen","macro_source",
            "positional_evidence","intraday_orb_preselect"),
    }
    def mocked(command,**kwargs):
        project_name=command[command.index("--project-name") + 1]
        label="gemini" if "-gemini" in project_name else "baseline"
        config_files=(
            f"{COMPOSE.resolve()},"
            f"{(root/f'f11-{label}.override.json').resolve()}")
        rows=[]
        for service in required[label]:
            rows.append({
                "Project":project_name,"Service":service,
                "Name":f"{project_name}-{service}-1",
                "Labels":(
                    "com.docker.compose.project.config_files="+config_files),
                "State":"running","Health":"healthy"})
            # Stale source-copy containers share project/service metadata but
            # have a hash-prefixed name and must not mask the current worker.
            rows.append({
                "Project":project_name,"Service":service,
                "Name":f"old_{project_name}-{service}-1",
                "Labels":(
                    "com.docker.compose.project.config_files="
                    f"C:/old-source/compose.yaml,{config_files.split(',',1)[1]}"),
                "State":"exited","Health":""})
        return SimpleNamespace(
            returncode=0,
            stdout="\n".join(json.dumps(row) for row in rows),
            stderr="")
    monkeypatch.setattr(runner.subprocess,"run",mocked)
    details=status(root,COMPOSE)
    assert [row["status"] for row in details["projects"]]==[
        "WORKERS_RUNNING_SOURCE_READINESS_UNVERIFIED",
        "WORKERS_RUNNING_SOURCE_READINESS_UNVERIFIED"]


def test_f11_source_compose_new_service_requires_fresh_review(tmp_path):
    root=study(tmp_path)
    altered=tmp_path/"compose.yaml"
    source=COMPOSE.read_text(encoding="utf8")
    assert "\nvolumes:\n" in source
    altered.write_text(source.replace(
        "\nvolumes:\n",
        "\n  unknown_production_worker:\n"
        "    image: day-trader-india-paper:stage7\n"
        "\nvolumes:\n"),encoding="utf8")
    with pytest.raises(ParallelWorkerError,
                       match="PRODUCTION_SERVICE_REQUIRES_IMAGE_ISOLATION"):
        plan(root,altered)
