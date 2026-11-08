"""Verify exchange-master reuse and honest provider fallback (offline).

Data failures must be diagnosable, not silently converted into validated
trading prices. These tests intentionally make no network or broker orders.
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
import os
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from india_trader.core import DataError, IST
from india_trader import intraday_sources
from india_trader.market_data_manager import MarketDataManager


class LocalExchangeMasterTests(unittest.TestCase):
    def setUp(self):
        holder = TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.root = Path(holder.name)
        self.master = self.root / "trader/universe.txt"
        self.master.parent.mkdir(parents=True)
        self.master.write_text("RELIANCE.NS|Reliance Industries|INE002A01018\n",
                               encoding="utf-8")

    def test_verified_nse_master_skips_remote_reload_even_when_official_server_down(self):
        with patch("india_trader.intraday_sources.load_nse_equities",
                   side_effect=OSError("synthetic NSE outage")):
            self.assertEqual(intraday_sources.upstox_instrument(
                "RELIANCE.NS", root=self.root), "INE002A01018")
            self.assertRaises(DataError, intraday_sources.upstox_instrument,
                              "TCS.NS", root=self.root)

    def test_same_source_refresh_remaps_without_restarting_manager(self):
        first = intraday_sources.upstox_instrument("RELIANCE.NS", root=self.root)
        self.assertEqual(first, "INE002A01018")
        tmp = self.master.with_suffix(".updated")
        tmp.write_text("TCS.NS|Tata Consultancy Services|INE467B01029\n",
                       encoding="utf-8")
        os.replace(tmp, self.master)
        self.assertEqual(intraday_sources.upstox_instrument(
            "TCS.NS", root=self.root), "INE467B01029")
        with self.assertRaises(DataError):
            intraday_sources.upstox_instrument("RELIANCE.NS", root=self.root)

    def test_corrupt_verified_master_blocks_untrusted_fallback(self):
        self.master.write_text("RELIANCE.NS|R|INE002A01018\n"
                               "TCS.NS|T|INE002A01018\n", encoding="utf-8")
        with patch("india_trader.intraday_sources.load_nse_equities") as remote:
            with self.assertRaises(DataError):
                intraday_sources.upstox_instrument("RELIANCE.NS", root=self.root)
            remote.assert_not_called()

    def test_no_local_master_can_bootstrap_from_existing_official_adapter(self):
        self.master.unlink()
        with patch("india_trader.intraday_sources._instruments",
                   return_value={"RELIANCE.NS": "INE002A01018"}):
            self.assertEqual(intraday_sources.upstox_instrument(
                "RELIANCE.NS", root=self.root), "INE002A01018")


class ManagerSourcePathTests(unittest.TestCase):
    def test_daily_instrument_lookup_respects_configured_shared_volume(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            master = root / "trader/universe.txt"
            master.parent.mkdir(parents=True)
            master.write_text("RELIANCE.NS|Reliance Industries|INE002A01018\n")
            now = datetime(2026, 11, 6, 19, tzinfo=IST)
            manager = MarketDataManager(audit_path=None, now=now, root=root)
            with (patch("india_trader.market_data_manager.get_credential",
                        side_effect=lambda name, **_: (
                            "offline-credential" if name == "UPSTOX_ANALYTICS_TOKEN"
                            else None)),
                  patch("india_trader.intraday_sources.upstox_daily_bars",
                        side_effect=OSError("synthetic upstream outage")) as upstox,
                  patch.object(manager, "_nse_daily", return_value=[]),
                  patch("india_trader.intraday_sources.load_nse_equities",
                        side_effect=AssertionError("must not fetch duplicate NSE master"))):
                # The manager still fails closed when there are no validated
                # candles; it must not create a paper BUY using guessed data.
                try:
                    manager.fetch_daily("RELIANCE.NS", end_day=now.date())
                except (DataError, ValueError, OSError):
                    pass
                self.assertTrue(upstox.called)
                self.assertEqual(upstox.call_args.args[1], "INE002A01018")


if __name__ == "__main__":
    unittest.main()
