"""Single-page Upstox data feed must track corrected index membership the same day."""
from datetime import datetime, time
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import patch

from india_trader.core import IST
from india_trader.full_rotation_bridge import FullRotationBridge
from tests.test_nifty500_upstox_only import mapped


NOW = datetime(2026, 11, 10, 10, 30, tzinfo=IST)


class Nifty500StreamMembershipReview(TestCase):
    def test_same_day_index_change_reconnects_one_page_with_latest_members(self):
        original = mapped(500)
        corrected = dict(original)
        corrected.pop("STK0000.NS")
        corrected["STK0999.NS"] = "IN0000000999"
        made = []

        class Socket:
            def __init__(self, master, pinned, on_quote, on_status=None, **kwargs):
                self.master = dict(master)
                self.stopped = Event()
                made.append(self)

            def run(self):
                self.stopped.wait()

            def stop(self):
                self.stopped.set()

            def set_pinned(self, pinned):
                pass

        with TemporaryDirectory() as tmp:
            bridge = FullRotationBridge(
                Path(tmp), now=lambda: NOW,
                credentials={"UPSTOX_ANALYTICS_TOKEN": "synthetic"},
                supervisor_factory=Socket)
            try:
                with (patch("india_trader.full_rotation_bridge.nse_session",
                            return_value=(time(9, 15), time(15, 30))),
                      patch("india_trader.full_rotation_bridge.load_nifty500_master",
                            side_effect=[original, corrected]) as source):
                    bridge.sync()
                    self.assertEqual(len(made), 1)
                    self.assertIn("STK0000.NS", made[0].master)
                    old_signature = bridge._master_signature
                    bridge.sync()
                    self.assertEqual(source.call_count, 2)
                    self.assertEqual(len(made), 2)
                    self.assertNotEqual(old_signature, bridge._master_signature)
                    self.assertTrue(made[0].stopped.is_set())
                    self.assertNotIn("STK0000.NS", made[1].master)
                    self.assertIn("STK0999.NS", made[1].master)
                    self.assertEqual(len(made[1].master), 500)
                    self.assertEqual(bridge.full_cache.doc["universe"], 500)
            finally:
                bridge.stop()
