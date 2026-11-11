"""Public market calendar corruption and write-collision safety regressions."""
from datetime import date, datetime
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from india_trader import calendar_source as calendar
from india_trader.core import IST
from tests.test_calendar_source import event

NOW = datetime(2026, 11, 10, 12, tzinfo=IST)


def payload():
    return {"status": "success", "data": [
        event("2026-11-10", "TRADING_HOLIDAY", ("NSE", "BSE")),
        event("2026-11-08", "SPECIAL_TIMING", (),
              (("NSE", "14:20", "15:30"),), "Muhurat") ]}


class CalendarCacheSafetyAudit(TestCase):
    def test_malformed_current_cache_is_unknown_not_open_or_exception(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "market-calendar.json"
            src = Path(tmp) / "official.json"
            src.write_text(json.dumps(payload()))
            calendar.refresh(path, src, NOW)
            original = json.loads(path.read_text())
            invalid = [
                {"closed": "NSE"},
                {**original["events"]["2026-11-10"], "open": []},
                {**original["events"]["2026-11-10"],
                 "open": {"NSE": {"start": "99:99", "end": "15:30"}}},
                {**original["events"]["2026-11-10"],
                 "open": {"NSE": {"start": "15:30", "end": "09:15"}}},
            ]
            for bad in invalid:
                with self.subTest(bad=bad):
                    doc = json.loads(json.dumps(original))
                    doc["events"]["2026-11-10"] = bad
                    path.write_text(json.dumps(doc))
                    self.assertIsNone(calendar.load(path, NOW))
                    result = calendar.status(
                        date(2026, 11, 10), cache=path, now=NOW)
                    self.assertEqual(result["state"], "UNKNOWN")
                    self.assertFalse(result["verified"])

    def test_legacy_shared_temp_symlink_is_ignored(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "market-calendar.json"
            src = root / "official.json"
            src.write_text(json.dumps(payload()))
            external = root / "outside.txt"
            external.write_text("UNCHANGED")
            old_tmp = path.with_suffix(path.suffix + ".tmp")
            try:
                old_tmp.symlink_to(external)
            except (OSError, NotImplementedError):
                self.skipTest("symlinks are not supported")
            calendar.refresh(path, src, NOW)
            self.assertEqual(external.read_text(), "UNCHANGED")
            self.assertTrue(old_tmp.is_symlink())
            self.assertEqual(calendar.status(
                date(2026, 11, 10), cache=path, now=NOW)["state"], "CLOSED")

    def test_redirected_cache_never_trusted_or_overwritten(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "market-calendar.json"
            src = root / "official.json"
            src.write_text(json.dumps(payload()))
            outside = root / "outside.txt"
            outside.write_text("{}")
            try:
                path.symlink_to(outside)
            except (OSError, NotImplementedError):
                self.skipTest("symlinks are not supported")
            self.assertIsNone(calendar.load(path, NOW))
            with self.assertRaisesRegex(calendar.CalendarError, "symlink"):
                calendar.refresh(path, src, NOW)
            self.assertEqual(outside.read_text(), "{}")
