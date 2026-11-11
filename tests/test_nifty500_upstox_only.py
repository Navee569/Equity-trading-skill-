"""Offline NIFTY 500-only Upstox source and single-page subscription regressions."""
from __future__ import annotations

from datetime import datetime, timedelta, time
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from india_trader.core import DataError, IST
from india_trader.full_rotation_bridge import FullRotationBridge
from india_trader.full_rotation_plan import make_pages
from india_trader.full_rotation_stream import FullRotationSupervisor
from india_trader.nifty500_universe import (
    OFFICIAL_URLS, STATE_PATH, load_nifty500_master, parse_constituents)

NOW = datetime(2026, 11, 10, 10, 30, tzinfo=IST)


def csv_rows(count=500, *, series="EQ"):
    lines = ["Company Name,Industry,Symbol,Series,ISIN Code"]
    lines.extend(
        f"Example Company {index},Services,STK{index:04d},{series},IN{index:010d}"
        for index in range(count))
    return ("\n".join(lines) + "\n").encode("utf-8")


def mapped(count=500):
    return {f"STK{index:04d}.NS": f"IN{index:010d}" for index in range(count)}


class OfficialNifty500SourceTests(unittest.TestCase):
    def test_published_non_cash_rows_are_excluded(self):
        raw = csv_rows(495).decode().rstrip() + (
            "\nREIT,Trust,EXTRAREIT,RR,INE123456789"
            "\nBE Stock,Services,EXTRABE,BE,INE223456789"
            "\nDummy Hedge,Services,DUMMYHEG,EQ,DUM545A01024\n")
        result = parse_constituents(raw.encode())
        self.assertEqual(len(result), 495)
        self.assertNotIn("EXTRAREIT.NS", result)
        self.assertNotIn("DUMMYHEG.NS", result)

    def test_complete_list_is_valid_and_single_full_page(self):
        for count in (500, 501):
            with self.subTest(count=count):
                result = parse_constituents(csv_rows(count))
                self.assertEqual(len(result), count)
                self.assertEqual(result["STK0000.NS"], "IN0000000000")
                plan = make_pages(result)
                self.assertEqual(len(plan.pages), 1)
                self.assertEqual(set(plan.pages[0]), set(result))
                self.assertLessEqual(len(plan.pages[0]), 2000)

    def test_rejects_missing_malformed_or_non_index_like_csv(self):
        bad = [
            csv_rows(494), csv_rows(511), csv_rows(500, series="BE"),
            b"<html>Access denied</html>",
            csv_rows(500).replace(b"STK0001", b"STK0000"),
            csv_rows(500).replace(b"IN0000000001", b"IN0000000000"),
            csv_rows(500).replace(b"IN0000000001", b"XX0000000001"),
        ]
        for index, raw in enumerate(bad):
            with self.subTest(index=index), self.assertRaises(DataError):
                parse_constituents(raw)

    def test_daily_verified_cache_and_source_fallback(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            requests = []
            def first_fails(url):
                requests.append(url)
                if url == OFFICIAL_URLS[0]:
                    raise OSError("NSE archive unavailable")
                return csv_rows()
            first = load_nifty500_master(root, now=NOW, fetcher=first_fails)
            self.assertEqual(len(first), 500)
            self.assertEqual(requests, list(OFFICIAL_URLS))
            record = json.loads((root / STATE_PATH).read_text())
            self.assertEqual(record["source"], OFFICIAL_URLS[1])
            self.assertEqual(record["count"], 500)
            # No second HTTP request for a new process on the same IST day.
            cached = load_nifty500_master(
                root, now=NOW + timedelta(minutes=1),
                fetcher=lambda _: (_ for _ in ()).throw(
                    AssertionError("today's verified list must be reused")))
            self.assertEqual(cached, first)

    def test_yesterday_cache_never_subscribes_or_replaces_on_outage(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            load_nifty500_master(root, now=NOW, fetcher=lambda _: csv_rows())
            previous = (root / STATE_PATH).read_bytes()
            with self.assertRaisesRegex(DataError, "no broad NSE fallback"):
                load_nifty500_master(
                    root, now=NOW + timedelta(days=1),
                    fetcher=lambda _: (_ for _ in ()).throw(OSError("blocked")))
            self.assertEqual((root / STATE_PATH).read_bytes(), previous)

    def test_broad_nse_master_does_not_replace_missing_index_list(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            whole = root / "trader/universe.txt"
            whole.parent.mkdir(parents=True)
            whole.write_text("DUMMY.NS|Unrelated NSE security|INE000000001\n")
            with self.assertRaises(DataError):
                load_nifty500_master(
                    root, now=NOW,
                    fetcher=lambda _: (_ for _ in ()).throw(OSError("blocked")))
            self.assertFalse((root / STATE_PATH).exists())

    def test_refuse_symlinked_cache(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / STATE_PATH
            path.parent.mkdir(parents=True)
            target = path.parent / "outside.json"
            target.write_text("{}")
            try:
                path.symlink_to(target)
            except (NotImplementedError, OSError):
                self.skipTest("filesystem does not permit creating a symlink")
            with self.assertRaises(DataError):
                load_nifty500_master(root, now=NOW, fetcher=lambda _: csv_rows())


class SingleNifty500SocketTests(unittest.TestCase):
    def test_no_subscription_rotation_even_after_multiple_dwell_periods(self):
        master = mapped(500)
        supervisor = FullRotationSupervisor(
            master, [], lambda quote: None, dwell_seconds=5,
            credentials={"UPSTOX_ANALYTICS_TOKEN": "synthetic"})
        commands = []
        class Socket:
            def unsubscribe(self, keys):
                commands.append(("unsub", tuple(keys)))
            def subscribe(self, keys, mode):
                commands.append(("sub", tuple(keys), mode))
        supervisor._socket = Socket()
        supervisor._active_provider = "UPSTOX"
        supervisor._connected.set()
        for _ in range(4):
            supervisor._last_rotation -= 60
            supervisor._sync_subscriptions()
        self.assertEqual(commands, [])
        self.assertEqual(len(supervisor.plan.pages), 1)
        self.assertEqual(len(supervisor._active_identities), 500)

    def test_pin_priority_change_does_not_fake_new_subscription_or_lose_coverage(self):
        master = mapped(500)
        rotation_events = []
        supervisor = FullRotationSupervisor(
            master, [], lambda quote: None,
            on_rotation=rotation_events.append, dwell_seconds=5,
            credentials={"UPSTOX_ANALYTICS_TOKEN": "synthetic"})
        commands = []

        class Socket:
            def unsubscribe(self, keys):
                commands.append(("unsub", tuple(keys)))

            def subscribe(self, keys, mode):
                commands.append(("sub", tuple(keys), mode))

        supervisor._socket = Socket()
        supervisor._active_provider = "UPSTOX"
        supervisor._connected.set()
        old_identities = dict(supervisor._active_identities)
        self.assertTrue(supervisor.set_pinned(("STK0001.NS",)))
        supervisor._sync_subscriptions()
        self.assertEqual(commands, [])
        self.assertEqual(rotation_events, [])
        self.assertEqual(supervisor._active_identities, old_identities)
        self.assertEqual(supervisor.plan.pinned, ("STK0001.NS",))
        self.assertFalse(supervisor._dirty_priority)

    def test_off_index_holding_does_not_stop_in_index_coverage(self):
        from threading import Event
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "trader/state/paper-lifecycle.json"
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps({
                "mode": "PAPER_ONLY", "orders_possible": False,
                "positions": [
                    {"ticker": "OFFINDEX.NS", "quantity": 1,
                     "opened_at": NOW.isoformat()},
                    {"ticker": "STK0001.NS", "quantity": 1,
                     "opened_at": NOW.isoformat()}],
                "orders": [{"ticker": "OFFINDEX.NS", "side": "SELL",
                            "status": "PENDING",
                            "submitted_at": NOW.isoformat()}]}))
            started = []

            class FakeSupervisor:
                def __init__(self, master, pinned, on_quote, on_status, **kwargs):
                    self.master = dict(master)
                    self.pinned = tuple(pinned)
                    self.halt = Event()
                    started.append(self)

                def run(self):
                    self.halt.wait()

                def stop(self):
                    self.halt.set()

                def set_pinned(self, pinned):
                    self.pinned = tuple(pinned)

            bridge = FullRotationBridge(
                root, now=lambda: NOW,
                credentials={"UPSTOX_ANALYTICS_TOKEN": "synthetic"},
                supervisor_factory=FakeSupervisor)
            with (patch("india_trader.full_rotation_bridge.nse_session",
                        return_value=(time(9, 15), time(15, 30))),
                  patch("india_trader.full_rotation_bridge.load_nifty500_master",
                        return_value=mapped(500))):
                try:
                    bridge.sync()
                    self.assertEqual(len(started), 1)
                    self.assertEqual(len(started[0].master), 500)
                    self.assertNotIn("OFFINDEX.NS", started[0].master)
                    self.assertEqual(started[0].pinned, ("STK0001.NS",))
                    self.assertEqual(
                        bridge.full_cache.doc["unprotected_outside_index"], 1)
                    self.assertTrue(bridge.full_cache.doc["protection_degraded"])
                    self.assertEqual(bridge.full_cache.doc["universe"], 500)
                    from india_trader.full_rotation_cache import read_rotation_snapshot
                    saved = read_rotation_snapshot(
                        root / "trader/state/market-full-rotation.json", now=NOW)
                    self.assertEqual(saved["unprotected_outside_index"], 1)
                finally:
                    bridge.stop()

    def test_invalid_off_index_symbol_remains_fail_closed(self):
        from india_trader.full_rotation_bridge import priority_from_portfolios
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "trader/state/paper-lifecycle.json"
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps({
                "mode": "PAPER_ONLY", "orders_possible": False,
                "positions": [{"ticker": "BAD/INJECTION.NS", "quantity": 1,
                               "opened_at": NOW.isoformat()}], "orders": []}))
            with self.assertRaises(DataError):
                priority_from_portfolios(root, mapped(500), NOW, index_only=True)

    def test_three_portfolios_keep_index_protection_and_flag_legacy_holdings(self):
        from india_trader.full_rotation_bridge import priority_from_portfolios
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / "trader/state"
            state.mkdir(parents=True)
            first = {"ticker": "STK0001.NS", "quantity": 2,
                     "opened_at": (NOW - timedelta(hours=3)).isoformat()}
            second = {"ticker": "STK0002.NS", "quantity": 3,
                      "opened_at": (NOW - timedelta(hours=2)).isoformat()}
            off_index = {"ticker": "REMOVED.NS", "quantity": 1,
                         "opened_at": (NOW - timedelta(days=1)).isoformat()}
            base = {"mode": "PAPER_ONLY", "orders_possible": False,
                    "positions": [first], "orders": []}
            (state / "paper-lifecycle.json").write_text(json.dumps(base))
            for strategy, holdings in (("swing", [first, off_index]),
                                       ("positional", [second, off_index])):
                target = state / "overnight" / strategy / "ledger.json"
                target.parent.mkdir(parents=True)
                target.write_text(json.dumps({
                    "mode": "PAPER_ONLY", "orders_possible": False,
                    "portfolio_id": "overnight-" + strategy,
                    "overnight_strategy": strategy,
                    "account_kind": "OVERNIGHT_PAPER",
                    "positions": holdings, "orders": []}))
            selection = priority_from_portfolios(
                root, mapped(500), NOW, index_only=True)
            self.assertEqual(selection["protected"],
                             ("STK0001.NS", "STK0002.NS"))
            self.assertEqual(selection["unprotected_outside_index"], 1)
            self.assertEqual(selection["held_tickers"], 3)
            self.assertTrue(selection["protection_degraded"])
            self.assertNotIn("REMOVED.NS", selection["ordered_master"])
            self.assertEqual(len(make_pages(
                selection["ordered_master"], selection["pins"]).pages), 1)

    def test_compose_upstox_profile_mounts_token_on_market_stream(self):
        config = (Path(__file__).resolve().parents[1] /
                  "compose.upstox.yaml").read_text(encoding="utf-8")
        self.assertIn(
            "  market_stream:\n    secrets: [upstox_analytics_token]\n", config)


class Nifty500DashboardContractTests(unittest.TestCase):
    def test_live_feed_not_mislabeled_whole_nse_rotation(self):
        app = (Path(__file__).resolve().parents[1] /
               "frontend/src/App.tsx").read_text(encoding="utf-8")
        self.assertIn("NIFTY 500 Full subscription", app)
        self.assertIn("Official NIFTY 500 members", app)
        self.assertIn("NIFTY 500 · one Full feed", app)
        self.assertIn("NIFTY 500", app)
        self.assertNotIn("FULL mode · rotating universe", app)
        self.assertNotIn("Automatic universe rotation", app)


if __name__ == "__main__":
    unittest.main()
