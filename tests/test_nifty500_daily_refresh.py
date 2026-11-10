"""Official daily NIFTY 500 refresh tests, replacing retired broad NSE master tests."""
from contextlib import redirect_stdout
from datetime import datetime, timedelta
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from india_trader.core import IST, DataError
from india_trader.nifty500_universe import (
    STATE_PATH, current_nifty500_master, load_nifty500_master,
    nifty500_company_names, nifty500_status, main)
from tests.test_nifty500_upstox_only import csv_rows

DAY = datetime(2026, 11, 10, 17, 30, tzinfo=IST)


class OfficialIndexRefreshTests(unittest.TestCase):
    def test_offsession_current_csv_does_not_require_open_market(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            loaded = load_nifty500_master(root, now=DAY, fetcher=lambda _: csv_rows())
            self.assertEqual(len(loaded), 500)
            self.assertEqual(len(current_nifty500_master(root, now=DAY)), 500)
            state = nifty500_status(root, now=DAY)
            self.assertEqual(state["status"], "CURRENT")
            self.assertEqual(state["count"], 500)
            self.assertFalse(state["orders_possible"])

    def test_company_labels_preserved_from_same_official_index_csv(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            load_nifty500_master(root, now=DAY, fetcher=lambda _: csv_rows())
            names = nifty500_company_names(root, now=DAY)
            self.assertEqual(len(names), 500)
            self.assertEqual(names["STK0000.NS"], "Example Company 0")
            self.assertEqual(nifty500_company_names(
                root, now=DAY + timedelta(days=1)), {})
            file = root / STATE_PATH
            document = json.loads(file.read_text())
            document["company_names"]["STK0000.NS"] = "Injected\\nInvalid"
            file.write_text(json.dumps(document))
            self.assertEqual(nifty500_company_names(root, now=DAY), {})
            # Labels are advisory; the ISIN membership still validates.
            self.assertEqual(len(current_nifty500_master(root, now=DAY)), 500)

    def test_next_day_membership_is_not_silently_reused(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            load_nifty500_master(root, now=DAY, fetcher=lambda _: csv_rows())
            with self.assertRaisesRegex(DataError, "NIFTY500_CURRENT_MEMBERSHIP_UNAVAILABLE"):
                current_nifty500_master(root, now=DAY + timedelta(days=1))
            self.assertEqual(
                nifty500_status(root, now=DAY + timedelta(days=1))["count"], 0)
            self.assertTrue((root / STATE_PATH).exists())

    def test_nifty500_cli_refreshes_only_official_index(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch("india_trader.nifty500_universe._download",
                       return_value=csv_rows()), redirect_stdout(StringIO()) as out:
                rc = main(["once", "--root", str(root)])
            self.assertEqual(rc, 0)
            result = json.loads(out.getvalue())
            self.assertEqual(result["count"], 500)
            self.assertEqual(result["status"], "CURRENT")
            self.assertFalse((root / "trader/universe.txt").exists())

    def test_nifty500_cli_cannot_fabricate_cache_when_official_offline(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch("india_trader.nifty500_universe._download",
                       side_effect=OSError("offline")), redirect_stdout(StringIO()) as out:
                rc = main(["once", "--root", str(root)])
            self.assertEqual(rc, 2)
            result = json.loads(out.getvalue())
            self.assertEqual(result["status"], "NO_CURRENT_INDEX")
            self.assertEqual(result["count"], 0)
            self.assertFalse(result["orders_possible"])


if __name__ == "__main__":
    unittest.main()
