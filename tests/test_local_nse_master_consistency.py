"""Verified NIFTY 500 REST instrument identity and fail-closed source tests."""
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from india_trader.core import DataError, IST
from india_trader import intraday_sources
from india_trader.market_data_manager import MarketDataManager
from india_trader.nifty500_universe import (
    STATE_PATH, load_nifty500_master, nifty500_status)


def csv_members(first="RELIANCE.NS"):
    # Valid official fixture with exactly 500 distinct ISIN mappings.
    ticker = first.removesuffix(".NS")
    lines = ["Company Name,Industry,Symbol,Series,ISIN Code"]
    lines.append(f"Example {ticker},Services,{ticker},EQ,INE002A01018")
    for index in range(499):
        lines.append(
            f"Example Stock {index},Services,STK{index:04d},EQ,IN{index:010d}")
    return ("\n".join(lines) + "\n").encode("utf-8")


class CurrentNifty500InstrumentTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.now = datetime.now(IST)
        load_nifty500_master(
            self.root, now=self.now, fetcher=lambda _: csv_members())

    def test_verified_index_reuses_cache_without_fetching_broad_nse(self):
        self.assertEqual(
            intraday_sources.upstox_instrument("RELIANCE.NS", root=self.root),
            "INE002A01018")
        with self.assertRaisesRegex(DataError, "NIFTY500_MEMBERSHIP_REQUIRED"):
            intraday_sources.upstox_instrument("TCS.NS", root=self.root)

    def test_new_index_date_changes_validated_instrument_identity(self):
        # A downloaded official index may remove a member. No old mapping
        # survives into the next day.
        tomorrow = self.now.replace(hour=12, minute=0, second=0, microsecond=0)
        from datetime import timedelta
        tomorrow += timedelta(days=1)
        load_nifty500_master(
            self.root, now=tomorrow, fetcher=lambda _: csv_members("TCS.NS"))
        from india_trader.nifty500_universe import current_nifty500_master
        updated = current_nifty500_master(self.root, now=tomorrow)
        self.assertIn("TCS.NS", updated)
        self.assertNotIn("RELIANCE.NS", updated)

    def test_corrupt_current_index_does_not_widen_to_retired_master(self):
        cache = self.root / STATE_PATH
        cache.write_text('{"version":1,"constituents":{"RELIANCE.NS":"bad"}}')
        broad = self.root / "trader/universe.txt"
        broad.write_text("RELIANCE.NS|Legacy|INE002A01018\n")
        with patch("india_trader.nifty500_universe._download",
                   side_effect=OSError("offline")):
            with self.assertRaises(DataError):
                intraday_sources.upstox_instrument("RELIANCE.NS", root=self.root)

    def test_deleted_index_cannot_use_old_master_or_direct_broker_fallback(self):
        (self.root / STATE_PATH).unlink()
        with patch("india_trader.nifty500_universe._download",
                   side_effect=OSError("offline")):
            with self.assertRaises(DataError):
                intraday_sources.upstox_instrument("RELIANCE.NS", root=self.root)
        self.assertEqual(nifty500_status(self.root, now=self.now)["count"], 0)


class ManagerSourcePathTests(unittest.TestCase):
    def test_daily_instrument_lookup_uses_shared_verified_index(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            load_nifty500_master(root, fetcher=lambda _: csv_members())
            now = datetime.now(IST)
            manager = MarketDataManager(audit_path=None, now=now, root=root)
            with (patch("india_trader.market_data_manager.get_credential",
                        side_effect=lambda name, **_: (
                            "offline-credential" if name == "UPSTOX_ANALYTICS_TOKEN"
                            else None)),
                  patch("india_trader.intraday_sources.upstox_daily_bars",
                        side_effect=OSError("synthetic upstream outage")) as upstox,
                  patch.object(manager, "_nse_daily", return_value=[])):
                try:
                    manager.fetch_daily("RELIANCE.NS", end_day=now.date())
                except (DataError, ValueError, OSError):
                    pass
                self.assertTrue(upstox.called)
                self.assertEqual(upstox.call_args.args[1], "INE002A01018")


if __name__ == "__main__":
    unittest.main()
