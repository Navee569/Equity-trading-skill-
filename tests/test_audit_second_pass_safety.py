"""Second-pass safety regressions: emergency halt, reconnects, quote sessions,
and reuse of completed overnight universe research.

Synthetic fixtures only: no broker calls, no real orders, no credentials.
"""
from tests.nifty500_fixture import allow_synthetic_nifty500
from datetime import datetime, timedelta, time
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from india_trader.auto_paper_broker import LocalPaperBroker
from india_trader.core import IST
from india_trader.entry_control import (EntryControlError, read_control,
                                        set_control, control_path)
from india_trader.stream_cache import StreamQuoteCache, fresh_quote, read_snapshot
from india_trader import overnight_universe
from india_trader.overnight_paper import initialize
from india_trader.overnight_settings import DEFAULT
from tests.test_step5_swing_daily import FakeManager, fetch_source

TICKER = "RELIANCE.NS"
TIME = datetime(2026, 11, 5, 11, 0, 0, tzinfo=IST)


class EmergencyHaltSafetyTests(unittest.TestCase):
    def test_dangling_and_redirected_symlinks_fail_closed(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "valid.json"
            set_control(target, False, "fixture", now=TIME)
            link = root / "entry-control.json"
            try:
                link.symlink_to(root / "missing.json")
            except (OSError, NotImplementedError):
                self.skipTest("symlinks unavailable on this filesystem")
            self.assertTrue(read_control(link)["halted"])
            with self.assertRaises(EntryControlError):
                read_control(link, strict=True)
            with self.assertRaises(EntryControlError):
                set_control(link, False, now=TIME)
            link.unlink()
            link.symlink_to(target)
            self.assertTrue(read_control(link)["halted"])
            with self.assertRaises(EntryControlError):
                set_control(link, False, now=TIME)
            self.assertFalse(read_control(target)["halted"])

    def test_unpredictable_control_temp_never_follows_legacy_symlink(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            victim = root / "victim.txt"
            victim.write_text("PRESERVE", encoding="utf-8")
            control = root / "entry-control.json"
            try:
                control.with_name(control.name + ".tmp").symlink_to(victim)
            except (OSError, NotImplementedError):
                self.skipTest("symlinks unavailable on this filesystem")
            result = set_control(control, True, "emergency", now=TIME)
            self.assertTrue(result["halted"])
            self.assertEqual(victim.read_text(encoding="utf-8"), "PRESERVE")


class ReconnectQuoteSafetyTests(unittest.TestCase):
    def test_same_provider_reconnect_clears_last_socket_quotes(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "quotes.json"
            cache = StreamQuoteCache(path, now=lambda: TIME)
            cache.reset([TICKER], status="CONNECTING")
            cache.on_status({"provider": "UPSTOX", "status": "CONNECTED"})
            quote = {"ticker": TICKER, "provider": "UPSTOX", "price": 100,
                     "bid": 99.9, "ask": 100.1, "time": TIME.isoformat()}
            cache.on_quote(quote)
            self.assertIsNotNone(fresh_quote(path, TICKER, TIME))
            cache.on_status({"provider": "UPSTOX", "status": "CONNECTING"})
            self.assertEqual(read_snapshot(path)["quotes"], {})
            cache.on_status({"provider": "UPSTOX", "status": "CONNECTED"})
            self.assertIsNone(fresh_quote(path, TICKER, TIME))
            cache.on_quote(quote)
            self.assertIsNotNone(fresh_quote(path, TICKER, TIME))
            # A reconnect sometimes arrives without a CONNECTING transition.
            cache.on_status({"provider": "UPSTOX", "status": "CONNECTED"})
            self.assertIsNone(fresh_quote(path, TICKER, TIME))


class IntradayFillTimingSafetyTests(unittest.TestCase):
    def _broker(self):
        order = {"id": "EXIT|fixture", "ticker": TICKER, "side": "SELL",
                 "quantity": 1, "filled_quantity": 0, "status": "PENDING",
                 "reserved_inr": 0.0}
        state = {"events": [], "orders": [order], "positions": []}
        settings = {"intraday_book_required": True,
                    "session_root": ".", "max_quote_age_seconds": 30,
                    "max_volume_participation_pct": 100,
                    "slippage_bps_per_side": 0,
                    "modeled_cost_bps_per_side": 0,
                    "fixed_fee_inr_per_fill": 0}
        return LocalPaperBroker(state, settings), order

    def test_preopen_quote_cannot_create_continuous_market_fill(self):
        now = datetime(2026, 11, 5, 9, 15, 5, tzinfo=IST)
        quote = {"ticker": TICKER, "provider": "UPSTOX",
                 "time": (now - timedelta(seconds=6)).isoformat(),
                 "price": 100, "bid": 99.9, "ask": 100.1,
                 "bid_quantity": 10, "ask_quantity": 10}
        broker, order = self._broker()
        with patch("india_trader.market_scanner.session",
                   return_value=(time(9, 15), time(15, 30))):
            with self.assertRaisesRegex(ValueError, "originated outside"):
                broker.fill(order, now, quote, 100, now.isoformat())
        self.assertEqual(order["status"], "PENDING")
        self.assertEqual(broker.state["events"], [])

    def test_in_session_quote_passes_clock_gate(self):
        now = datetime(2026, 11, 5, 9, 15, 5, tzinfo=IST)
        quote = {"ticker": TICKER, "provider": "UPSTOX",
                 "time": (now - timedelta(seconds=2)).isoformat(),
                 "price": 100, "bid": 99.9, "ask": 100.1,
                 "bid_quantity": 10, "ask_quantity": 10}
        broker, order = self._broker()
        with patch("india_trader.market_scanner.session",
                   return_value=(time(9, 15), time(15, 30))):
            self.assertIsNone(broker.fill(order, now, quote, 100, now.isoformat()))
        self.assertEqual(order["status"], "CANCELLED")
        self.assertEqual(broker.state["events"][-1]["kind"], "CANCELLED")


class OvernightRecoverySafetyTests(unittest.TestCase):
    def setUp(self):
        allow_synthetic_nifty500(self, overnight_members=True)

    def setup_strategy(self, root):
        (root / "trader/settings").mkdir(parents=True)
        (root / "trader/universe.txt").write_text("TEST.NS\n", encoding="utf-8")
        settings = {**DEFAULT, "automation_enabled": True, "universe_enabled": True}
        (root / "trader/settings/overnight_automation.json").write_text(
            json.dumps(settings), encoding="utf-8")
        now = datetime(2026, 11, 4, 0, 30, tzinfo=IST)
        initialize(root, "swing", 500000, now=now)
        return now

    def test_research_only_then_real_run_reuses_completed_history(self):
        with TemporaryDirectory(dir=Path.cwd()) as tmp:
            root = Path(tmp)
            now = self.setup_strategy(root)
            first = overnight_universe.once(
                root, now=now, manager=FakeManager(),
                history_fetcher=fetch_source(), research_only=True, swing_only=True)
            self.assertEqual(first["staging"]["swing"], "RESEARCH_ONLY_NO_PAPER_ORDERS")
            class NoRefetch:
                def fetch_daily(self, *args, **kwargs):
                    raise AssertionError("completed symbol should not refetch")
            with patch("india_trader.overnight_universe.stage",
                       return_value={"status": "STAGED"}) as stage:
                second = overnight_universe.once(
                    root, now=now, manager=NoRefetch(),
                    history_fetcher=fetch_source(), swing_only=True)
            self.assertEqual(second["status"], "COMPLETE")
            self.assertEqual(second["staging"]["swing"], "STAGED")
            stage.assert_called_once()

    def test_halted_buy_gate_is_visible_and_retries_on_resume(self):
        with TemporaryDirectory(dir=Path.cwd()) as tmp:
            root = Path(tmp)
            now = self.setup_strategy(root)
            halt_path = control_path(root / "trader/state/paper-lifecycle.json")
            set_control(halt_path, True, "emergency", now=now)
            with patch("india_trader.overnight_universe.stage",
                       return_value={"status": "NO_ACTIONS"}):
                first = overnight_universe.once(
                    root, now=now, manager=FakeManager(),
                    history_fetcher=fetch_source(), swing_only=True)
            self.assertEqual(first["status"], "SCREEN_BLOCKED")
            self.assertEqual(first["staging"]["swing"], "GLOBAL_ENTRY_HALT")
            set_control(halt_path, False, "resume", now=now)
            class NoRefetch:
                def fetch_daily(self, *args, **kwargs):
                    raise AssertionError("completed symbol should not refetch")
            with patch("india_trader.overnight_universe.stage",
                       return_value={"status": "STAGED"}) as stage:
                second = overnight_universe.once(
                    root, now=now, manager=NoRefetch(),
                    history_fetcher=fetch_source(), swing_only=True)
            self.assertEqual(second["status"], "COMPLETE")
            self.assertEqual(second["staging"]["swing"], "STAGED")
            stage.assert_called_once()



    def test_later_initialized_positional_account_reuses_swing_only_pass(self):
        with TemporaryDirectory(dir=Path.cwd()) as tmp:
            root = Path(tmp)
            now = self.setup_strategy(root)
            config = root / "trader/settings/overnight_automation.json"
            settings = json.loads(config.read_text(encoding="utf-8"))
            settings["positional"]["review_weekday"] = 1  # Tuesday source
            config.write_text(json.dumps(settings), encoding="utf-8")
            with patch("india_trader.overnight_universe.stage",
                       return_value={"status": "STAGED"}):
                first = overnight_universe.once(
                    root, now=now, manager=FakeManager(),
                    history_fetcher=fetch_source(), swing_only=True)
            self.assertEqual(first["status"], "COMPLETE")
            self.assertNotIn("positional", first["staging"])
            initialize(root, "positional", 500000, now=now)
            class NoRefetch:
                def fetch_daily(self, *args, **kwargs):
                    raise AssertionError("saved universe must not be fetched again")
            positional_report = {"status": "SCANNED", "as_of": "2026-11-03",
                                 "proposals": []}
            with patch("india_trader.overnight_universe.stage",
                       return_value={"status": "STAGED"}) as stage, \
                 patch("india_trader.positional_scan.screen_positional",
                       return_value=positional_report):
                second = overnight_universe.once(
                    root, now=now, manager=NoRefetch(),
                    history_fetcher=fetch_source(), swing_only=False)
            self.assertEqual(second["status"], "COMPLETE")
            self.assertEqual(second["staging"]["positional"], "STAGED")
            self.assertEqual(stage.call_count, 2)


if __name__ == "__main__":
    unittest.main()
