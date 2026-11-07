"""F-08: unattended protective-risk Web Push acceptance, deterministic + PAPER only."""
from __future__ import annotations

from contextlib import closing
from datetime import timedelta, timezone
import json
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from india_trader import overnight_paper as ov
from india_trader.auto_paper_broker import LocalPaperBroker
from india_trader.paper_accounting import reconcile
from india_trader.paper_lifecycle import _save, _state_lock
from india_trader.deployment import connect
from india_trader.push_notifications import deliver_once, subscribe
from india_trader.protective_notifications import collect_protective_events
from tests.test_push_notifications import subscription
from tests.test_swing_market_hours import SwingProtectionTests, TapeFeed, NOW
from tests.test_positional_market_hours import PositionalProtectionTests

def _fixture(test, strategy):
    case = (SwingProtectionTests("test_missing_depth_stages_intent_but_does_not_sell")
            if strategy == "swing" else
            PositionalProtectionTests("test_missing_depth_and_candle_preserve_held_risk"))
    case.setUp()
    test.addCleanup(case.doCleanups)
    return case


def _pending(test, strategy):
    case = _fixture(test, strategy)
    state = ov._load(case.path, strategy)
    stop = float(state["positions"][0]["stop_inr"])
    probe = TapeFeed(NOW, stop - 2, qty=None)
    result = (case._cycle(probe) if strategy == "swing"
              else case.cycle(probe))
    test.assertEqual(result["fills"], [])
    test.assertTrue(result["pending_exits"], result)
    saved = ov._load(case.path, strategy)
    test.assertEqual(reconcile(saved)["status"], "BALANCED")
    test.assertTrue(any(x["status"] == "PENDING" and x["side"] == "SELL"
                        for x in saved["orders"]))
    return case, stop


