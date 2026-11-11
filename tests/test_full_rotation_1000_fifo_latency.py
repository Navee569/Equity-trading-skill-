"""Offline acceptance tests for Upstox Full-only whole-universe slicing.

Synthetic 5,000-key socket test does not use real tokens, execute trades,
or claim broker acknowledgement / live market latency measurements.
"""
from __future__ import annotations

from datetime import datetime, time, timedelta
import json
from pathlib import Path
from threading import Event
import tempfile
import types
import unittest
from unittest.mock import patch
import sys

from india_trader.core import IST, DataError
from india_trader.full_rotation_plan import make_pages, transition
from india_trader.full_rotation_stream import FullRotationSupervisor
from india_trader.full_rotation_cache import (
    FullRotationCache, read_rotation_snapshot, recent_movers, fresh_research_quotes)
from india_trader.full_rotation_bridge import (
    FullRotationBridge, priority_from_portfolios, PROTECTED_CAPACITY)
from india_trader.stream_latency import StreamLatencyTelemetry, read_latency
from india_trader.stream_cache import StreamQuoteCache, read_snapshot as read_depth_snapshot
from india_trader.market_streams import parse_upstox_message


NOW = datetime(2026, 11, 6, 10, 10, tzinfo=IST)


def sym(i):
    return f"STK{i:05d}.NS"


def isin(i):
    return "IN" + f"{i:010d}"


def universe(count):
    return {sym(i): isin(i) for i in range(count)}


def ledger(*positions, strategy=None, orders=()):
    positions = list(positions)
    doc = {"version": 1, "mode": "PAPER_ONLY", "orders_possible": False,
           "positions": positions, "orders": list(orders)}
    if strategy:
        doc.update(portfolio_id="overnight-" + strategy,
                   overnight_strategy=strategy, account_kind="OVERNIGHT_PAPER")
    return doc


def position(i, n):
    return {"ticker": sym(i), "quantity": 1,
            "opened_at": (NOW - timedelta(minutes=n)).isoformat()}


class RotationPlannerTests(unittest.TestCase):
    def test_5000_symbols_full_coverage_without_protection(self):
        m = universe(5000)
        pages = make_pages(m)
        self.assertEqual([len(p) for p in pages.pages], [2000, 2000, 1000])
        self.assertEqual(set().union(*(set(p) for p in pages.pages)), set(m))
        self.assertEqual(pages.pinned, ())
        self.assertEqual(pages.capacity, 2000)

    def test_protected_20_100_500_1000_remain_on_every_page(self):
        m = universe(5000)
        for held in (20, 100, 500, 1000):
            protected = [sym(i) for i in range(held)]
            pages = make_pages(m, protected)
            remaining = 5000 - held
            free = 2000 - held
            expected = (remaining + free - 1) // free
            self.assertEqual(len(pages.pages), expected)
            for page in pages.pages:
                self.assertTrue(set(protected) <= set(page))
                self.assertLessEqual(len(page), 2000)
            self.assertEqual(set().union(*(set(p) for p in pages.pages)), set(m))

    def test_no_invalid_universe_or_missing_protected_key(self):
        with self.assertRaises(DataError):
            make_pages({})
        with self.assertRaises(DataError):
            make_pages(universe(3), [sym(4)])
        with self.assertRaises(DataError):
            make_pages(universe(3000), [], capacity=2001)
        with self.assertRaises(DataError):
            make_pages({sym(0): isin(0), sym(1): isin(0)})

    def test_transition_unsubscribes_old_before_subscribing_new(self):
        m = universe(6)
        un, sub = transition([sym(0), sym(1), sym(2)],
                             [sym(0), sym(3), sym(4)], m)
        self.assertEqual(un, ("NSE_EQ|" + isin(1), "NSE_EQ|" + isin(2)))
        self.assertEqual(sub, ("NSE_EQ|" + isin(3), "NSE_EQ|" + isin(4)))


class FifoProtectionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / "trader/state").mkdir(parents=True)
        self.master = universe(5000)

    def write(self, record, strategy=None):
        p = self.root / "trader/state"
        if strategy:
            p = p / "overnight" / strategy
            p.mkdir(parents=True, exist_ok=True)
            p = p / "ledger.json"
        else:
            p = p / "paper-lifecycle.json"
        p.write_text(json.dumps(record), encoding="utf-8")

    def test_fifo_cross_strategy_and_overflow_1001(self):
        # oldest filled position has highest priority; include all strategies.
        self.write(ledger(*[position(i, 1500 - i) for i in range(999)]))
        self.write(ledger(position(999, 1800), strategy="swing"), "swing")
        self.write(ledger(position(1000, 500), strategy="positional"), "positional")
        selected = priority_from_portfolios(self.root, self.master, NOW)
        self.assertEqual(len(selected["protected"]), 1000)
        self.assertEqual(selected["protected"][0], sym(999))
        self.assertEqual(selected["overflow"], (sym(1000),))
        self.assertTrue(selected["protection_degraded"])
        self.assertEqual(selected["held_tickers"], 1001)
        self.assertEqual(len(selected["pins"]), 1000)
        self.assertEqual(selected["protected_capacity"], PROTECTED_CAPACITY)
        self.assertEqual(len(make_pages(selected["ordered_master"],
                                        selected["pins"]).pages), 4)
        # Once earliest protected position closes, next FIFO stock is pinned.
        self.write(ledger(*[position(i, 1500 - i) for i in range(999)]))
        self.write(ledger(strategy="swing"), "swing")
        recovered = priority_from_portfolios(self.root, self.master, NOW)
        self.assertEqual(len(recovered["protected"]), 1000)
        self.assertIn(sym(1000), recovered["protected"])
        self.assertEqual(recovered["overflow"], ())

    def test_same_ticker_across_strategy_ledgers_consumes_one_slot(self):
        self.write(ledger(position(4, 100)))
        self.write(ledger(position(4, 200), position(5, 50), strategy="swing"), "swing")
        result = priority_from_portfolios(self.root, self.master, NOW)
        self.assertEqual(result["protected"], (sym(4), sym(5)))
        self.assertEqual(result["held_tickers"], 2)

    def test_pending_sell_stays_pinned_and_buy_uses_entry_watch(self):
        sell = {"ticker": sym(2), "side": "SELL", "status": "PARTIAL",
                "submitted_at": (NOW - timedelta(hours=4)).isoformat()}
        buy = {"ticker": sym(3), "side": "BUY", "status": "PENDING"}
        self.write(ledger(orders=(sell, buy)))
        result = priority_from_portfolios(self.root, self.master, NOW)
        self.assertEqual(result["protected"], (sym(2),))
        self.assertEqual(result["entry_watches"], (sym(3),))
        self.assertEqual(result["pins"], (sym(2), sym(3)))
        self.write(ledger())
        fresh = priority_from_portfolios(self.root, self.master, NOW)
        self.assertEqual(fresh["pins"], ())

    def test_unmapped_open_position_fails_closed(self):
        self.write(ledger(position(6000, 5)))
        with self.assertRaises(DataError):
            priority_from_portfolios(self.root, self.master, NOW)

    def test_staged_swing_and_positional_pending_entry_watches(self):
        for strategy, idx in (("swing", 3), ("positional", 4)):
            item = ledger(strategy=strategy)
            item["overnight_batches"] = [{
                "status": "STAGED", "execution_model": "NEXT_SESSION_INTRADAY_PAPER",
                "actions": [{"side": "BUY", "ticker": sym(idx)}]}]
            self.write(item, strategy)
        result = priority_from_portfolios(self.root, self.master, NOW)
        self.assertEqual(result["entry_watches"], (sym(3), sym(4)))


