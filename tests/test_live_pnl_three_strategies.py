"""Live paper marked P&L: one shared Full-only quote cache, three portfolios.

Synthetic snapshots only. No executable orders, broker prices or profit claims.
"""
from datetime import datetime, timedelta
from pathlib import Path
import tempfile
import unittest

from india_trader.core import IST
from india_trader.live_pnl import project
from india_trader.stream_cache import StreamQuoteCache, read_snapshot
from india_trader.web_dashboard import snapshot

NOW = datetime(2026, 11, 6, 10, 21, tzinfo=IST)
TICKER = "RELIANCE.NS"


class AllStrategyLivePnLTests(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.root = Path(holder.name)
        self.path = self.root / "trader/state/market-stream-quotes.json"
        cache = StreamQuoteCache(self.path, now=lambda: NOW)
        cache.reset([TICKER], status="CONNECTING")
        cache.on_status({"provider": "UPSTOX", "status": "CONNECTED"})
        cache.on_quote({"ticker": TICKER, "provider": "UPSTOX",
                        "price": 110, "bid": 109.9, "ask": 110.1,
                        "time": (NOW - timedelta(seconds=2)).isoformat()})
        self.stream = read_snapshot(self.path)
        self.assertIsNotNone(self.stream)

    def mark(self, strategy="intraday", **kwargs):
        return project(strategy,
            [{"ticker": TICKER, "quantity": 5, "cost_basis_inr": 500}],
            cash=1000, realized=18, cache_path=self.path,
            cache=self.stream, now=NOW, market_open=True, **kwargs)

    def test_all_three_mark_same_real_feed_but_independent_paper_ledgers(self):
        for strategy in ("intraday", "swing", "positional"):
            mark = self.mark(strategy)
            self.assertEqual(mark["status"], "FRESH_INDICATIVE_MARK")
            self.assertEqual(mark["unrealized_inr"], 50.0)
            self.assertEqual(mark["marked_equity_inr"], 1550.0)
            self.assertEqual(mark["realized_inr"], 18.0)
            self.assertEqual(mark["positions_with_fresh_quotes"], 1)
            self.assertFalse(mark["orders_possible"])
            self.assertFalse(mark["mark_is_executable"])

    def test_unrealized_deducts_booked_entry_fees_not_unknown_exit_fees(self):
        mark = project("intraday", [
            {"ticker": TICKER, "quantity": 5,
             "cost_basis_inr": 500, "entry_fees_inr": 3.50}],
            cash=1000, realized=18, cache_path=self.path,
            cache=self.stream, now=NOW, market_open=True)
        self.assertEqual(mark["status"], "FRESH_INDICATIVE_MARK")
        self.assertEqual(mark["unrealized_inr"], 46.50)
        self.assertEqual(mark["marked_equity_inr"], 1550.0)

    def test_stale_stream_or_closed_session_does_not_invent_valuation(self):
        for now, open_now in ((NOW + timedelta(seconds=32), True),
                              (NOW, False)):
            result = project("swing",
                [{"ticker": TICKER, "quantity": 5, "cost_basis_inr": 500}],
                cash=1000, realized=18, cache_path=self.path,
                cache=self.stream, now=now, market_open=open_now)
            self.assertIsNone(result["unrealized_inr"])
            self.assertIsNone(result["marked_equity_inr"])
            self.assertEqual(result["realized_inr"], 18)

    def test_partial_portfolio_coverage_is_unavailable_not_understated(self):
        row = project("positional", [
            {"ticker": TICKER, "quantity": 5, "cost_basis_inr": 500},
            {"ticker": "TCS.NS", "quantity": 2, "cost_basis_inr": 400}],
            cash=1000, realized=0, cache_path=self.path, cache=self.stream,
            now=NOW, market_open=True)
        self.assertEqual(row["status"], "PARTIAL_LIVE_COVERAGE")
        self.assertEqual(row["positions_total"], 2)
        self.assertEqual(row["positions_with_fresh_quotes"], 1)
        self.assertIsNone(row["unrealized_inr"])

    def test_missing_account_cash_or_bad_basis_is_not_zero(self):
        missing = self.mark("swing", initialized=False)
        self.assertEqual(missing["status"], "NOT_INITIALIZED")
        self.assertIsNone(missing["marked_equity_inr"])
        invalid = project("intraday", [
            {"ticker": TICKER, "quantity": 5, "cost_basis_inr": float("nan")}],
            cash=1000, realized=5, cache_path=self.path, cache=self.stream,
            now=NOW, market_open=True)
        self.assertEqual(invalid["status"], "LEDGER_UNAVAILABLE")
        self.assertIsNone(invalid["unrealized_inr"])

    def test_flat_account_is_valued_at_cash_without_quote(self):
        result = project("swing", [], cash=1092.45, realized=92.45,
                         cache_path=self.path, cache=None, now=NOW,
                         market_open=False)
        self.assertEqual(result["status"], "NO_OPEN_POSITIONS")
        self.assertEqual(result["marked_equity_inr"], 1092.45)
        self.assertEqual(result["unrealized_inr"], 0.0)
        self.assertEqual(result["realized_inr"], 92.45)

    def test_dashboard_exposes_three_paper_only_live_mark_states(self):
        # Empty root has no fabricated positions or capital.
        snap = snapshot(self.root, NOW)
        self.assertEqual(set(snap["live_pnl"]), {"intraday", "swing", "positional"})
        for item in snap["live_pnl"].values():
            self.assertEqual(item["status"], "NOT_INITIALIZED")
            self.assertIsNone(item["marked_equity_inr"])
            self.assertFalse(item["orders_possible"])


if __name__ == "__main__":
    unittest.main()
