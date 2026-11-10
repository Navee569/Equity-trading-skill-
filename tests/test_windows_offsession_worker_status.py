"""Regression for Windows one-click missing worker services and honest off-session telemetry.

This test never calls a broker, creates any exchange order, or requires the
market to be open. Official NIFTY 500 CSV bytes are supplied by a fixture.
"""
from __future__ import annotations

from contextlib import redirect_stdout
from datetime import datetime, timedelta
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from india_trader.core import IST
from india_trader.full_rotation_bridge import FullRotationBridge, main as rotation_main
from india_trader.full_rotation_cache import read_rotation_snapshot
from india_trader.nifty500_universe import (
    load_nifty500_master, nifty500_status, STATE_PATH)
from india_trader.web_dashboard import snapshot as dashboard_snapshot
from tests.test_nifty500_upstox_only import csv_rows

ROOT = Path(__file__).resolve().parents[1]
LAUNCHER = ROOT / "START_EQUITY_TRADING_SKILL.bat"
SATURDAY = datetime(2026, 11, 7, 13, 10, tzinfo=IST)


class WindowsLauncherCoverageTests(unittest.TestCase):
    def test_all_independent_paper_workers_start_once(self):
        script = LAUNCHER.read_text(encoding="utf-8")
        expected = (
            "session-runtime run --interval 15",
            "india_trader.nifty500_universe run --interval 3600",
            "india_trader.full_rotation_bridge run --dwell 30",
            "swing-protection run --interval 15",
            "positional-protection run --interval 15",
            "deploy worker scanner --event-driven",
            "deploy worker paper --event-driven",
            "deploy worker overnight --event-driven",
            "overnight-universe run",
            "deploy orchestrator",
            'start "Equity - DB"',
            "deploy notifications --event-driven",
            "web serve",
        )
        for command in expected:
            with self.subTest(worker=command):
                self.assertEqual(script.count(command), 1, "missing/duplicate worker")
        self.assertLess(script.index("session-runtime run"), script.index("deploy worker scanner"))
        self.assertLess(script.index("nifty500_universe run"),
                        script.index("full_rotation_bridge run"))
        self.assertLess(script.index("swing-protection run"), script.index("deploy worker overnight"))
        self.assertLess(script.index("positional-protection run"), script.index("deploy worker overnight"))
        self.assertIn("step11-preflight --root .", script)
        self.assertEqual(script.count("deploy database"), 2)  # one preflight + one worker
        self.assertIn("Not starting duplicate workers", script)
        self.assertIn("Get-Process -Name cmd", script)
        self.assertIn("MainWindowTitle -like 'Equity - *'", script)
        self.assertLess(script.index("Get-Process -Name cmd"),
                        script.index("step11-preflight --root ."))
        self.assertLess(script.index("Get-Process -Name cmd"),
                        script.index('start "Equity - DB"'))
        self.assertIn("PAPER TRADING ONLY", script)
        self.assertNotIn("real-money", script.lower())

    def test_legacy_development_clone_does_not_affect_current_checkout(self):
        # The launcher prioritizes its own repo root when present.
        script = LAUNCHER.read_text(encoding="utf-8")
        self.assertLess(script.index("if exist \"%ROOT%india_trader"),
                        script.index("git clone"))
        self.assertIn("if not exist \"india_trader\\__main__.py\"", script)


class OffSessionUniverseAndWorkerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "trader/state").mkdir(parents=True)

    def test_offhours_verified_nifty500_is_visible(self):
        members = load_nifty500_master(
            self.root, now=SATURDAY, fetcher=lambda _: csv_rows())
        self.assertEqual(len(members), 500)
        status = nifty500_status(self.root, now=SATURDAY)
        self.assertEqual(status["status"], "CURRENT")
        self.assertEqual(status["count"], 500)
        view = dashboard_snapshot(self.root, now=SATURDAY)
        self.assertEqual(view["market"]["status"], "CLOSED")
        self.assertIsNone(view["providers"]["full_rotation"])
        self.assertEqual(view["providers"]["nifty500_source"]["count"], 500)
        self.assertEqual(view["providers"]["nifty500_source"]["status"], "CURRENT")

    def test_offhours_failed_index_fetch_never_claims_members(self):
        from india_trader.core import DataError
        with self.assertRaises(DataError):
            load_nifty500_master(
                self.root, now=SATURDAY,
                fetcher=lambda _: (_ for _ in ()).throw(OSError("offline")))
        view = dashboard_snapshot(self.root, now=SATURDAY)
        self.assertEqual(view["providers"]["nifty500_source"]["status"],
                         "NO_CURRENT_INDEX")
        self.assertEqual(view["providers"]["nifty500_source"]["count"], 0)

    def test_rotation_idle_heartbeat_remains_fresh_without_socket_or_quotes(self):
        at = [SATURDAY]
        fake_ticks = [100.]
        constructed = []
        def fake_supervisor(*args, **kwargs):
            constructed.append(True)
            raise AssertionError("closed-market Upstox socket must never start")
        worker = FullRotationBridge(self.root, now=lambda: at[0],
                                    credentials={"UPSTOX_ANALYTICS_TOKEN": "synthetic"},
                                    supervisor_factory=fake_supervisor)
        with patch("india_trader.full_rotation_bridge.nse_session", return_value=None), \
             patch("india_trader.full_rotation_bridge.time.monotonic",
                   side_effect=lambda: fake_ticks[0]):
            worker.sync()
            path = self.root / "trader/state/market-full-rotation.json"
            first = read_rotation_snapshot(path, now=at[0])
            self.assertEqual(first["status"], "MARKET_CLOSED")
            self.assertEqual(first["received_this_page"], 0)
            self.assertEqual(first["active"], [])
            at[0] += timedelta(seconds=20)
            fake_ticks[0] += 20
            worker.sync()
            self.assertEqual(read_rotation_snapshot(path, now=at[0])["updated_at"],
                             first["updated_at"])
            at[0] += timedelta(seconds=15)
            fake_ticks[0] += 15
            worker.sync()
            refreshed = read_rotation_snapshot(path, now=at[0])
            self.assertEqual(refreshed["status"], "MARKET_CLOSED")
            self.assertEqual(refreshed["updated_at"], at[0].isoformat())
            self.assertEqual(refreshed["quotes"], {})
            at[0] += timedelta(seconds=35)
            fake_ticks[0] += 35
            worker.sync()
            self.assertIsNotNone(read_rotation_snapshot(path, now=at[0]))
            self.assertEqual(read_rotation_snapshot(path, now=at[0])["status"],
                             "MARKET_CLOSED")
            self.assertEqual(constructed, [])

    def test_stale_offhours_snapshot_is_not_claimed_healthy(self):
        from contextlib import redirect_stdout
        with patch("india_trader.full_rotation_bridge.nse_session", return_value=None), \
             redirect_stdout(StringIO()) as output:
            code = rotation_main(["health", "--root", str(self.root)])
        self.assertEqual(code, 2)
        doc = json.loads(output.getvalue())
        self.assertEqual(doc["status"], "DEGRADED")
        self.assertEqual(doc["market_session"], "CLOSED")
        self.assertEqual(doc["current_page_requested"], 0)

    def test_offhours_worker_health_requires_recent_heartbeat_after_stop(self):
        worker = FullRotationBridge(self.root, now=lambda: SATURDAY, credentials={})
        with patch("india_trader.full_rotation_bridge.nse_session", return_value=None):
            worker.sync()
        path = self.root / "trader/state/market-full-rotation.json"
        self.assertEqual(read_rotation_snapshot(path, now=SATURDAY)["status"], "MARKET_CLOSED")
        self.assertIsNone(read_rotation_snapshot(
            path, now=SATURDAY + timedelta(minutes=2)))

    def test_yesterday_index_cache_preserved_but_never_authorizes_today(self):
        from india_trader.core import DataError
        load_nifty500_master(self.root, now=SATURDAY,
                             fetcher=lambda _: csv_rows())
        file = self.root / STATE_PATH
        before = file.read_bytes()
        with self.assertRaises(DataError):
            load_nifty500_master(
                self.root, now=SATURDAY + timedelta(days=1),
                fetcher=lambda _: (_ for _ in ()).throw(OSError("offline")))
        self.assertEqual(file.read_bytes(), before)
        view = dashboard_snapshot(self.root, now=SATURDAY + timedelta(days=1))
        self.assertEqual(view["providers"]["nifty500_source"]["status"],
                         "NO_CURRENT_INDEX")
        self.assertEqual(view["providers"]["nifty500_source"]["count"], 0)


class DashboardOffSessionPresentationContractTests(unittest.TestCase):
    def test_never_relabel_a_missing_worker_as_market_closed(self):
        app = (ROOT / "frontend/src/App.tsx").read_text(encoding="utf-8")
        self.assertIn("WORKER_HEARTBEAT_MISSING", app)
        self.assertIn("NO_LIVE_MEASUREMENTS_OFF_SESSION", app)
        self.assertIn("nseSource?.last_success_at", app)
        self.assertIn("rotation?.status === 'MARKET_CLOSED'", app)
        self.assertIn("nseSource?.status === 'CURRENT'", app)

    def test_protective_alert_still_warns_when_holdings_exist(self):
        desk = (ROOT / "frontend/src/OvernightDesk.tsx").read_text(encoding="utf-8")
        self.assertIn("holdingsRequireProtection", desk)
        self.assertIn("role=\"alert\"", desk)
        self.assertIn("monitorReadiness==='STALE_OR_UNKNOWN'", desk)
        self.assertIn("Verify the worker before new positions open", desk)


if __name__ == "__main__":
    unittest.main()
