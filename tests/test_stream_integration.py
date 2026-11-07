"""Offline scanner handoff from broker sockets to fresh quote validation."""
from datetime import timedelta
import json
from pathlib import Path
from threading import Event
import tempfile
import unittest
from unittest.mock import patch

from india_trader.market_data_manager import MarketDataManager
from india_trader.market_engine import _empty
from india_trader.market_stream_bridge import MarketStreamBridge
from india_trader.stream_cache import StreamQuoteCache, fresh_quote
from tests.test_market_engine import NOW


def row(ticker="RELIANCE.NS"):
    return {"ticker": ticker, "provider": "UPSTOX", "price": 103.0,
            "bid": 102.9, "ask": 103.1, "time": NOW.isoformat(),
            "orders_possible": False}


class StreamIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name) / "market-stream-quotes.json"
        self.cache = StreamQuoteCache(self.path, now=lambda: NOW)
        self.cache.reset(["RELIANCE.NS"], status="CONNECTING")
        self.cache.on_status({"provider": "UPSTOX", "status": "CONNECTED"})

    def test_fresh_socket_depth_is_used_before_rest_quote(self):
        self.cache.on_quote(row())
        manager = MarketDataManager(audit_path=None, now=NOW, stream_cache_path=self.path)
        with patch.dict("os.environ", {"UPSTOX_ANALYTICS_TOKEN": "example-token"}), \
                patch.object(manager, "fetch_market_status", return_value={"status": "OPEN"}), \
                patch("india_trader.intraday_sources.upstox_quote",
                      side_effect=AssertionError("REST quote was called")):
            quote = manager.fetch_quote("RELIANCE.NS", require_fresh=True)
        self.assertEqual(quote["quote_transport"], "WEBSOCKET")
        self.assertEqual(quote["provider"], "UPSTOX")
        self.assertTrue(quote["entry_ready"])
        self.assertEqual((quote["bid"], quote["ask"]), (102.9, 103.1))

    def test_disconnect_stale_or_bad_depth_never_qualifies(self):
        self.cache.on_quote(row())
        self.assertIsNotNone(fresh_quote(self.path, "RELIANCE.NS", NOW))
        self.cache.on_status({"provider": "UPSTOX", "status": "DISCONNECTED"})
        self.assertIsNone(fresh_quote(self.path, "RELIANCE.NS", NOW))
        self.cache.on_status({"provider": "UPSTOX", "status": "CONNECTED"})
        bad = row()
        bad["ask"] = None
        self.cache.on_quote(bad)
        self.assertIsNone(fresh_quote(self.path, "RELIANCE.NS", NOW))
        self.cache.on_quote(row())
        self.assertIsNone(fresh_quote(self.path, "RELIANCE.NS",
                                      NOW + timedelta(seconds=31)))

    def test_no_socket_depth_falls_back_to_validated_rest_quote(self):
        incomplete = row()
        incomplete["bid"] = None
        self.cache.on_quote(incomplete)
        manager = MarketDataManager(audit_path=None, now=NOW, stream_cache_path=self.path)
        rest = {"ticker": "RELIANCE.NS", "currency": "INR", "price": 103.0,
                "bid": 102.9, "ask": 103.1,
                "time": (NOW - timedelta(seconds=2)).isoformat()}
        with patch.dict("os.environ", {"UPSTOX_ANALYTICS_TOKEN": "example-token"}), \
                patch.object(manager, "fetch_market_status", return_value={"status": "OPEN"}), \
                patch("india_trader.intraday_sources.upstox_quote", return_value=rest):
            quote = manager.fetch_quote("RELIANCE.NS", require_fresh=True)
        self.assertEqual(quote["provider"], "UPSTOX")
        self.assertNotEqual(quote.get("quote_transport"), "WEBSOCKET")

    def test_scanner_bridge_restarts_for_changed_candidate_set(self):
        state = Path(self.folder.name) / "market-engine.json"
        doc = _empty(NOW.date().isoformat())
        doc["candidates"] = {"RELIANCE.NS": {"ticker": "RELIANCE.NS"}}
        state.write_text(json.dumps(doc), encoding="utf-8")
        started = Event()
        made = []

        class FakeSupervisor:
            def __init__(self, symbols, on_quote, on_status, credentials):
                self.symbols = symbols
                self.on_quote, self.on_status = on_quote, on_status
                self.stopped = Event()
                made.append(self)

            def run(self):
                self.on_status({"provider": "UPSTOX", "status": "CONNECTED"})
                self.on_quote(row(self.symbols[0]))
                started.set()
                self.stopped.wait()

            def stop(self):
                self.stopped.set()

        bridge = MarketStreamBridge(state, credentials={"UPSTOX_ANALYTICS_TOKEN": "test"},
                                    now=lambda: NOW, supervisor_factory=FakeSupervisor)
        try:
            bridge.sync()
            self.assertTrue(started.wait(2))
            self.assertEqual(made[0].symbols, ("RELIANCE.NS",))
            self.assertIsNotNone(fresh_quote(bridge.cache.path, "RELIANCE.NS", NOW))
            started.clear()
            doc["candidates"] = {"TCS.NS": {"ticker": "TCS.NS"}}
            state.write_text(json.dumps(doc), encoding="utf-8")
            bridge.sync()
            self.assertTrue(started.wait(2))
            self.assertEqual(made[1].symbols, ("TCS.NS",))
            self.assertIsNone(fresh_quote(bridge.cache.path, "RELIANCE.NS", NOW))
            self.assertIsNotNone(fresh_quote(bridge.cache.path, "TCS.NS", NOW))
        finally:
            bridge.stop()
        self.assertIsNone(fresh_quote(bridge.cache.path, "TCS.NS", NOW))

    def test_scanner_bridge_restarts_when_dashboard_token_rotates(self):
        state = Path(self.folder.name) / "market-engine.json"
        doc = _empty(NOW.date().isoformat())
        doc["candidates"] = {"RELIANCE.NS": {"ticker": "RELIANCE.NS"}}
        state.write_text(json.dumps(doc), encoding="utf-8")
        current = {"UPSTOX_ANALYTICS_TOKEN": "old-token"}
        made = []

        class FakeSupervisor:
            def __init__(self, symbols, on_quote, on_status, credentials):
                self.token = credentials["UPSTOX_ANALYTICS_TOKEN"]
                self.done = Event()
                made.append(self)

            def run(self):
                self.done.wait()

            def stop(self):
                self.done.set()

        with patch("india_trader.market_stream_bridge.resolve_credentials",
                   side_effect=lambda **_kwargs: dict(current)):
            bridge = MarketStreamBridge(state, now=lambda: NOW,
                                        supervisor_factory=FakeSupervisor)
            try:
                bridge.sync()
                self.assertEqual(made[-1].token, "old-token")
                current["UPSTOX_ANALYTICS_TOKEN"] = "new-token"
                bridge.sync()
                self.assertEqual([item.token for item in made], ["old-token", "new-token"])
            finally:
                bridge.stop()


if __name__ == "__main__":
    unittest.main()
