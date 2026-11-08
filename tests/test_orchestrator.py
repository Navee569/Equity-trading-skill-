"""Durable paper deployment messages, restart recovery, and handoffs."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch
from threading import Event

from india_trader.deployment import _record, connect
from india_trader.orchestrator import claim, finish, health, step


class OrchestratorTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory(prefix="orchestrator-", dir=Path.cwd())
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        (self.root / "examples").mkdir()
        source = Path(__file__).resolve().parent.parent / "examples"
        for name in ("ai_committee_config.json", "paper_lifecycle_config.json"):
            shutil.copyfile(source / name, self.root / "examples" / name)
        # Existing committee lease/retry tests deliberately exercise AI-ON.
        # The application default is now AI-OFF.
        config = self.root / "examples/paper_lifecycle_config.json"
        settings = json.loads(config.read_text())
        settings["ai_debate_enabled"] = True
        config.write_text(json.dumps(settings))

    def test_recent_concurrent_heartbeat_is_healthy_but_old_one_is_stale(self):
        now = datetime(2026, 11, 2, 6, 0, tzinfo=timezone.utc)
        step(self.root, now)
        self.assertEqual(health(self.root, now - timedelta(seconds=2))["session"],
                         "OPEN")
        with self.assertRaisesRegex(ValueError, "stale"):
            health(self.root, now + timedelta(seconds=121))

    def test_due_jobs_are_persistent_and_only_one_role_lease_is_active(self):
        now = datetime(2026, 11, 2, 6, 0, tzinfo=timezone.utc)
        first = step(self.root, now)
        self.assertTrue(first["paper_only"])
        self.assertGreaterEqual(first["jobs_queued"], 4)
        self.assertEqual(step(self.root, now)["jobs_queued"], 0)
        job = claim(self.root, "paper", now, lease_seconds=90)
        self.assertIsNotNone(job)
        self.assertIsNone(claim(self.root, "paper", now, lease_seconds=90))
        self.assertFalse(finish(self.root, {**job, "token": "wrong"}, True, now))
        self.assertTrue(finish(self.root, job, True, now))
        self.assertFalse(finish(self.root, job, True, now))
        self.assertEqual(health(self.root, now)["jobs"]["done"], 1)
        step(self.root, now + timedelta(seconds=301))
        self.assertIsNotNone(claim(self.root, "paper", now + timedelta(seconds=301),
                                    lease_seconds=90))

    def test_expired_job_is_reclaimed_and_failure_retries_are_bounded(self):
        now = datetime(2026, 11, 2, 6, 0, tzinfo=timezone.utc)
        step(self.root, now)
        first = claim(self.root, "committee", now, lease_seconds=60)
        self.assertIsNotNone(first)
        later = now + timedelta(seconds=61)
        second = claim(self.root, "committee", later, lease_seconds=60)
        self.assertEqual(first["id"], second["id"])
        self.assertNotEqual(first["token"], second["token"])
        self.assertFalse(finish(self.root, first, True, later))
        self.assertTrue(finish(self.root, second, False, later))
        self.assertIsNone(claim(self.root, "committee", later, lease_seconds=60))
        third = claim(self.root, "committee", later + timedelta(seconds=30), lease_seconds=60)
        self.assertEqual(third["id"], first["id"])
        self.assertTrue(finish(self.root, third, False, later + timedelta(seconds=30)))
        with closing(connect(self.root)) as db:
            self.assertEqual(db.execute("SELECT state FROM orchestration_jobs WHERE id=?",
                                        (first["id"],)).fetchone()[0], "dead")

    def test_checked_state_messages_route_once_without_secret_or_order_payload(self):
        now = datetime(2026, 11, 2, 6, 0, tzinfo=timezone.utc)
        step(self.root, now)
        scan = {"orders_possible": False, "signals": [{"id": "signal-1"}]}
        content = json.dumps(scan).encode()
        _record(self.root, "scanner", "MONITORING", 0, 1, content)
        _record(self.root, "scanner", "MONITORING", 0, 1, content)
        routed = step(self.root, now + timedelta(seconds=1))
        self.assertGreaterEqual(routed["events_routed"], 1)
        ai = {"orders_possible": False, "decisions": [
            {"signal_id": "signal-1", "decided_at": "2026-11-02T11:30:00+05:30",
             "outcome": "SELECT"}]}
        _record(self.root, "committee", "DECISIONS_RECORDED", 0, 1, json.dumps(ai).encode())
        step(self.root, now + timedelta(seconds=2))
        paper = {"orders_possible": False, "events": [
            {"kind": "SIMULATED_FILL", "paper_only": True, "order_id": "paper-1"}],
            "last_cycle": {"at": "2026-11-02T11:30:00+05:30"}}
        _record(self.root, "paper", "CYCLE_OK", 0, 1, json.dumps(paper).encode())
        step(self.root, now + timedelta(seconds=3))
        with closing(connect(self.root)) as db:
            kinds = dict(db.execute("SELECT kind,count(*) FROM orchestration_events GROUP BY kind"))
            self.assertEqual(kinds["SCANNER_SIGNAL"], 1)
            self.assertEqual(kinds["AI_SELECTION"], 1)
            self.assertEqual(kinds["PAPER_FILL"], 1)
            self.assertEqual(kinds["PAPER_RECONCILED"], 1)
            self.assertEqual(db.execute("SELECT count(*) FROM orchestration_jobs WHERE "
                                        "role='notifications'").fetchone()[0], 1)
            serialized = " ".join(str(row) for row in db.execute(
                "SELECT kind,event_key FROM orchestration_events"))
            self.assertNotIn("orders_possible", serialized)

    def test_scanner_signal_wakes_paper_when_ai_debate_is_off(self):
        config = self.root / "examples/paper_lifecycle_config.json"
        payload = json.loads(config.read_text(encoding="utf-8"))
        payload["ai_debate_enabled"] = False
        config.write_text(json.dumps(payload), encoding="utf-8")
        now = datetime(2026, 11, 2, 6, 0, tzinfo=timezone.utc)
        step(self.root, now)
        self.assertIsNone(claim(self.root, "committee", now))
        initial = claim(self.root, "paper", now)
        self.assertIsNotNone(initial)
        self.assertTrue(finish(self.root, initial, True, now))
        _record(self.root, "scanner", "MONITORING", 0, 1,
                json.dumps({"orders_possible": False,
                            "signals": [{"id": "direct-signal"}]}).encode())
        step(self.root, now + timedelta(seconds=1))
        with closing(connect(self.root)) as db:
            reasons = [row[0] for row in db.execute(
                "SELECT reason FROM orchestration_jobs WHERE role='paper' AND state='queued'")]
        self.assertIn("SCANNER_SIGNAL", reasons)

    def test_event_driven_paper_and_notification_workers_acknowledge_jobs(self):
        from india_trader import deployment
        from india_trader.push_notifications import notification_loop
        step(self.root)
        with patch.object(deployment.Path, "cwd", return_value=self.root), \
                patch.object(deployment.signal, "signal"), \
                patch.object(deployment, "run_cycle", return_value={"consecutive_failures": 0}):
            self.assertEqual(deployment.main(["worker", "paper", "--event-driven",
                                               "--max-cycles", "1"]), 0)
        with patch("india_trader.push_notifications.deliver_once",
                   return_value={"status": "NOT_CONFIGURED", "attempted": 0, "sent": 0}):
            self.assertEqual(notification_loop(self.root, Event(), once=True,
                                               event_driven=True), 0)
        with closing(connect(self.root)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM orchestration_jobs WHERE "
                                        "state='done' AND role IN ('paper','notifications')"
                                        ).fetchone()[0], 2)

    def test_offline_backup_restores_an_interrupted_paper_job(self):
        from india_trader.deployment_backup import backup_archive, restore_archive
        now = datetime.now(timezone.utc)
        step(self.root, now)
        job = claim(self.root, "paper", now, lease_seconds=90)
        archive = self.root / "paper-backup.tar.gz"
        backup_archive(self.root, archive)
        self.assertTrue(finish(self.root, job, True, now))
        restore_archive(self.root, archive, force=True)
        replay = claim(self.root, "paper", now + timedelta(seconds=91), lease_seconds=90)
        self.assertEqual(replay["id"], job["id"])
        self.assertFalse(finish(self.root, job, True, now + timedelta(seconds=91)))
        self.assertTrue(finish(self.root, replay, True, now + timedelta(seconds=91)))


if __name__ == "__main__":
    unittest.main()
