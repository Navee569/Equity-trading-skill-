"""Offline push subscription, event and delivery lifecycle tests."""
from datetime import datetime, timedelta, timezone
from contextlib import closing
import base64
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from india_trader.core import IST
from india_trader.deployment import connect
from india_trader.push_notifications import (PushError, collect_events, deliver_once,
                                             subscribe, unsubscribe)


def subscription(endpoint="https://fcm.googleapis.com/fcm/send/test-device"):
    return {"endpoint": endpoint, "keys": {
        "p256dh": base64.urlsafe_b64encode(b"\x04" + b"a" * 64).rstrip(b"=").decode(),
        "auth": base64.urlsafe_b64encode(b"b" * 16).rstrip(b"=").decode()}}


class PushTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        (self.root / "trader/state").mkdir(parents=True)
        self.now = datetime.now(IST).replace(microsecond=0)

    def _state(self, name, doc):
        (self.root / "trader/state" / name).write_text(json.dumps(doc), encoding="utf-8")

    def test_subscription_is_bounded_and_rejects_arbitrary_endpoints(self):
        with self.assertRaises(PushError):
            subscribe(self.root, subscription("https://127.0.0.1/private"))
        with self.assertRaises(PushError):
            subscribe(self.root, subscription("http://fcm.googleapis.com/fcm/send/x"))
        with self.assertRaises(PushError):
            subscribe(self.root, {**subscription(), "keys": {"auth": "bad", "p256dh": "bad"}})
        first = subscribe(self.root, subscription())
        self.assertTrue(first["subscribed"])
        self.assertTrue(subscribe(self.root,
            subscription("https://web.push.apple.com/test-device"))["subscribed"])
        subscribe(self.root, subscription())
        with closing(connect(self.root)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM push_subscriptions").fetchone()[0], 2)
        for index in range(1, 7):
            subscribe(self.root, subscription(f"https://fcm.googleapis.com/fcm/send/device-{index}"))
        with self.assertRaises(PushError):
            subscribe(self.root, subscription("https://fcm.googleapis.com/fcm/send/ninth-device"))
        unsubscribe(self.root, subscription()["endpoint"])
        with closing(connect(self.root)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM push_subscriptions").fetchone()[0], 7)

    def test_corrupt_paper_ledger_does_not_generate_fill_alert(self):
        self._state("paper-lifecycle.json", {"orders_possible": False, "events": [
            {"kind": "SIMULATED_FILL", "ticker": "RELIANCE.NS", "at": self.now.isoformat(),
             "paper_only": True, "order_id": "forged"}]})
        self.assertEqual(collect_events(self.root, self.now), [])

    def test_recent_saved_paper_events_are_selected_without_old_replay(self):
        now = self.now
        self._state("paper-lifecycle.json", {"orders_possible": False,
            "orders": [{"id": "p1", "side": "BUY"}],
            "events": [{"kind": "SIMULATED_FILL", "order_id": "p1", "ticker": "RELIANCE.NS",
                        "at": now.isoformat(), "paper_only": True}],
            "last_cycle": {"at": now.isoformat(), "exit_data_unavailable": ["TCS.NS"]}})
        self._state("ai-committee.json", {"orders_possible": False,
            "decisions": [{"signal_id": "s1", "ticker": "TCS.NS", "outcome": "SELECT",
                           "decided_at": now.isoformat()},
                          {"signal_id": "old", "ticker": "TCS.NS", "outcome": "SELECT",
                           "decided_at": (now - timedelta(minutes=20)).isoformat()}]})
        self._state("market-engine.json", {"orders_possible": False,
            "signals": [{"id": "s1", "ticker": "TCS.NS", "recorded_at": now.isoformat()}]})
        with patch("india_trader.push_notifications._paper_state",
                   return_value=json.loads((self.root / "trader/state/paper-lifecycle.json").read_text())):
            events = collect_events(self.root, now)
        self.assertEqual(len(events), 4)
        self.assertTrue(all(row["paper_only"] and "price" not in row for row in events))

    def test_halt_failover_and_auth_failure_generate_safe_paper_alerts(self):
        from india_trader.entry_control import control_path, set_control
        set_control(control_path(self.root / "trader/state/paper-lifecycle.json"),
                    True, "manual", now=self.now)
        audit = self.root / "trader/state/data-provider-events.jsonl"
        audit.write_text("\n".join(json.dumps(row) for row in [
            {"at": self.now.isoformat(), "kind": "provider_switch", "to": "FYERS",
             "ticker": "RELIANCE.NS", "capability": "candles"},
            {"at": self.now.isoformat(), "kind": "provider_failed", "provider": "UPSTOX",
             "reason": "AUTH", "ticker": "RELIANCE.NS"}]) + "\n", encoding="utf-8")
        events = collect_events(self.root, self.now)
        self.assertEqual({row["title"] for row in events},
                         {"New paper entries stopped", "Paper data provider changed",
                          "Paper data credential needs attention"})
        self.assertTrue(all("secret" not in json.dumps(row).lower() for row in events))

    def test_delivery_retries_failed_endpoint_and_deduplicates_success(self):
        subscribe(self.root, subscription())
        with closing(connect(self.root)) as db, db:
            db.execute("UPDATE push_subscriptions SET created_at=?",
                       ((self.now - timedelta(minutes=1)).astimezone(timezone.utc).isoformat(),))
            db.commit()
        self._state("market-engine.json", {"orders_possible": False,
            "signals": [{"id": "s1", "ticker": "TCS.NS", "recorded_at": self.now.isoformat()}]})
        sent = []
        with patch("india_trader.push_notifications.public_key", return_value="test-key"):
            first = deliver_once(self.root, self.now, lambda sub, event: "FAILED")
            paused = deliver_once(self.root, self.now + timedelta(seconds=30),
                                  lambda sub, event: sent.append(event) or "SENT")
            second = deliver_once(self.root, self.now + timedelta(seconds=60),
                                  lambda sub, event: sent.append(event) or "SENT")
            third = deliver_once(self.root, self.now + timedelta(seconds=60),
                                 lambda sub, event: "SENT")
        self.assertEqual((first["sent"], paused["attempted"], second["sent"],
                          third["attempted"]), (0, 0, 1, 0))
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]["title"], "Scanner paper handoff")

    def test_expired_subscription_is_removed(self):
        subscribe(self.root, subscription())
        with closing(connect(self.root)) as db, db:
            db.execute("UPDATE push_subscriptions SET created_at=?",
                       ((self.now - timedelta(minutes=1)).astimezone(timezone.utc).isoformat(),))
            db.commit()
        self._state("market-engine.json", {"orders_possible": False,
            "signals": [{"id": "s1", "ticker": "TCS.NS", "recorded_at": self.now.isoformat()}]})
        with patch("india_trader.push_notifications.public_key", return_value="test-key"):
            deliver_once(self.root, self.now, lambda sub, event: "EXPIRED")
        with closing(connect(self.root)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM push_subscriptions").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
