"""Offline acceptance tests: 2,000 NSE LTPC + dynamic full-mode paper feed.

No external connections, no user credentials, and NO simulated broker orders.
"""
from datetime import datetime, timedelta
import json
from pathlib import Path
import tempfile
from threading import Event
import types
import sys
import unittest
from unittest.mock import patch

from india_trader.core import IST, DataError
from india_trader.hybrid_market_stream import (
    HybridStreamSupervisor, subscription_plan, MAX_MIXED, MAX_FULL)
from india_trader.ltpc_universe_cache import (
    UniverseLtpcCache, read_ltpc_snapshot, top_movers)
from india_trader.market_stream_bridge import MarketStreamBridge
from india_trader.market_engine import _empty
from india_trader.market_streams import parse_upstox_message
from india_trader import market_session_runtime as runtime
from tests.test_dynamic_nse_execution_sessions import fake_schedule, fake_status

NOW = datetime(2026, 11, 8, 14, 25, 20, tzinfo=IST)


def ticker(i):
    return "STK" + str(i).zfill(4) + ".NS"


def isin(i):
    return "IN" + str(i).zfill(10)


def master(n):
    return {ticker(i): isin(i) for i in range(n)}


class MixedModePlanTests(unittest.TestCase):
    def test_exact_2000_key_total_with_100_promoted(self):
        portfolio = master(2150)
        protected = [ticker(i) for i in range(2050, 2150)]
        plan = subscription_plan(portfolio, protected)
        self.assertEqual(plan["covered"], 2000)
        self.assertEqual(plan["excluded"], 150)
        self.assertEqual(len(plan["ltpc"]), 1900)
        self.assertEqual(len(plan["full"]), 100)
        self.assertEqual(len(set(plan["instrument_keys"].values())), 2000)
        self.assertEqual(tuple(protected), plan["full"])
        self.assertTrue(set(plan["full"]).issubset(set(plan["symbols"])))
        self.assertFalse(set(plan["full"]) & set(plan["ltpc"]))
        self.assertFalse(plan["orders_possible"])

    def test_priority_missing_or_overflow_fails_closed(self):
        with self.assertRaises(DataError):
            subscription_plan(master(2), ["OTHER.NS"])
        with self.assertRaises(DataError):
            subscription_plan(master(150), [ticker(i) for i in range(101)])
        with self.assertRaises(DataError):
            subscription_plan(master(2), [], max_total=5001)

    def test_upstox_parser_carries_close_without_executable_depth(self):
        timestamp = int(NOW.timestamp() * 1000)
        message = {"feeds": {"NSE_EQ|" + isin(1): {
            "ltpc": {"ltp": 102.0, "cp": 100.0, "ltt": str(timestamp)}}}}
        quotes = parse_upstox_message(message, {"NSE_EQ|" + isin(1): ticker(1)}, NOW)
        self.assertEqual(len(quotes), 1)
        self.assertEqual(quotes[0]["prev_close"], 100.0)
        self.assertIsNone(quotes[0]["bid"])
        self.assertIsNone(quotes[0]["ask"])
        self.assertFalse(quotes[0]["orders_possible"])


