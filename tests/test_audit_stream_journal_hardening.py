"""Regression tests for corrupt portfolio evidence and untrusted stream inputs.

All data is synthetic; no broker credentials, market calls or real orders.
"""
from datetime import datetime
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from india_trader.core import DataError, IST
from india_trader.full_rotation_cache import FullRotationCache
from india_trader.market_streams import parse_upstox_message
from india_trader.overnight_trigger_journal import JournalError, capture_crossings
from india_trader.paper_lifecycle import LifecycleError, _blank, _save, _state
from india_trader.stream_cache import StreamQuoteCache, fresh_quote, read_snapshot

NOW = datetime(2026, 11, 5, 11, 0, 1, tzinfo=IST)
KEY = "NSE_EQ|INE002A01018"
OTHER_KEY = "NSE_EQ|INE467B01029"
TICKER = "RELIANCE.NS"


def tick():
    return {"ticker": TICKER, "provider": "UPSTOX", "price": 100.0,
            "bid": 99.9, "ask": 100.1, "time": NOW.isoformat()}


class StrictUpstoxNormalizationTests(unittest.TestCase):
    def test_malformed_full_book_isolated_from_other_feed_rows(self):
        ltpc = {"ltp": 100.0, "ltt": str(int(NOW.timestamp() * 1000))}
        packet = {"feeds": {
            KEY: {"ltpc": ltpc},
            OTHER_KEY: {"ltpc": ltpc, "fullFeed": {"marketFF": ["bad"]}},
        }}
        mapped = {KEY: TICKER, OTHER_KEY: "TCS.NS"}
        self.assertEqual([r["ticker"] for r in parse_upstox_message(
            packet, mapped, NOW, ignore_invalid_quotes=True)], [TICKER])
        with self.assertRaises(DataError):
            parse_upstox_message(packet, mapped, NOW)

    def test_boolean_prices_and_depth_are_not_real_quotes(self):
        at = str(int(NOW.timestamp() * 1000))
        with self.assertRaises(DataError):
            parse_upstox_message({"feeds": {KEY: {"ltpc": {
                "ltp": True, "ltt": at}}}}, {KEY: TICKER}, NOW)
        with self.assertRaises(DataError):
            parse_upstox_message({"feeds": {KEY: {"fullFeed": {
                "marketFF": {"ltpc": {"ltp": 1, "ltt": at},
                             "marketLevel": {"bidAskQuote": [
                                 {"bidP": True, "askP": True}]}}
            }}}}, {KEY: TICKER}, NOW)
        sanitized = parse_upstox_message({"feeds": {KEY: {"ltpc": {
            "ltp": 100, "ltt": at, "cp": True}}}}, {KEY: TICKER}, NOW)
        self.assertIsNone(sanitized[0]["prev_close"])


