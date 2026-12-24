"""Offline Stage 7 persistence, recovery and process-boundary checks."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import io
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from india_trader.ai_committee import _blank_state
from india_trader.deployment import (DeploymentError, _secret_environment,
                                     database_check, run_cycle, status, worker_health)
from india_trader.deployment_backup import backup_archive, restore_archive
from india_trader.market_engine import _empty
from india_trader.paper_lifecycle import _blank, load_config


class DeploymentTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory(prefix="stage7-", dir=Path.cwd())
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        (self.root / "examples").mkdir()
        source = Path(__file__).resolve().parent.parent / "examples"
        for name in ("ai_committee_config.json", "paper_lifecycle_config.json"):
            shutil.copy2(source / name, self.root / "examples" / name)

    def _state(self, name, data):
        path = self.root / "trader/state" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, allow_nan=False), encoding="utf-8")
        return path

    def test_scanner_worker_does_not_start_duplicate_socket(self):
        from india_trader import deployment
        calls = []

        class FakeBridge:
            def __init__(self, state_path, credentials):
                calls.append(("start", Path(state_path).name))

            def sync(self):
                calls.append(("sync",))

            def stop(self):
                calls.append(("stop",))

        with patch("india_trader.market_stream_bridge.MarketStreamBridge", FakeBridge), \
                patch.object(deployment, "_secret_environment", return_value={}), \
                patch.object(deployment.signal, "signal"), \
                patch.object(deployment, "run_cycle",
                             return_value={"consecutive_failures": 0}):
            self.assertEqual(deployment.main(["worker", "scanner", "--max-cycles", "1"]), 0)
        self.assertEqual(calls, [])

    def test_worker_records_checked_paper_snapshot_and_health(self):
        paper = _blank(load_config(self.root / "examples/paper_lifecycle_config.json"))
        state = self._state("paper-lifecycle.json", paper)
        fake = lambda *a, **k: subprocess.CompletedProcess(
            a[0], 0, '{"mode":"PAPER_ONLY","orders_possible":false,"fills":[]}\n', '')
        result = run_cycle(self.root, "paper", runner=fake, secret_dir=self.root / "no-secrets")
        self.assertEqual(result["status"], "CYCLE_OK")
        self.assertEqual(result["consecutive_failures"], 0)
        self.assertEqual(worker_health(self.root, "paper")["status"], "CYCLE_OK")
        self.assertTrue(result["state_sha256"])
        self.assertTrue(database_check(self.root))
        unavailable = lambda *a, **k: subprocess.CompletedProcess(
            a[0], 0, '{"mode":"PAPER_ONLY","orders_possible":false,"exit_data_unavailable":["RELIANCE.NS"]}\n', '')
        degraded = run_cycle(self.root, "paper", runner=unavailable,
                             secret_dir=self.root / "no-secrets")
        self.assertEqual(degraded["status"], "EXIT_DATA_UNAVAILABLE")
        with self.assertRaisesRegex(DeploymentError, "stale or failing"):
            worker_health(self.root, "paper")
        state.write_text('{"orders_possible":true}', encoding="utf-8")
        bad = run_cycle(self.root, "paper", runner=fake, secret_dir=self.root / "no-secrets")
        self.assertEqual(bad["consecutive_failures"], 1)
        with self.assertRaisesRegex(DeploymentError, "stale or failing"):
            worker_health(self.root, "paper")

    def test_committee_unavailability_keeps_health_without_selection(self):
        paper_config_path = self.root / "trader/settings/paper_lifecycle.json"
        paper_config_path.parent.mkdir(parents=True, exist_ok=True)
        legacy_ai_on = json.loads(
            (self.root / "examples/paper_lifecycle_config.json").read_text())
        legacy_ai_on["ai_debate_enabled"] = True
        paper_config_path.write_text(json.dumps(legacy_ai_on))
        self._state("ai-committee.json", _blank_state("2026-11-01"))
        fake = lambda *a, **k: subprocess.CompletedProcess(
            a[0], 1, '{"status":"AI_UNAVAILABLE_NO_SELECTION"}\n', '')
        result = run_cycle(self.root, "committee", runner=fake)
        self.assertEqual(result["consecutive_failures"], 0)
        self.assertEqual(worker_health(self.root, "committee")["exit_code"], 1)
        old = datetime.now(timezone.utc) + timedelta(hours=1)
        with self.assertRaisesRegex(DeploymentError, "stale or failing"):
            worker_health(self.root, "committee", old)

    def test_disabled_committee_worker_does_not_start_model_process(self):
        config_path = self.root / "trader/settings/paper_lifecycle.json"
        config_path.parent.mkdir(parents=True)
        cfg = json.loads((self.root / "examples/paper_lifecycle_config.json").read_text())
        cfg["ai_debate_enabled"] = False
        config_path.write_text(json.dumps(cfg), encoding="utf-8")
        with patch("india_trader.deployment.subprocess.run") as runner:
            result = run_cycle(self.root, "committee", runner=runner)
        self.assertEqual(result["status"], "DISABLED")
        runner.assert_not_called()

    def test_event_driven_disabled_committee_records_live_disabled_heartbeat(self):
        from india_trader import deployment
        config_path = self.root / "trader/settings/paper_lifecycle.json"
        config_path.parent.mkdir(parents=True)
        cfg = json.loads((self.root / "examples/paper_lifecycle_config.json").read_text())
        cfg["ai_debate_enabled"] = False
        config_path.write_text(json.dumps(cfg), encoding="utf-8")
        with patch.object(deployment.Path, "cwd", return_value=self.root), \
                patch.object(deployment.signal, "signal"), \
                patch("india_trader.orchestrator.claim", return_value=None), \
                patch.object(deployment, "_committee_disabled", side_effect=[True, False]), \
                patch.object(deployment.subprocess, "run") as runner:
            self.assertEqual(deployment.main(
                ["worker", "committee", "--event-driven", "--max-cycles", "1"]), 0)
        runner.assert_not_called()
        self.assertEqual(worker_health(self.root, "committee")["status"], "DISABLED")
        with self.assertRaisesRegex(DeploymentError, "stale or failing"):
            worker_health(self.root, "committee", datetime.now(timezone.utc)+timedelta(hours=1))

    def test_enabled_idle_committee_does_not_overwrite_a_real_failure(self):
        from india_trader import deployment
        config_path = self.root / "trader/settings/paper_lifecycle.json"
        config_path.parent.mkdir(parents=True)
        cfg = json.loads((self.root / "examples/paper_lifecycle_config.json").read_text())
        cfg["ai_debate_enabled"] = True
        config_path.write_text(json.dumps(cfg), encoding="utf-8")
        deployment._record(self.root, "committee", "PROCESS_FAILED", 2, 0)
        class StopAfterWait:
            stopped = False
            def is_set(self):
                return self.stopped
            def set(self):
                self.stopped = True
            def wait(self, seconds):
                self.stopped = True
        with patch.object(deployment.Path, "cwd", return_value=self.root), \
                patch.object(deployment.signal, "signal"), \
                patch.object(deployment, "Event", StopAfterWait), \
                patch("india_trader.orchestrator.claim", return_value=None), \
                patch.object(deployment, "run_cycle") as cycle:
            self.assertEqual(deployment.main(["worker", "committee", "--event-driven"]), 0)
        cycle.assert_not_called()
        with self.assertRaisesRegex(DeploymentError, "stale or failing"):
            worker_health(self.root, "committee")

    def test_secret_files_are_loaded_locally_without_entering_status(self):
        folder = self.root / "secrets"
        folder.mkdir()
        (folder / "upstox_analytics_token").write_text("read-only-example\n", encoding="utf-8")
        values = _secret_environment(base={"PATH": "test"}, directory=folder)
        self.assertEqual(values["UPSTOX_ANALYTICS_TOKEN"], "read-only-example")
        self.assertNotIn("read-only-example", json.dumps(status(self.root)))

    def test_backup_restores_all_horizons_and_settings_into_fresh_data_root(self):
        from india_trader.overnight_paper import initialize, snapshot, activate_swing_donchian
        from india_trader.overnight_settings import DEFAULT
        config = self.root / 'examples/paper_lifecycle_config.json'
        self._state('paper-lifecycle.json', _blank(load_config(config)))
        for strategy in ('swing', 'positional'):
            initialize(self.root, strategy, 35000)
        activate_swing_donchian(self.root)
        settings = self.root / 'trader/settings'
        settings.mkdir(parents=True)
        (settings / 'overnight_automation.json').write_text(json.dumps(DEFAULT))
        self._state('overnight-stream-peaks.json', {'version':1, 'positions':{}})
        database_check(self.root)
        archive = self.root / 'all-horizons.tar.gz'
        backup_archive(self.root, archive)
        with tempfile.TemporaryDirectory(prefix='restore-all-', dir=Path.cwd()) as target:
            restored = Path(target)
            restore_archive(restored, archive)
            self.assertFalse((restored / 'examples').exists())
            self.assertEqual((restored / 'trader/settings/paper_lifecycle.json').read_bytes(), config.read_bytes())
            for strategy in ('swing', 'positional'):
                relative = f'trader/state/overnight/{strategy}/ledger.json'
                self.assertEqual((restored / relative).read_bytes(), (self.root / relative).read_bytes())
                self.assertEqual(snapshot(restored, strategy)['cash'], 35000)
            self.assertEqual((restored / 'trader/settings/overnight_automation.json').read_bytes(),
                             (settings / 'overnight_automation.json').read_bytes())
            self.assertTrue((restored / 'trader/state/overnight-stream-peaks.json').is_file())

    def test_backup_restore_preserves_paper_and_database_and_rejects_tampering(self):
        from india_trader.entry_control import set_control, read_control
        self._state("market-engine.json", _empty("2026-11-01"))
        self._state("ai-committee.json", _blank_state("2026-11-01"))
        state = self._state("paper-lifecycle.json", _blank(
            load_config(self.root / "examples/paper_lifecycle_config.json")))
        control = self.root / "trader/state/entry-control.json"
        set_control(control, True, "backup test")
        database_check(self.root)
        archive = self.root / "backups" / "paper.tar.gz"
        created = backup_archive(self.root, archive)
        self.assertGreater(created["files"], 1)
        with self.assertRaisesRegex(DeploymentError, "already exists"):
            backup_archive(self.root, archive)
        state.write_text('{"orders_possible":true}', encoding="utf-8")
        set_control(control, False, "changed after backup")
        with self.assertRaisesRegex(DeploymentError, "overwrite"):
            restore_archive(self.root, archive)
        result = restore_archive(self.root, archive, force=True)
        self.assertGreater(result["restored"], 1)
        self.assertTrue(result["safety_copy"])
        self.assertIs(json.loads(state.read_text())["orders_possible"], False)
        self.assertTrue(read_control(control)["halted"])
        self.assertTrue(database_check(self.root))

        unsafe = self.root / "backups" / "unsafe.tar.gz"
        with tarfile.open(unsafe, "w:gz") as tar:
            data = b"wrong"
            member = tarfile.TarInfo("../escape")
            member.size = len(data)
            tar.addfile(member, io.BytesIO(data))
        with self.assertRaisesRegex(DeploymentError, "unsafe entries"):
            restore_archive(self.root, unsafe, force=True)

        changed = self.root / "backups" / "changed.tar.gz"
        with tarfile.open(archive, "r:gz") as source, tarfile.open(changed, "w:gz") as target:
            for member in source.getmembers():
                data = source.extractfile(member).read()
                if member.name == "trader/state/paper-lifecycle.json":
                    data += b"\n"
                copy = tarfile.TarInfo(member.name)
                copy.size = len(data)
                target.addfile(copy, io.BytesIO(data))
        with self.assertRaisesRegex(DeploymentError, "checksum mismatch"):
            restore_archive(self.root, changed, force=True)


@unittest.skipUnless(importlib.util.find_spec("yaml"), "PyYAML is an optional Compose check")
class ComposeConfigurationTests(unittest.TestCase):
    def test_only_frontend_has_a_loopback_published_port(self):
        import yaml

        root = Path(__file__).resolve().parent.parent
        compose = yaml.safe_load((root / "compose.yaml").read_text(encoding="utf-8"))
        services = compose["services"]
        self.assertEqual(set(services), {"database", "orchestrator", "scanner", "market_stream", "nifty500_refresh", "committee", "paper", "session_runtime",
                                         "swing_monitor", "positional_monitor", "overnight", "universe",
                                         "notifications", "backend", "frontend", "maintenance",
                                         "macro_source", "positional_evidence",
                                         "swing_corporate_preopen", "intraday_orb_preselect"})
        self.assertEqual(services["frontend"]["ports"],
                         ["127.0.0.1:${DAY_TRADER_PORT:-8787}:8080"])
        self.assertTrue(all(not service.get("ports") for name, service in services.items()
                            if name != "frontend"))
        self.assertEqual(set(compose["volumes"]), {"trader_data", "codex_home"})
        self.assertEqual(services["committee"]["volumes"],
                         ["trader_data:/app/trader", "codex_home:/data/codex"])
        self.assertEqual(services["overnight"]["volumes"],
                         ["trader_data:/app/trader", "codex_home:/data/codex"])
        self.assertEqual(services["universe"]["volumes"],
                         ["trader_data:/app/trader", "codex_home:/data/codex"])
        self.assertEqual(services["universe"]["command"],
                         ["python", "-m", "india_trader", "overnight-universe", "run"])
        self.assertEqual(services["swing_monitor"]["command"],
                         ["python", "-m", "india_trader", "swing-protection",
                          "run", "--interval", "15"])
        self.assertNotIn("ports", services["swing_monitor"])
        self.assertTrue(services["swing_monitor"]["read_only"])
        self.assertIn("ALL", services["swing_monitor"]["cap_drop"])
        self.assertFalse(services["swing_monitor"].get("depends_on"))
        self.assertEqual(services["positional_monitor"]["command"],
                         ["python", "-m", "india_trader", "positional-protection",
                          "run", "--interval", "15"])
        for name in ("swing_monitor", "positional_monitor"):
            self.assertNotIn("ports", services[name])
            self.assertTrue(services[name]["read_only"])
            self.assertIn("ALL", services[name]["cap_drop"])
            self.assertFalse(services[name].get("depends_on"))
        self.assertTrue(all(services[name]["restart"] == "unless-stopped"
                            for name in services if name != "maintenance"))
        self.assertTrue(all("--event-driven" in services[name]["command"]
                            for name in ("scanner", "committee", "paper", "overnight", "notifications")))
        self.assertTrue(all("orchestrator" in services[name]["depends_on"]
                            for name in ("scanner", "committee", "paper", "overnight", "notifications")))

    def test_optional_provider_secrets_are_worker_only(self):
        import yaml

        root = Path(__file__).resolve().parent.parent
        for filename in ("compose.upstox.yaml", "compose.fyers.yaml"):
            config = yaml.safe_load((root / filename).read_text(encoding="utf-8"))
            expected = {"scanner", "paper", "overnight", "universe",
                        "swing_monitor", "positional_monitor", "backend"}
            if filename == "compose.upstox.yaml":
                expected.update({"market_stream", "positional_evidence", "session_runtime", "intraday_orb_preselect", "swing_corporate_preopen"})
                self.assertEqual(config["services"]["market_stream"]["secrets"],
                                 config["services"]["scanner"]["secrets"])
            self.assertEqual(set(config["services"]), expected)
            self.assertEqual(config["services"]["overnight"]["secrets"],
                             config["services"]["scanner"]["secrets"])
            self.assertEqual(config["services"]["universe"]["secrets"],
                             config["services"]["scanner"]["secrets"])
            for monitor in ("swing_monitor", "positional_monitor"):
                self.assertEqual(config["services"][monitor]["secrets"],
                                 config["services"]["scanner"]["secrets"])
            self.assertTrue(all(value["file"].startswith("./secrets/")
                                for value in config["secrets"].values()))


if __name__ == "__main__":
    unittest.main()