class FeedSdkModeTests(unittest.TestCase):
    def setUp(self):
        self.keys = {ticker(i): "NSE_EQ|" + isin(i) for i in range(2000)}
        self.events = []
        self.feed = HybridStreamSupervisor(
            tuple(self.keys), lambda row: self.events.append(row),
            now=NOW, credentials={"UPSTOX_ANALYTICS_TOKEN": "synthetic"},
            instrument_keys=self.keys, full_symbols=[ticker(0), ticker(1)])
        self.feed._active_provider = "UPSTOX"

    def test_initial_ltpc_then_upgrade_and_downgrade_in_place(self):
        class Stream:
            def __init__(self, client, instrumentKeys, mode):
                self.mode, self.keys = mode, list(instrumentKeys)
                self.callbacks, self.change_calls = {}, []

            def auto_reconnect(self, flag):
                self.reconnect = flag

            def on(self, name, cb):
                self.callbacks[name] = cb

            def change_mode(self, keys, mode):
                self.change_calls.append((mode, tuple(keys)))

        fake = types.SimpleNamespace(
            Configuration=lambda: types.SimpleNamespace(),
            ApiClient=lambda c: c, MarketDataStreamerV3=Stream)
        with patch.dict(sys.modules, {"upstox_client": fake}):
            socket = self.feed._upstox_socket()
        self.assertEqual(socket.mode, "ltpc")
        self.assertEqual(len(socket.keys), 2000)
        self.assertFalse(socket.reconnect)
        self.feed._socket = socket
        self.feed._connected.set()
        self.feed._sync_modes()
        self.assertEqual(socket.change_calls[0], (
            "full", ("NSE_EQ|" + isin(0), "NSE_EQ|" + isin(1))))
        self.feed.set_full_symbols([ticker(1), ticker(2)])
        self.feed._sync_modes()
        self.assertIn(("ltpc", ("NSE_EQ|" + isin(0),)), socket.change_calls)
        self.assertIn(("full", ("NSE_EQ|" + isin(2),)), socket.change_calls)
        self.assertEqual(len(socket.keys), 2000)  # no reconnect / new connection
        self.assertEqual(self.feed._applied_full, {ticker(1), ticker(2)})

    def test_mode_change_transport_error_fails_closed(self):
        class Broken:
            def change_mode(self, *_args):
                raise OSError("socket failed")
        self.feed._socket = Broken()
        self.feed._connected.set()
        self.feed._sync_modes()
        self.assertTrue(self.feed._disconnected.is_set())
        self.assertEqual(self.feed._active_provider, "UPSTOX")

    def test_fyers_failover_never_receives_all_universe_keys(self):
        self.feed.set_full_symbols([ticker(8), ticker(9)])
        instances = []

        class Socket:
            def __init__(self, **kwargs):
                self.kwargs = kwargs
                instances.append(self)

        fake = types.SimpleNamespace(FyersDataSocket=Socket)
        with patch.dict(sys.modules, {
            "fyers_apiv3": types.ModuleType("fyers_apiv3"),
            "fyers_apiv3.FyersWebsocket": types.ModuleType("fyers_apiv3.FyersWebsocket"),
            "fyers_apiv3.FyersWebsocket.data_ws": fake}):
            self.feed.credentials.update(
                {"FYERS_APP_ID": "TESTID", "FYERS_ACCESS_TOKEN": "synthetic"})
            sock = self.feed._fyers_socket()
        self.assertIs(sock, instances[0])
        # Trigger subscription callback; only two full names are requested.
        captured = []
        sock.subscribe = lambda **kwargs: captured.append(kwargs)
        sock.keep_running = lambda: None
        sock.kwargs["on_connect"]()
        self.assertEqual(captured[0]["symbols"],
                         ["NSE:STK0008-EQ", "NSE:STK0009-EQ"])
        self.assertEqual(len(captured[0]["symbols"]), 2)


class UniverseLtpcDataTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "market-ltpc-universe.json"
        self.cache = UniverseLtpcCache(self.path, now=lambda: NOW, persist_seconds=float("inf"))
        self.cache.reset([ticker(i) for i in range(2000)], status="CONNECTING")
        self.cache.on_status({"provider": "UPSTOX", "status": "CONNECTED"})

    def test_2000_cached_values_are_non_executable_and_fresh(self):
        for i in range(2000):
            self.cache.on_quote({
                "ticker": ticker(i), "provider": "UPSTOX", "price": 102+i/1000,
                "prev_close": 100, "time": NOW.isoformat()})
        self.cache._write()  # explicit flush avoids 2,000 full-file rewrites
        snapshot = read_ltpc_snapshot(self.path, now=NOW)
        self.assertIsNotNone(snapshot)
        self.assertEqual(len(snapshot["symbols"]), 2000)
        self.assertEqual(len(snapshot["quotes"]), 2000)
        self.assertFalse(snapshot["orders_possible"])
        movers = top_movers(self.path, NOW, [ticker(i) for i in range(2000)], limit=3)
        self.assertEqual(len(movers), 3)
        self.assertEqual(movers[0], ticker(1999))

    def test_provider_loss_clears_broad_coverage(self):
        self.cache.on_quote({
            "ticker": ticker(0), "provider": "UPSTOX", "price": 105,
            "prev_close": 100, "time": NOW.isoformat()})
        self.cache.on_status({"provider": "FYERS", "status": "CONNECTED"})
        self.assertEqual(top_movers(self.path, NOW, [ticker(0)]), [])
        self.assertEqual(read_ltpc_snapshot(self.path)["quotes"], {})

    def test_stale_or_future_data_never_becomes_live_research(self):
        old = NOW - timedelta(seconds=45)
        self.cache.on_quote({
            "ticker": ticker(0), "provider": "UPSTOX", "price": 105,
            "prev_close": 100, "time": old.isoformat()})
        self.assertEqual(top_movers(self.path, NOW, [ticker(0)]), [])
        self.cache.on_quote({
            "ticker": ticker(0), "provider": "UPSTOX", "price": 106,
            "prev_close": 100, "time": (NOW + timedelta(seconds=1)).isoformat()})
        self.assertEqual(top_movers(self.path, NOW, [ticker(0)]), [])


class SingleSocketBridgeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.state = self.root / "trader/state"
        self.state.mkdir(parents=True)
        self.master = master(2000)
        universe = self.root / "trader/universe.txt"
        universe.write_text("".join(
            f"{ticker(i)}|Example Company|{isin(i)}\n" for i in range(2000)))
        self.engine_path = self.state / "market-engine.json"
        self.clock = NOW
        proof = runtime.once(
            self.root, now=NOW, token="fixture-only",
            schedule=fake_schedule(NOW),
            status_fetcher=lambda _: fake_status(NOW))
        self.assertEqual(proof["status"], "OPEN_VERIFIED")

    def test_candidate_promotion_and_demotion_without_restarting(self):
        made = []
        event = Event()

        class FakeHybrid:
            def __init__(self, symbols, on_quote, on_status, credentials,
                         full_symbols, instrument_keys):
                self.symbols, self.full = tuple(symbols), tuple(full_symbols)
                self.keys = instrument_keys
                self.on_status = on_status
                self.stop_event = Event()
                self.changes = []
                made.append(self)

            def run(self):
                self.on_status({"provider": "UPSTOX", "status": "CONNECTED"})
                event.set()
                self.stop_event.wait()

            def set_full_symbols(self, symbols):
                self.changes.append(tuple(symbols))
                self.full = tuple(symbols)

            def stop(self):
                self.stop_event.set()

        a = _empty(NOW.date().isoformat())
        a["candidates"] = {ticker(0): {"ticker": ticker(0)}}
        self.engine_path.write_text(json.dumps(a))
        bridge = MarketStreamBridge(
            self.engine_path, credentials={"UPSTOX_ANALYTICS_TOKEN": "fixture"},
            now=lambda: self.clock, supervisor_factory=FakeHybrid)
        try:
            bridge.sync()
            self.assertTrue(event.wait(2))
            self.assertEqual(len(made), 1)
            self.assertEqual(len(made[0].symbols), 2000)
            self.assertEqual(made[0].full, (ticker(0),))
            self.assertEqual(bridge.full_symbols, (ticker(0),))
            a["candidates"] = {ticker(1): {"ticker": ticker(1)}}
            self.engine_path.write_text(json.dumps(a))
            bridge.sync()
            self.assertEqual(len(made), 1)  # still ONE persistent socket
            self.assertEqual(made[0].changes, [(ticker(1),)])
            self.assertEqual(bridge.cache.doc["symbols"], [ticker(1)])
            plan = json.loads(bridge.plan_path.read_text())
            self.assertEqual(plan["covered"], 2000)
            self.assertEqual(plan["ltpc"], 1999)
            self.assertEqual(plan["full"], 1)
            self.assertEqual(plan["unprotected_full_overflow"], 0)
        finally:
            bridge.stop()

    def test_revoked_status_or_early_close_removes_all_subscription_quotes(self):
        bridge = MarketStreamBridge(
            self.engine_path, credentials={"UPSTOX_ANALYTICS_TOKEN": "fixture"},
            now=lambda: self.clock)
        self.clock = NOW + timedelta(seconds=41)
        bridge.sync()
        self.assertEqual(bridge.cache.doc["status"], "MARKET_CLOSED")
        self.assertEqual(bridge.ltpc_cache.doc["status"], "MARKET_CLOSED")
        self.assertFalse(bridge.cache.doc["quotes"])
        self.assertFalse(bridge.ltpc_cache.doc["quotes"])


if __name__ == "__main__":
    unittest.main()
