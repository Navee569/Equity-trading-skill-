"""Provider diagnostics must retain every cooperating process's JSON record."""
import json
from pathlib import Path
import multiprocessing
import tempfile
import unittest
from india_trader.market_data_manager import MarketDataManager
from india_trader.provider_audit import read, segments_path


def _append_records(path, identity):
    manager = MarketDataManager(audit_path=path)
    for i in range(40):
        manager._audit({'writer': identity, 'sequence': i, 'padding': 'x' * 400})


class ProviderAuditConcurrencyTests(unittest.TestCase):
    def test_independent_writers_preserve_complete_unique_records(self):
        context = multiprocessing.get_context('spawn')
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'events.jsonl'
            workers = [context.Process(target=_append_records, args=(path, i)) for i in range(8)]
            try:
                for worker in workers:
                    worker.start()
                for worker in workers:
                    worker.join(30)
                self.assertTrue(all(not worker.is_alive() for worker in workers))
                self.assertEqual([worker.exitcode for worker in workers], [0] * 8)
                rows = read(path).events
                self.assertEqual(len(rows), 320)
                self.assertEqual(len({(r['writer'], r['sequence']) for r in rows}), 320)
            finally:
                for worker in workers:
                    if worker.is_alive():
                        worker.terminate()
                        worker.join(5)


    def test_interrupted_original_tail_is_preserved_without_consuming_new_event(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'events.jsonl'
            original = b'{"original_interrupted":'
            path.write_bytes(original)
            MarketDataManager(audit_path=path)._audit({'kind': 'new_complete_event'})
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(read(path).events, [{'kind': 'new_complete_event'}])
            self.assertEqual(read(path).invalid_lines, 1)


    def test_full_feed_status_is_bounded_without_losing_instrument_provenance(self):
        from datetime import datetime, timedelta, timezone
        at = datetime(2026, 11, 18, 4, 0, tzinfo=timezone.utc)
        manager = MarketDataManager(audit_path=None)
        events = []
        manager._audit = events.append
        for i in range(500):
            manager._selected(f"TEST{i}.NS", "UPSTOX", at, capability="stream")
        self.assertEqual(sum(e["kind"] == "provider_validated" for e in events), 1)
        selected = [e for e in events if e["kind"] == "provider_selected"]
        self.assertEqual(len({e["ticker"] for e in selected}), 500)
        manager._selected("TEST0.NS", "UPSTOX", at + timedelta(seconds=1), capability="stream")
        self.assertEqual(sum(e["kind"] == "provider_validated" for e in events), 2)
        manager._selected("TEST0.NS", "FYERS", at + timedelta(seconds=1), capability="stream")
        self.assertEqual(events[-1]["kind"], "provider_switch")
        self.assertEqual(events[-1]["ticker"], "TEST0.NS")
        self.assertEqual(manager.last_source[("TEST0.NS", "stream")], "FYERS")


    def test_separate_managers_and_threads_in_one_process_share_one_writer_safely(self):
        from concurrent.futures import ThreadPoolExecutor
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "events.jsonl"
            managers = [MarketDataManager(audit_path=path) for _ in range(4)]
            with ThreadPoolExecutor(max_workers=8) as pool:
                list(pool.map(lambda i: managers[i % 4]._audit({"sequence": i}), range(100)))
            rows = read(path).events
            self.assertEqual(len(rows), 100)
            self.assertEqual({r["sequence"] for r in rows}, set(range(100)))
            self.assertEqual(len(list(segments_path(path).glob("*/*.jsonl"))), 1)

    def test_legacy_auth_failure_and_new_segment_recovery_merge_by_actual_event_time(self):
        from datetime import datetime, timedelta, timezone
        from unittest.mock import patch
        from india_trader.market_data_manager import provider_token_status
        from tests.test_market_data_manager import env
        at = datetime(2026, 11, 19, 2, 0, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as folder, env(UPSTOX_ANALYTICS_TOKEN="dummy-private"):
            root = Path(folder)
            path = root / "trader/state/data-provider-events.jsonl"
            path.parent.mkdir(parents=True)
            original = json.dumps({"at": at.isoformat(), "kind": "provider_failed",
                                   "provider": "UPSTOX", "reason": "AUTH"}) + chr(10)
            path.write_text(original)
            MarketDataManager(path)._audit({"at": (at + timedelta(seconds=1)).isoformat(),
                                           "kind": "provider_validated", "provider": "UPSTOX"})
            result = provider_token_status(root, at + timedelta(seconds=2), compose_dir=root / "missing")
            self.assertEqual(result["upstox"]["auth_status"], "VERIFIED")
            self.assertEqual(path.read_text(), original)
            self.assertNotIn("dummy-private", json.dumps(result))

    def test_reader_discloses_omitted_writers_instead_of_certifying_auth(self):
        from datetime import datetime, timezone
        from tests.test_market_data_manager import env
        from india_trader.market_data_manager import provider_token_status
        at = datetime(2026, 11, 19, 2, 0, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as folder, env(UPSTOX_ANALYTICS_TOKEN="dummy-private"):
            root = Path(folder)
            path = root / "trader/state/data-provider-events.jsonl"
            bucket = segments_path(path) / "20261119T02"
            bucket.mkdir(parents=True)
            for i in range(130):
                (bucket / (f"{i:020d}-" + "a" * 32 + "-1.jsonl")).write_text(json.dumps(
                    {"at": at.isoformat(), "kind": "provider_validated", "provider": "UPSTOX"}) + chr(10))
            self.assertTrue(read(path).files_omitted)
            result = provider_token_status(root, at, compose_dir=root / "missing")
            self.assertEqual(result["upstox"]["auth_status"], "NOT_CHECKED")
            self.assertTrue(result["upstox"]["audit_sources_omitted"])

    def test_uncontended_append_has_no_forced_quote_delay(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "events.jsonl"
            with patch("time.sleep") as pause:
                MarketDataManager(audit_path=path)._audit({"kind": "actual_new_event"})
            pause.assert_not_called()


    def test_interrupted_segment_preserves_the_fragment_and_next_complete_event(self):
        from datetime import datetime, timezone
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "events.jsonl"
            with patch("india_trader.provider_audit.datetime", wraps=datetime) as clock:
                clock.now.return_value = datetime(2026, 11, 19, 2, 0, tzinfo=timezone.utc)
                manager = MarketDataManager(path)
                manager._audit({"kind": "first"})
                segment = next(segments_path(path).glob("*/*.jsonl"))
                prefix = segment.read_bytes() + b'{"interrupted":'
                segment.write_bytes(prefix)
                manager._audit({"kind": "second"})
                self.assertTrue(segment.read_bytes().startswith(prefix + bytes([10])))
                result = read(path)
                self.assertEqual([x["kind"] for x in result.events], ["first", "second"])
                self.assertEqual(result.invalid_lines, 1)

    def test_hourly_roll_history_is_bounded_and_old_segments_are_preserved(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "events.jsonl"
            old = None
            for hour in range(3):
                bucket = segments_path(path) / f"20261119T{hour:02d}"
                bucket.mkdir(parents=True)
                file = bucket / ("0" * 20 + "-" + "a" * 32 + "-1.jsonl")
                file.write_text(json.dumps({"hour": hour}) + chr(10))
                if hour == 0:
                    old = file
            result = read(path)
            self.assertTrue(result.history_truncated)
            self.assertEqual([x["hour"] for x in result.events], [1, 2])
            self.assertTrue(old.is_file())