class FullUniverseTickScreenTests(unittest.TestCase):
    def test_quotes_older_than_ten_seconds_wait_for_fresh_research(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "full.json"
            cache = FullRotationCache(path, now=lambda: NOW, write_interval=0)
            cache.on_rotation({"status": "SUBSCRIPTION_REQUESTED", "page": 1,
                "pages": 1, "universe": 2, "active": [sym(1), sym(2)], "pinned": ()})
            cache.on_quote({"ticker": sym(1), "provider": "UPSTOX",
                "price": 102.0, "prev_close": 100.0,
                "time": (NOW - timedelta(seconds=11)).isoformat()})
            cache.on_quote({"ticker": sym(2), "provider": "UPSTOX",
                "price": 102.0, "prev_close": 100.0,
                "time": (NOW - timedelta(seconds=9)).isoformat()})
            self.assertEqual(cache.doc["screen"]["events_checked"], 1)
            self.assertEqual(fresh_research_quotes(cache.doc, NOW), {sym(2)})
            self.assertEqual(recent_movers(path, NOW, [sym(1), sym(2)]), [sym(2)])

    def test_5000_distinct_full_quote_events_are_pre_screened_not_filled(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "full-rotation.json"
            cache = FullRotationCache(path, now=lambda: NOW, write_interval=float("inf"))
            cache.set_status("CONNECTING", universe=5000)
            for page in range(3):
                first = page * 2000
                symbols = [sym(i) for i in range(first, min(first+2000, 5000))]
                cache.on_rotation({
                    "status": "SUBSCRIPTION_REQUESTED", "page": page + 1,
                    "pages": 3, "universe": 5000, "active": symbols, "pinned": ()})
                for ticker in symbols:
                    cache.on_quote({"ticker": ticker, "provider": "UPSTOX",
                                    "price": 102.0, "prev_close": 100.0,
                                    "bid": 101.9, "ask": 102.1,
                                    "time": NOW.isoformat()})
            screen = cache.doc["screen"]
            self.assertEqual(screen["events_checked"], 5000)
            self.assertEqual(screen["unique_tickers_checked"], 5000)
            self.assertEqual(screen["preliminary_price_hints"], 5000)
            self.assertFalse(screen["strategy_confirmed"])
            self.assertFalse(cache.doc["orders_possible"])
            self.assertEqual(len(cache.doc["quotes"]), 5000)

    def test_missing_close_or_crossed_book_never_claims_confirmed_strategy(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = FullRotationCache(Path(tmp) / "full.json", now=lambda: NOW,
                                      write_interval=float("inf"))
            cache.on_rotation({"status": "SUBSCRIPTION_REQUESTED", "page": 1,
                               "pages": 1, "universe": 2,
                               "active": [sym(1), sym(2)], "pinned": ()})
            cache.on_quote({"ticker": sym(1), "provider": "UPSTOX",
                            "price": 110.0, "prev_close": None, "time": NOW.isoformat()})
            cache.on_quote({"ticker": sym(2), "provider": "UPSTOX",
                            "price": 110.0, "prev_close": 100.0,
                            "bid": 110.5, "ask": 109.0, "time": NOW.isoformat()})
            self.assertEqual(cache.doc["screen"]["events_checked"], 2)
            self.assertEqual(cache.doc["screen"]["preliminary_price_hints"], 0)
            self.assertFalse(cache.doc["screen"]["strategy_confirmed"])


class FakeSdkModeTests(unittest.TestCase):
    def test_reuses_one_socket_and_never_exceeds_2000_full_keys(self):
        m = universe(5000)
        pinned = [sym(i) for i in range(1000)]
        events, changes = [], []

        class FakeSocket:
            def __init__(self, client, instrumentKeys, mode):
                self.keys = set(instrumentKeys)
                self.mode = mode
                self.callbacks = {}
                self.history = [("initial", len(self.keys))]
                self.peak = len(self.keys)
                events.append(self)

            def auto_reconnect(self, enabled):
                self.reconnect = enabled

            def on(self, name, fn):
                self.callbacks[name] = fn

            def unsubscribe(self, keys):
                self.keys.difference_update(keys)
                self.history.append(("unsub", len(self.keys)))

            def subscribe(self, keys, mode):
                self.keys.update(keys)
                self.history.append(("sub", len(self.keys)))
                self.peak = max(self.peak, len(self.keys))
                self.mode = mode

        sdk = types.SimpleNamespace(
            Configuration=lambda: types.SimpleNamespace(),
            ApiClient=lambda cfg: cfg, MarketDataStreamerV3=FakeSocket)
        supervisor = FullRotationSupervisor(m, pinned, lambda quote: None,
            on_rotation=lambda event: changes.append(event),
            dwell_seconds=5, credentials={"UPSTOX_ANALYTICS_TOKEN": "offline"})
        supervisor._active_provider = "UPSTOX"
        with patch.dict(sys.modules, {"upstox_client": sdk}):
            socket = supervisor._upstox_socket()
        supervisor._socket = socket
        supervisor._connected.set()
        supervisor._opened()
        self.assertEqual(socket.mode, "full")
        self.assertEqual(len(socket.keys), 2000)
        self.assertFalse(socket.reconnect)
        for _ in range(4):
            supervisor._last_rotation -= 6
            supervisor._sync_subscriptions()
            self.assertEqual(set(pinned) <= {supervisor._active_identities[k]
                                            for k in socket.keys}, True)
        self.assertEqual(len(events), 1)
        self.assertLessEqual(socket.peak, 2000)
        self.assertEqual(len(changes), 5)
        self.assertTrue(any(event["page"] == 4 for event in changes))
        self.assertEqual(set().union(*(set(page) for page in supervisor.plan.pages)), set(m))
        history = socket.history
        self.assertTrue(all(not (a[0] == "sub" and b[0] == "sub") for a, b in
                            zip(history, history[1:]) if a[1] >= 2000 and b[1] > 2000))

    def test_switch_socket_failure_disconnects_instead_of_fake_coverage(self):
        m = universe(2100)
        supervisor = FullRotationSupervisor(m, [], lambda row: None,
            dwell_seconds=5, credentials={"UPSTOX_ANALYTICS_TOKEN": "offline"})
        class Broken:
            def unsubscribe(self, _keys):
                raise OSError("simulated outage")
        supervisor._socket = Broken()
        supervisor._active_provider = "UPSTOX"
        supervisor._connected.set()
        supervisor._last_rotation -= 6
        supervisor._sync_subscriptions()
        self.assertTrue(supervisor._disconnected.is_set())
        self.assertEqual(supervisor._active_symbols, ())
        self.assertEqual(supervisor._active_identities, {})


class StreamCallbackFailureTests(unittest.TestCase):
    def test_protective_callback_exception_disconnects_and_rejects_old_data(self):
        ticker = sym(1)
        identity = "NSE_EQ|" + isin(1)
        statuses = []
        with tempfile.TemporaryDirectory() as tmp:
            supervisor = FullRotationSupervisor(
                universe(2), [], lambda _: (_ for _ in ()).throw(
                    OSError("protective ledger disk unavailable")),
                on_status=statuses.append, now=NOW,
                audit_path=Path(tmp) / "events.jsonl")
            supervisor._active_provider = "UPSTOX"
            packet = {"feeds": {identity: {"ltpc": {
                "ltp": 100.0, "cp": 99.0,
                "ltt": str(int(NOW.timestamp()*1000))}}}}
            supervisor._message("UPSTOX", packet, {identity: ticker})
            self.assertTrue(supervisor._disconnected.is_set())
            self.assertEqual(statuses[-1]["status"], "DISCONNECTED")
            self.assertEqual(statuses[-1]["reason"], "PROTECTIVE_PIPELINE_FAILED")

    def test_subscribe_callback_first_quote_is_routed_not_discarded(self):
        ticker1, ticker2 = sym(1), sym(2)
        quotes = []
        supervisor = FullRotationSupervisor(
            universe(3), [], quotes.append, now=NOW, dwell_seconds=5)
        supervisor._active_provider = "UPSTOX"
        # Force narrow, two-key synthetic pages without changing the
        # actual official 2,000-key production capacity.
        supervisor.plan = make_pages(universe(3), capacity=2)
        supervisor._page = 0
        supervisor._active_symbols = supervisor.plan.pages[0]
        supervisor._active_identities = supervisor._identity_map(
            supervisor._active_symbols)
        class SynchronousSocket:
            def unsubscribe(self, symbols):
                pass
            def subscribe(self, identities, mode):
                for identity in identities:
                    packet = {"feeds": {identity: {"ltpc": {
                        "ltp": 101.0, "cp": 100.0,
                        "ltt": str(int(NOW.timestamp()*1000))}}}}
                    supervisor._message("UPSTOX", packet,
                                        supervisor._identity_snapshot())
        supervisor._socket = SynchronousSocket()
        supervisor._connected.set()
        supervisor._last_rotation -= 10
        supervisor._sync_subscriptions()
        self.assertIn(sym(2), [row["ticker"] for row in quotes])


class RotationLatencyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "latency.json"
        self.clock = [0.0]
        self.telemetry = StreamLatencyTelemetry(
            self.path, now=lambda: NOW,
            monotonic=lambda: self.clock[0], write_interval=0)

    def test_real_event_timing_percentiles_and_no_pseudo_ack(self):
        self.telemetry.on_status({"provider": "UPSTOX", "status": "CONNECTED"})
        self.telemetry.mode_event("BEGIN", [sym(1)])
        self.clock[0] += .023
        self.telemetry.mode_event("SENT", [sym(1)])
        self.clock[0] += .087
        self.telemetry.on_quote({"provider": "UPSTOX", "ticker": sym(1),
                                 "time": (NOW-timedelta(milliseconds=150)).isoformat(),
                                 "bid": 100.0, "ask": 100.1})
        doc = read_latency(self.path, now=NOW)
        self.assertEqual(doc["status"], "OBSERVING")
        self.assertEqual(doc["pending_full"], 0)
        self.assertAlmostEqual(doc["metrics"]["mode_command_ms"]["last_ms"], 23.0)
        self.assertAlmostEqual(doc["metrics"]["switch_to_first_full_quote_ms"]["last_ms"], 110.0)
        self.assertAlmostEqual(doc["metrics"]["trade_to_callback_ms"]["last_ms"], 150.0)
        self.assertEqual(doc["metrics"]["trade_to_callback_ms"]["samples"], 1)
        old = read_latency(self.path, now=NOW+timedelta(minutes=3))
        self.assertEqual(old["status"], "STALE")
        self.assertIsNone(old["metrics"]["mode_command_ms"]["last_ms"])

    def test_arrival_time_excludes_cache_persistence_delay(self):
        self.telemetry.on_status({"provider": "UPSTOX", "status": "CONNECTED"})
        self.telemetry.mode_event("BEGIN", [sym(1)])
        self.clock[0] = .1
        arrived = NOW - timedelta(milliseconds=120)
        self.clock[0] = 5.0  # protective cache work finished later
        self.telemetry.on_quote({"provider": "UPSTOX", "ticker": sym(1),
            "time": (arrived - timedelta(milliseconds=70)).isoformat(),
            "bid": 100.0, "ask": 100.1}, received=arrived,
            arrival_tick=.1)
        metrics = read_latency(self.path, now=NOW)["metrics"]
        self.assertEqual(metrics["trade_to_callback_ms"]["last_ms"], 70.0)
        self.assertEqual(metrics["switch_to_first_full_quote_ms"]["last_ms"], 100.0)

    def test_fast_pages_do_not_accumulate_ghost_pending_depth(self):
        self.telemetry.on_status({"provider": "UPSTOX", "status": "CONNECTING"})
        previous = ()
        for page in range(6):
            fresh = tuple(sym(page * 1200 + i) for i in range(1200))
            if previous:
                self.telemetry.mode_event("REVOKE", previous)
            self.telemetry.mode_event("BEGIN", fresh)
            self.telemetry.mode_event("SENT", fresh)
            self.assertEqual(read_latency(self.path)["pending_full"], 1200)
            previous = fresh
        self.telemetry.on_status({"provider": "UPSTOX", "status": "CONNECTING"})
        reset = read_latency(self.path)
        self.assertEqual(reset["pending_full"], 0)
        self.assertEqual(reset["metrics"]["mode_command_ms"]["samples"], 0)

    def test_disconnected_or_future_tick_reports_no_fabricated_latency(self):
        self.telemetry.on_status({"provider": "UPSTOX", "status": "DISCONNECTED"})
        self.telemetry.on_quote({"provider": "UPSTOX", "ticker": sym(1),
            "time": (NOW+timedelta(seconds=1)).isoformat(), "bid": 1, "ask": 2})
        doc = read_latency(self.path)
        self.assertIsNone(doc["metrics"]["trade_to_callback_ms"]["last_ms"])
        self.assertEqual(doc["pending_full"], 0)


class ProtectiveQuoteIsolationTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "win32", "Windows file sharing retry")
    def test_transient_depth_replace_lock_retries_without_losing_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "depth.json"
            cache = StreamQuoteCache(path, now=lambda: NOW)
            import os
            real_replace = os.replace
            attempts = []
            def briefly_locked(source, target):
                attempts.append(1)
                if len(attempts) < 3:
                    raise PermissionError("temporary sharing lock")
                return real_replace(source, target)
            with patch("india_trader.stream_cache.os.replace", side_effect=briefly_locked):
                cache.reset(status="CONNECTING")
            self.assertEqual(len(attempts), 3)
            self.assertEqual(read_depth_snapshot(path)["status"], "CONNECTING")

    def test_advisory_cache_disk_failure_cannot_swallow_protective_depth(self):
        instance = object.__new__(FullRotationBridge)
        instance.now = lambda: NOW
        seen = []
        instance.depth_cache = type("Depth", (), {
            "on_quote": lambda self, quote: seen.append(("protect", quote["ticker"]))})()
        instance.full_cache = type("Broad", (), {
            "on_quote": lambda self, quote: (_ for _ in ()).throw(
                OSError("simulated disk-full research cache"))})()
        instance.latency = type("Latency", (), {
            "on_quote": lambda self, quote, **kwargs: seen.append(("latency", quote["ticker"]))})()
        instance._quote({"ticker": sym(4), "bid": 101.0, "ask": 101.1})
        self.assertEqual(seen, [("protect", sym(4)), ("latency", sym(4))])

    def test_advisory_runtime_failure_does_not_disconnect_protective_feed(self):
        instance = object.__new__(FullRotationBridge)
        instance.now = lambda: NOW
        seen = []
        instance.depth_cache = type("Depth", (), {
            "on_quote": lambda self, quote: seen.append(quote["ticker"])})()
        instance.latency = type("Latency", (), {
            "on_quote": lambda self, quote, **kwargs: (_ for _ in ()).throw(
                RuntimeError("advisory failure"))})()
        instance.full_cache = type("Broad", (), {
            "on_quote": lambda self, quote: (_ for _ in ()).throw(
                KeyError("advisory failure"))})()
        instance._quote({"ticker": sym(4), "bid": 101.0, "ask": 101.1})
        self.assertEqual(seen, [sym(4)])


class HealthAndSnapshotIntegrityTests(unittest.TestCase):
    def test_malformed_full_cache_cannot_break_dashboard_reader(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "full.json"
            bad = {"version": 1, "status": "CONNECTED",
                   "provider": "UPSTOX", "paper_only": True,
                   "orders_possible": False, "quotes": {},
                   "active": [], "universe": 2,
                   "updated_at": NOW.isoformat()}
            path.write_text(json.dumps(bad))
            self.assertIsNone(read_rotation_snapshot(path))
            cache = FullRotationCache(path, now=lambda: NOW)
            cache.set_status("CONNECTING", universe=2)
            self.assertIsNotNone(read_rotation_snapshot(path, now=NOW))

    def test_fifo_overflow_does_not_mark_socket_liveness_unhealthy(self):
        from unittest.mock import patch
        from contextlib import redirect_stdout
        from io import StringIO
        from india_trader.full_rotation_bridge import main
        from datetime import time
        snap = {
            "status": "CONNECTED", "provider": "UPSTOX", "page": 1,
            "pages": 3, "universe": 3000, "active": [sym(0)],
            "received_this_page": 1, "pinned": [sym(0)],
            "protected": 1, "protected_overflow": 1,
            "paper_only": True, "orders_possible": False}
        with (
            tempfile.TemporaryDirectory() as tmp,
            redirect_stdout(StringIO()) as output,
            patch("india_trader.full_rotation_bridge.datetime") as clock,
            patch("india_trader.full_rotation_bridge.nse_session",
                  return_value=(time(9, 15), time(15, 15))),
            patch("india_trader.full_rotation_bridge.read_rotation_snapshot",
                  return_value=snap),
            patch("india_trader.full_rotation_bridge.read_latency",
                  return_value=None),
        ):
            clock.now.return_value = NOW
            code = main(["health", "--root", tmp])
        self.assertEqual(code, 0)
        payload = json.loads(output.getvalue())
        self.assertEqual(payload["status"], "HEALTHY")
        self.assertEqual(payload["protection_status"], "DEGRADED_FIFO_OVERFLOW")


class RotationBridgeTests(unittest.TestCase):
    def test_verified_special_session_and_in_place_fifo_reallocation(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "trader/state").mkdir(parents=True)
        (root / "trader/universe.txt").write_text("".join(
            f"{sym(i)}|Listed NSE cash equity|{isin(i)}\n" for i in range(5000)),
            encoding="utf-8")
        ledger_file = root / "trader/state/paper-lifecycle.json"
        ledger_file.write_text(json.dumps(ledger(position(0, 10))))
        made = []
        class FakeSupervisor:
            def __init__(self, master, pinned, on_quote, on_status, **kw):
                self.master = master
                self.pinned = tuple(pinned)
                self.stopped = Event()
                made.append(self)

            def run(self):
                self.stopped.wait()

            def set_pinned(self, pinned):
                self.pinned = tuple(pinned)

            def stop(self):
                self.stopped.set()

        clock = datetime(2026, 11, 8, 18, 42, tzinfo=IST)  # synthetic special NSE session
        def special(_day, **kwargs):
            return time(18, 30), time(19, 30)
        bridge = FullRotationBridge(root, now=lambda: clock,
            credentials={"UPSTOX_ANALYTICS_TOKEN": "synthetic-only"},
            supervisor_factory=FakeSupervisor)
        with (patch("india_trader.full_rotation_bridge.nse_session",
                    side_effect=special),
              patch("india_trader.full_rotation_bridge.load_nifty500_master",
                    return_value=universe(500))):
            try:
                bridge.sync()
                self.assertEqual(len(made), 1)
                self.assertEqual(len(made[0].master), 500)
                self.assertEqual(made[0].pinned, (sym(0),))
                ledger_file.write_text(json.dumps(ledger(position(1, 8))))
                bridge.sync()
                self.assertEqual(len(made), 1)
                self.assertEqual(made[0].pinned, (sym(1),))
                clock = clock + timedelta(hours=2)
                bridge.sync()
                self.assertEqual(bridge.depth_cache.doc["status"], "MARKET_CLOSED")
                self.assertEqual(bridge.full_cache.doc["status"], "MARKET_CLOSED")
            finally:
                bridge.stop()


if __name__ == "__main__":
    unittest.main()
