"""The NSE universe is dynamically fetched and sized; 5,000 is not a cap.

All tests use synthetic CSV lists with *different* lengths and no network.
"""
from __future__ import annotations

from datetime import datetime, timedelta
import json
from pathlib import Path
import tempfile
from threading import Event
import unittest
from unittest.mock import patch

from india_trader.core import IST
from india_trader.full_rotation_bridge import FullRotationBridge
from india_trader.full_rotation_plan import make_pages
from india_trader.nse_universe_refresh import (
    once, read_master, read_refresh_status, MASTER_REL, STATUS_REL)


NOW = datetime(2026, 11, 7, 8, 30, tzinfo=IST)


def rows(n):
    return [{"ticker": f"STK{i:05d}.NS",
             "name": f"Example Listed Company {i}",
             "isin": "IN" + str(i).zfill(10)} for i in range(n)]


class DynamicUniverseRefreshTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.master = self.root / MASTER_REL

    def test_no_fixed_size_for_universe_across_several_live_counts(self):
        for total in (35, 1738, 2371, 3487, 5019, 7103):
            with self.subTest(total=total):
                event = once(self.root, now=NOW + timedelta(days=total),
                             fetcher=lambda n=total: (rows(n), "NSE_FIXTURE"),
                             force=True)
                self.assertEqual(event["status"], "CURRENT")
                self.assertEqual(event["count"], total)
                master = read_master(self.master)
                self.assertEqual(len(master), total)
                plan = make_pages(master)
                self.assertEqual(plan.universe_size, total)
                self.assertEqual(len(plan.pages), (total + 1999) // 2000)
                self.assertEqual(sum(map(len, plan.pages)), total)
                self.assertEqual(set().union(*(set(p) for p in plan.pages)),
                                 set(master))

    def test_refresh_adds_and_removes_listings_on_next_day(self):
        first = once(self.root, now=NOW, fetcher=lambda: (rows(2237), "NSE_OFFICIAL"))
        self.assertEqual(first["count"], 2237)
        self.assertEqual(len(make_pages(read_master(self.master)).pages), 2)
        calls = []
        same = once(self.root, now=NOW+timedelta(hours=1),
                    fetcher=lambda: calls.append("network") or (rows(3000), "NSE"))
        self.assertEqual(calls, [])
        self.assertEqual(same["count"], 2237)
        refreshed = once(self.root, now=NOW+timedelta(days=1),
                         fetcher=lambda: (rows(3421), "NSE_OFFICIAL"))
        self.assertEqual(refreshed["status"], "CURRENT")
        self.assertEqual(len(read_master(self.master)), 3421)
        # A genuine smaller but plausible next-day universe also changes
        # the reported count; no hard-coded starting size is retained.
        smaller = once(self.root, now=NOW+timedelta(days=2),
                       fetcher=lambda: (rows(2650), "NSE_OFFICIAL"))
        self.assertEqual(smaller["status"], "CURRENT")
        self.assertEqual(len(read_master(self.master)), 2650)
        self.assertEqual(read_refresh_status(self.root)["count"], 2650)

    def test_timeout_preserves_previous_master_and_marks_stale(self):
        once(self.root, now=NOW, fetcher=lambda: (rows(2040), "NSE_OFFICIAL"))
        previous_bytes = self.master.read_bytes()
        def no_source():
            raise OSError("NSE unreachable")
        failed = once(self.root, now=NOW + timedelta(days=1), fetcher=no_source)
        self.assertEqual(failed["status"], "FETCH_FAILED")
        self.assertEqual(failed["count"], 2040)
        self.assertEqual(self.master.read_bytes(), previous_bytes)
        self.assertEqual(len(read_master(self.master)), 2040)
        self.assertEqual(read_refresh_status(
            self.root, now=NOW+timedelta(days=2))["status"], "FETCH_FAILED")

    def test_suspicious_shrink_is_refused_and_does_not_delete_securities(self):
        once(self.root, now=NOW, fetcher=lambda: (rows(3100), "NSE_OFFICIAL"))
        result = once(self.root, now=NOW+timedelta(days=1),
                      fetcher=lambda: (rows(100), "NSE_TRUNCATED"))
        self.assertEqual(result["status"], "SUSPICIOUS_SHRINK")
        self.assertEqual(result["count"], 3100)
        self.assertEqual(len(read_master(self.master)), 3100)

    def test_invalid_or_duplicate_download_does_not_destroy_previous_master(self):
        once(self.root, now=NOW, fetcher=lambda: (rows(2030), "NSE_OFFICIAL"))
        duplicate = rows(2030) + [rows(2030)[0]]
        result = once(self.root, now=NOW+timedelta(days=1),
                      fetcher=lambda: (duplicate, "NSE_INVALID"))
        self.assertEqual(result["status"], "FETCH_FAILED")
        self.assertEqual(len(read_master(self.master)), 2030)

    def test_missing_master_and_network_down_do_not_claim_live_universe(self):
        result = once(self.root, now=NOW,
                      fetcher=lambda: (_ for _ in ()).throw(OSError("offline")))
        self.assertEqual(result["status"], "FETCH_FAILED")
        self.assertEqual(result["count"], 0)
        self.assertFalse(self.master.exists())


class LiveMasterResizingBridgeTests(unittest.TestCase):
    def test_loaded_universe_change_rebuilds_real_subscription_plan(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        (root / "trader/state").mkdir(parents=True)
        made = []

        class FakeSocket:
            def __init__(self, master, pinned, on_quote, on_status, **kwargs):
                self.names = tuple(master)
                self.pages = make_pages(master, pinned).pages
                self.closed = Event()
                made.append(self)

            def run(self):
                self.closed.wait()

            def set_pinned(self, pinned):
                self.pinned = pinned

            def stop(self):
                self.closed.set()

        day = [0]
        bridge = FullRotationBridge(
            root, now=lambda: NOW + timedelta(days=day[0]),
            credentials={"UPSTOX_ANALYTICS_TOKEN": "offline"},
            supervisor_factory=FakeSocket)
        def verified(_day, **kwargs):
            return datetime.min.time(), datetime.max.time()

        # Changing the broad NSE EQ source does not expand Upstox coverage.
        # The independently verified NIFTY 500 fixture changes composition
        # daily to check that real index changes reconnect the one-page feed.
        def nifty500_only(_root, *, now):
            entries = list(read_master(root / MASTER_REL).items())
            offset = (day[0] * 317) % (len(entries) - 500)
            return dict(entries[offset:offset + 500])

        with (patch("india_trader.full_rotation_bridge.nse_session",
                    side_effect=verified),
              patch("india_trader.full_rotation_bridge.load_nifty500_master",
                    side_effect=nifty500_only)):
            try:
                for index, count in enumerate((1511, 2673, 5031, 3978, 2870, 2050, 1978)):
                    day[0] = index
                    result = once(root, now=NOW+timedelta(days=index),
                                  fetcher=lambda n=count: (rows(n), "NSE_TEST"),
                                  force=True)
                    self.assertEqual(result["count"], count)
                    bridge.sync()
                    self.assertEqual(len(made), index+1)
                    current = made[-1]
                    self.assertEqual(len(current.names), 500)
                    self.assertEqual(len(current.pages), 1)
                    self.assertEqual(set(current.pages[0]), set(current.names))
                    self.assertEqual(bridge.full_cache.doc["universe"], 500)
            finally:
                bridge.stop()


if __name__ == "__main__":
    unittest.main()