class ProtectivePushF08Tests(TestCase):
    def _device(self, root):
        subscribe(root, subscription())
        with closing(connect(root)) as db, db:
            db.execute("UPDATE push_subscriptions SET created_at=?",
                       ((NOW - timedelta(minutes=5)).astimezone(
                           timezone.utc).isoformat(),))
        return []

    def _push(self, root, when, seen, outcome="SENT"):
        with patch("india_trader.push_notifications.public_key",
                   return_value="test-only-vapid"):
            return deliver_once(
                root, when, lambda subscriber, event:
                    seen.append(event) or outcome)

    def test_unfilled_swing_stop_pushes_initial_escalation_and_recovery(self):
        f, stop = _pending(self, "swing")
        messages = self._device(f.root)
        first = self._push(f.root, NOW, messages)
        self.assertEqual(first["sent"], 1)
        self.assertEqual(len(messages), 1)
        self.assertIn("protective PAPER risk", messages[0]["title"])
        self.assertIn("unfilled", messages[0]["body"])
        self.assertFalse(messages[0]["orders_possible"])
        self.assertTrue(messages[0]["paper_only"])
        self.assertEqual(self._push(f.root, NOW + timedelta(seconds=30),
                                    messages)["sent"], 0)
        self.assertEqual(self._push(f.root, NOW + timedelta(seconds=121),
                                    messages)["sent"], 1)
        self.assertEqual(messages[-1]["severity"], "HIGH")
        self.assertEqual(self._push(f.root, NOW + timedelta(seconds=601),
                                    messages)["sent"], 1)
        self.assertEqual(messages[-1]["severity"], "CRITICAL")
        self.assertEqual(self._push(f.root, NOW + timedelta(seconds=630),
                                    messages)["sent"], 0)
        # An actual reconciled SIMULATED_FILL is the only order recovery gate.
        later = NOW + timedelta(minutes=13)
        filled = f._cycle(TapeFeed(later, stop - 2), later)
        self.assertTrue(filled["fills"], filled)
        self.assertEqual(ov._load(f.path, "swing")["positions"], [])
        self.assertEqual(self._push(f.root, later, messages)["sent"], 1)
        self.assertIn("paper SELL filled", messages[-1]["title"])
        self.assertIn("simulated fill", messages[-1]["body"])
        self.assertEqual(self._push(f.root, later + timedelta(seconds=30),
                                    messages)["sent"], 0)
        self.assertEqual(reconcile(ov._load(f.path, "swing"))["status"], "BALANCED")

    def test_pending_positional_exit_delivers_without_ai_or_dashboard(self):
        f, _ = _pending(self, "positional")
        sent = self._device(f.root)
        with patch("india_trader.ai_committee.AICommittee.review",
                   side_effect=AssertionError("AI must not be called")):
            outcome = self._push(f.root, NOW, sent)
        self.assertEqual(outcome["sent"], 1)
        self.assertIn("POSITIONAL", sent[0]["title"])
        self.assertEqual(sent[0]["kind"], "PROTECTIVE_RISK")
        self.assertNotIn("filled", sent[0]["title"].lower())
        self.assertTrue(ov._load(f.path, "positional")["positions"])

    def test_push_retry_and_worker_restart_do_not_duplicate(self):
        f, _ = _pending(self, "swing")
        self._device(f.root)
        first = self._push(f.root, NOW, [], outcome="FAILED")
        self.assertEqual(first["failed"], 1)
        failed = []
        self.assertEqual(self._push(f.root, NOW + timedelta(seconds=30),
                                    failed)["attempted"], 0)
        self.assertEqual(self._push(f.root, NOW + timedelta(seconds=61),
                                    failed)["sent"], 1)
        self.assertEqual(len(failed), 1)
        # Reopening the DB simulates an independent restarted worker.
        self.assertEqual(self._push(f.root, NOW + timedelta(seconds=70),
                                    failed)["attempted"], 0)
        with closing(connect(f.root)) as db:
            self.assertEqual(db.execute(
                "SELECT COUNT(*) FROM protective_alert_state WHERE state='OPEN'"
            ).fetchone()[0], 1)

    def test_cancelled_or_disappeared_order_never_announced_as_fill(self):
        f, _ = _pending(self, "swing")
        seen = self._device(f.root)
        self._push(f.root, NOW, seen)
        with _state_lock(f.path):
            state = ov._load(f.path, "swing")
            order = next(o for o in state["orders"] if o["side"] == "SELL"
                         and o["status"] == "PENDING")
            broker = LocalPaperBroker(state, ov._broker_settings(state))
            broker.cancel(order, NOW + timedelta(seconds=15),
                          "TEST_CANCEL_NOT_AN_EXECUTION")
            _save(f.path, state)
        outcome = self._push(f.root, NOW + timedelta(seconds=30), seen)
        self.assertEqual(outcome["sent"], 1)
        self.assertEqual(seen[-1]["severity"], "CRITICAL")
        self.assertIn("no fill confirmed", seen[-1]["body"])
        self.assertNotIn("filled", seen[-1]["title"].lower())
        self.assertTrue(ov._load(f.path, "swing")["positions"])

    def test_corrupt_account_cannot_generate_false_recovery(self):
        f, _ = _pending(self, "swing")
        seen = self._device(f.root)
        self.assertEqual(self._push(f.root, NOW, seen)["sent"], 1)
        f.path.write_text('{"orders_possible":false}', encoding="utf-8")
        result = self._push(f.root, NOW + timedelta(seconds=25), seen)
        self.assertEqual(result["sent"], 1)
        self.assertIn("Ledger evidence unavailable", seen[-1]["body"])
        self.assertNotIn("filled", seen[-1]["title"].lower())
        with closing(connect(f.root)) as db:
            self.assertEqual(db.execute(
                "SELECT state FROM protective_alert_state").fetchone()[0], "OPEN")

    def test_unresolved_eod_stop_without_pending_order_is_alerted(self):
        f = _fixture(self, "positional")
        state = ov._load(f.path, "positional")
        ticker = state["positions"][0]["ticker"]
        with _state_lock(f.path):
            state = ov._load(f.path, "positional")
            state["eod_risk_guard"] = {
                "status": "EOD_RISK_EVIDENCE_UNAVAILABLE",
                "confirmed_stops": [], "missing_evidence_tickers": [ticker],
                "conflicting_order_tickers": [],
                "pending_protective_tickers": []}
            _save(f.path, state)
        seen = self._device(f.root)
        self.assertEqual(self._push(f.root, NOW, seen)["sent"], 1)
        self.assertIn("end-of-day protective risk", seen[-1]["body"])
        self.assertNotIn("paper SELL filled", seen[-1]["title"])

    def test_monitor_data_outage_emits_alert_then_cleared_without_fill(self):
        f = _fixture(self, "swing")
        # A stale/unofficial quote makes active position protection unverified.
        f._cycle(TapeFeed(NOW, f.entry, source="YAHOO"))
        seen = self._device(f.root)
        self.assertGreaterEqual(self._push(f.root, NOW, seen)["sent"], 1)
        self.assertTrue(any("cannot verify" in x["body"]
                            for x in seen))
        later = NOW + timedelta(minutes=1)
        f._cycle(TapeFeed(later, f.entry), later)
        self._push(f.root, later, seen)
        self.assertTrue(any("protective warning cleared" in x["title"]
                            for x in seen))
        self.assertFalse(any("paper SELL filled" in x["title"]
                             for x in seen))

    def test_partial_positional_sell_remains_alerted_not_recovered(self):
        f = _fixture(self, "positional")
        stop = float(ov._load(f.path, "positional")["positions"][0]["stop_inr"])
        result = f.cycle(TapeFeed(NOW, stop - 2, qty=1))
        self.assertTrue(result["fills"], result)
        saved = ov._load(f.path, "positional")
        self.assertTrue(any(o["status"] == "PARTIAL" and o["side"] == "SELL"
                            for o in saved["orders"]))
        seen = self._device(f.root)
        self.assertEqual(self._push(f.root, NOW, seen)["sent"], 1)
        self.assertIn("remain unfilled", seen[-1]["body"])
        self.assertFalse(any("paper SELL filled" in e["title"] for e in seen))
        self.assertEqual(reconcile(saved)["status"], "BALANCED")

    def test_target_sell_missing_book_depth_is_not_called_filled(self):
        f = _fixture(self, "swing")
        target = float(ov._load(f.path, "swing")["positions"][0]["target_inr"])
        result = f._cycle(TapeFeed(NOW, target + 2, qty=None))
        self.assertEqual(result["fills"], [])
        saved = ov._load(f.path, "swing")
        self.assertTrue(any(o["reason"] in ("TARGET", "TARGET_T1") and
                            o["status"] == "PENDING" for o in saved["orders"]))
        seen = self._device(f.root)
        self.assertEqual(self._push(f.root, NOW, seen)["sent"], 1)
        self.assertIn("TARGET", seen[-1]["body"])
        self.assertIn("unfilled", seen[-1]["body"])
        self.assertNotIn("filled", seen[-1]["title"].lower())

    def test_malformed_eod_guard_keeps_prior_risk_open_and_warns(self):
        f, _ = _pending(self, "swing")
        seen = self._device(f.root)
        self._push(f.root, NOW, seen)
        with _state_lock(f.path):
            state = ov._load(f.path, "swing")
            state["eod_risk_guard"] = {
                "status": "EOD_RISK_EVIDENCE_UNAVAILABLE",
                "confirmed_stops": None}
            _save(f.path, state)
        self.assertEqual(self._push(
            f.root, NOW + timedelta(seconds=25), seen)["sent"], 1)
        self.assertIn("Ledger evidence unavailable", seen[-1]["body"])
        with closing(connect(f.root)) as db:
            self.assertEqual(db.execute(
                "SELECT state FROM protective_alert_state").fetchone()[0], "OPEN")

    def test_existing_opt_in_service_and_30s_poll_are_reused(self):
        content = Path("compose.yaml").read_text(encoding="utf-8")
        self.assertIn('"deploy", "notifications", "--event-driven"', content)
        from india_trader.orchestrator import step
        source = Path("india_trader/orchestrator.py").read_text(encoding="utf-8")
        self.assertIn('"notifications": 30', source)
        self.assertEqual(step.__name__, "step")


if __name__ == "__main__":
    from unittest import main
    main()