class ProtectiveJournalFailClosedTests(unittest.TestCase):
    def test_partial_depth_is_unusable_source_not_a_durable_journal_failure(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'stream.json'
            cache = StreamQuoteCache(path, now=lambda: NOW)
            cache.reset([TICKER], status='CONNECTING')
            cache.on_status({'provider': 'UPSTOX', 'status': 'CONNECTED'})
            cache.on_quote({**tick(), 'bid': None, 'ask': None})
            doc = read_snapshot(path)
            self.assertEqual(doc['trigger_source_status'], 'UNUSABLE_QUOTE')
            self.assertNotEqual(doc.get('trigger_journal_status'), 'DEGRADED')
            self.assertIsNone(fresh_quote(path, TICKER, NOW, snapshot=doc))
            cache.on_quote(tick())
            self.assertEqual(cache.doc['trigger_journal_status'], 'OK')

    def test_transient_journal_io_retries_identical_observation(self):
        from unittest.mock import patch
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'stream.json'
            cache = StreamQuoteCache(path, now=lambda: NOW)
            cache.reset([TICKER], status='CONNECTING')
            cache.on_status({'provider': 'UPSTOX', 'status': 'CONNECTED'})
            with patch('india_trader.overnight_trigger_journal.capture_crossings', side_effect=[FileNotFoundError(2, 'atomic replacement race'), 0]) as capture:
                cache.on_quote(tick())
            self.assertEqual(cache.doc['trigger_journal_status'], 'OK')
            self.assertEqual(capture.call_count, 2)
            self.assertEqual(capture.call_args_list[0], capture.call_args_list[1])

    def test_real_journal_failure_is_diagnostic_and_stays_latched(self):
        from unittest.mock import patch
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'stream.json'
            cache = StreamQuoteCache(path, now=lambda: NOW)
            cache.reset([TICKER], status='CONNECTING')
            cache.on_status({'provider': 'UPSTOX', 'status': 'CONNECTED'})
            with patch('india_trader.overnight_trigger_journal.capture_crossings', side_effect=OSError(13, 'private details')):
                cache.on_quote(tick())
            cache.on_quote({**tick(), 'bid': None, 'ask': None})
            cache.on_quote(tick())
            doc = read_snapshot(path)
            self.assertEqual(doc['trigger_journal_status'], 'DEGRADED')
            self.assertEqual(doc['trigger_journal_error']['errno'], 13)
            self.assertNotIn('private details', json.dumps(doc))

    def test_absent_accounts_are_different_from_corrupt_accounts(self):
        with TemporaryDirectory() as folder:
            state = Path(folder) / "trader/state"
            self.assertEqual(capture_crossings(state, tick(), NOW), 0)
            ledger = state / "overnight/swing/ledger.json"
            ledger.parent.mkdir(parents=True)
            valid = {"portfolio_id": "overnight-swing",
                     "overnight_strategy": "swing", "mode": "PAPER_ONLY",
                     "account_kind": "OVERNIGHT_PAPER",
                     "orders_possible": False, "positions": []}
            ledger.write_text(json.dumps(valid), encoding="utf-8")
            self.assertEqual(capture_crossings(state, tick(), NOW), 0)
            for invalid in ("{broken", "[]", json.dumps({**valid, "positions": {}}),
                            json.dumps({**valid, "positions": [{"quantity": 5}]})):
                ledger.write_text(invalid, encoding="utf-8")
                with self.subTest(invalid=invalid), self.assertRaises(JournalError):
                    capture_crossings(state, tick(), NOW)

    def test_bad_ledger_marks_stream_journal_degraded(self):
        with TemporaryDirectory() as folder:
            state = Path(folder) / "trader/state"
            ledger = state / "overnight/swing/ledger.json"
            ledger.parent.mkdir(parents=True)
            ledger.write_text("{}", encoding="utf-8")
            path = state / "market-stream-quotes.json"
            cache = StreamQuoteCache(path, now=lambda: NOW)
            cache.reset([TICKER], status="CONNECTING")
            cache.on_status({"provider": "UPSTOX", "status": "CONNECTED"})
            cache.on_quote(tick())
            self.assertEqual(read_snapshot(path)["trigger_journal_status"], "DEGRADED")


class StreamSnapshotIntegrityTests(unittest.TestCase):
    def test_supplied_snapshot_must_be_paper_only_and_prices_numeric(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "stream.json"
            cache = StreamQuoteCache(path, now=lambda: NOW)
            cache.reset([TICKER], status="CONNECTING")
            cache.on_status({"provider": "UPSTOX", "status": "CONNECTED"})
            cache.on_quote(tick())
            doc = read_snapshot(path)
            self.assertIsNotNone(fresh_quote(path, TICKER, NOW, snapshot=doc))
            doc["orders_possible"] = True
            self.assertIsNone(fresh_quote(path, TICKER, NOW, snapshot=doc))
            doc["orders_possible"] = False
            doc["quotes"][TICKER].update(price=True, bid=True, ask=True)
            self.assertIsNone(fresh_quote(path, TICKER, NOW, snapshot=doc))

    def test_depth_and_rotation_writes_do_not_follow_fixed_tmp_symlinks(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            victim = root / "victim.txt"
            victim.write_text("UNCHANGED", encoding="utf-8")
            depth_path = root / "stream.json"
            depth = StreamQuoteCache(depth_path, now=lambda: NOW)
            depth.reset([TICKER], status="CONNECTING")
            depth.on_status({"provider": "UPSTOX", "status": "CONNECTED"})
            legacy_temp = depth_path.with_name(depth_path.name + ".tmp")
            try:
                legacy_temp.symlink_to(victim)
            except (OSError, NotImplementedError):
                self.skipTest("this environment does not permit symbolic links")
            depth.on_quote(tick())
            self.assertEqual(victim.read_text(encoding="utf-8"), "UNCHANGED")
            valid = root / "valid-snapshot.json"
            valid.write_text(depth_path.read_text(encoding="utf-8"), encoding="utf-8")
            depth_path.unlink()
            depth_path.symlink_to(valid)
            self.assertIsNone(read_snapshot(depth_path))
            with self.assertRaises(OSError):
                depth.reset([TICKER])
            self.assertEqual(victim.read_text(encoding="utf-8"), "UNCHANGED")

            rotation_path = root / "market-full-rotation.json"
            rotation = FullRotationCache(rotation_path, now=lambda: NOW)
            rotation.set_status("CONNECTING", universe=2)
            rotation_tmp = rotation_path.with_name(rotation_path.name + ".tmp")
            rotation_tmp.symlink_to(victim)
            rotation.set_status("UNAVAILABLE", universe=2)
            self.assertEqual(victim.read_text(encoding="utf-8"), "UNCHANGED")

    def test_paper_ledger_writes_do_not_follow_fixed_tmp_symlinks(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            victim = root / "victim.txt"
            victim.write_text("UNCHANGED", encoding="utf-8")
            path = root / "paper.json"
            state = _blank({"initial_capital_inr": 5000})
            legacy_temp = path.with_name(path.name + ".tmp")
            try:
                legacy_temp.symlink_to(victim)
            except (OSError, NotImplementedError):
                self.skipTest("this environment does not permit symbolic links")
            _save(path, state)
            self.assertEqual(victim.read_text(encoding="utf-8"), "UNCHANGED")
            self.assertEqual(_state(path, {"initial_capital_inr": 5000})["cash_inr"], 5000)
            path.unlink()
            path.symlink_to(victim)
            with self.assertRaises(LifecycleError):
                _state(path, {"initial_capital_inr": 5000})
            with self.assertRaises(LifecycleError):
                _save(path, state)
            self.assertEqual(victim.read_text(encoding="utf-8"), "UNCHANGED")


if __name__ == "__main__":
    unittest.main()
