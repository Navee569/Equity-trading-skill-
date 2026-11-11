"""Independent resilience checks for the unattended NIFTY 500 history worker.

All clocks, memberships and failures here are synthetic. No broker or HTTP
requests, paper BUYs, SELLs, or live credential material are used.
"""
from contextlib import redirect_stdout
from datetime import date, datetime, timedelta
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from india_trader import overnight_universe as worker
from india_trader.core import IST


START = datetime(2026, 11, 11, 1, 0, tzinfo=IST)


class OvernightWorkerResilienceTests(TestCase):
    def test_no_verified_recent_trading_day_fails_closed_not_years_back(self):
        with (patch.object(worker, "trading_day", return_value=(
                False, "calendar not verified")) as proof,
              self.assertRaisesRegex(ValueError, "NO_RECENT_VERIFIED_NSE_SESSION")):
            worker._source_day(START)
        self.assertEqual(proof.call_count, 15)

    def test_unavailable_index_retries_after_backoff_without_exit(self):
        class Clock:
            calls = 0

            @classmethod
            def now(cls, tz):
                now = START + timedelta(minutes=16 * cls.calls)
                cls.calls += 1
                return now

        completed = {"status": "COMPLETE", "paper_only": True,
                     "orders_possible": False}
        output = StringIO()
        with (patch.object(worker, "datetime", Clock),
              patch.object(worker, "_source_day", return_value=date(2026, 11, 10)),
              patch.object(worker, "once", side_effect=[
                  OSError("private credential must never be logged"), completed
              ]) as run,
              patch.object(worker.clock_time, "sleep", side_effect=[
                  None, KeyboardInterrupt()
              ]),
              redirect_stdout(output),
              self.assertRaises(KeyboardInterrupt)):
            worker.main(["run"])
        events = [json.loads(line) for line in output.getvalue().splitlines()]
        self.assertEqual([x["status"] for x in events],
                         ["SOURCE_UNAVAILABLE", "COMPLETE"])
        self.assertEqual(run.call_count, 2)
        self.assertEqual(events[0]["error_category"], "OSError")
        self.assertFalse(events[0]["orders_possible"])
        self.assertNotIn("private credential", output.getvalue())
        self.assertTrue(all(call.kwargs["max_symbols"] is None
                            for call in run.call_args_list))

    def test_missing_recent_calendar_reports_blocked_without_scanning(self):
        class Clock:
            @staticmethod
            def now(tz):
                return START
        output = StringIO()
        with (patch.object(worker, "datetime", Clock),
              patch.object(worker, "_source_day",
                           side_effect=ValueError("NO_RECENT_VERIFIED_NSE_SESSION")),
              patch.object(worker, "once") as run,
              patch.object(worker.clock_time, "sleep",
                           side_effect=KeyboardInterrupt()),
              redirect_stdout(output),
              self.assertRaises(KeyboardInterrupt)):
            worker.main(["run"])
        self.assertEqual(json.loads(output.getvalue())["status"],
                         "SOURCE_UNAVAILABLE")
        run.assert_not_called()

    def test_symlink_checkpoint_cannot_be_consumed_as_authoritative(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source_day = date(2026, 11, 10)
            folder = root / worker.STATE / source_day.isoformat()
            folder.mkdir(parents=True)
            external = root / "outside-manifest.json"
            external.write_text("{}")
            path = folder / "manifest.json"
            try:
                path.symlink_to(external)
            except (OSError, NotImplementedError):
                self.skipTest("symlinks unavailable on this filesystem")
            with (patch.object(worker, "_source_day", return_value=source_day),
                  patch.object(worker, "trading_day", return_value=(True, "")),
                  patch.object(worker, "_members", return_value=["STK0001.NS"]),
                  self.assertRaisesRegex(ValueError, "UNIVERSE_CHECKPOINT_SYMLINK")):
                worker.once(root, now=START, manager=object())
            self.assertEqual(external.read_text(), "{}")
