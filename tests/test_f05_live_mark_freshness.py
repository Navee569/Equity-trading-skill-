"""F-05 deferred integration tests: stale prices never appear as live P&L.

These tests use the existing fully reconciled overnight-paper ledger fixtures,
not made-up pricing models. Authored for Codex; not executed in this handoff.
"""
from datetime import timedelta, datetime
from unittest import TestCase

from india_trader import overnight_paper as ov, swing_protection, positional_protection
from india_trader.core import IST
from india_trader.overnight_mark_freshness import display_mark
from india_trader.paper_accounting import reconcile
from tests.test_swing_market_hours import SwingProtectionTests, TapeFeed, NOW
from tests.test_positional_market_hours import PositionalProtectionTests
from tests.test_step8_overnight import NAME


class F05DisplayQuoteFreshness(TestCase):
    def swing(self):
        fixture = SwingProtectionTests("test_stop_breach_executes_without_ai_and_uses_bid_below_stop")
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        return fixture

    def positional(self):
        fixture = PositionalProtectionTests("test_stop_breach_midweek_ignores_ai_and_weekly_review")
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        return fixture

    def live_swing(self):
        fixture = self.swing()
        pos = fixture._state()["positions"][0]
        price = float(pos["average_cost_inr"])
        swing_protection.once(fixture.root, now=NOW, manager=TapeFeed(NOW, price))
        return fixture

    def test_fresh_swing_broker_mark_visible_with_explicit_provenance(self):
        fixture = self.live_swing()
        row = ov.overview(fixture.root, "swing", now=NOW)["swing_protected_positions"][0]
        self.assertEqual(row["market_mark_status"], "FRESH")
        self.assertEqual(row["market_price_provider"], "UPSTOX")
        self.assertIsNotNone(row["market_price_inr"])
        self.assertIsNotNone(row["unrealized_mark_pnl_inr"])
        self.assertGreaterEqual(row["market_mark_age_seconds"], 0)

    def test_live_quote_expires_without_another_monitor_snapshot(self):
        fixture = self.live_swing()
        state_before = fixture.path.read_bytes()
        initially = ov.overview(fixture.root, "swing", now=NOW)
        later = ov.overview(fixture.root, "swing", now=NOW + timedelta(seconds=31))
        fresh = initially["swing_protected_positions"][0]
        old = later["swing_protected_positions"][0]
        self.assertEqual(fresh["market_mark_status"], "FRESH")
        self.assertEqual(old["market_mark_status"], "STALE")
        self.assertIsNone(old["market_price_inr"])
        self.assertIsNone(old["unrealized_mark_pnl_inr"])
        self.assertIsNotNone(old["market_price_at"])
        self.assertEqual(later["live_mark_fresh_positions"], 0)
        self.assertEqual(later["live_mark_unavailable_positions"], 1)
        self.assertEqual(initially["eod_marked_equity_inr"], later["eod_marked_equity_inr"])
        self.assertEqual(fixture.path.read_bytes(), state_before)  # read-only
        self.assertEqual(reconcile(fixture._state())["status"], "BALANCED")

    def test_absent_quote_is_no_live_mark_not_malformed_provider_data(self):
        fixture = self.live_swing()
        state = fixture._state()
        state["last_marks"].pop(NAME, None)
        ov._save(fixture.path, state)
        observed = ov.overview(fixture.root, "swing", now=NOW)
        row = observed["swing_protected_positions"][0]
        self.assertEqual(row["market_mark_status"], "NO_LIVE_MARK")
        self.assertIsNone(row["market_price_inr"])
        self.assertIsNone(row["unrealized_mark_pnl_inr"])

    def test_future_dated_quote_unverified_and_unusable(self):
        fixture = self.live_swing()
        state = fixture._state()
        state["last_marks"][NAME]["at"] = (NOW + timedelta(seconds=10)).isoformat()
        ov._save(fixture.path, state)
        row = ov.overview(fixture.root, "swing", now=NOW)["swing_protected_positions"][0]
        self.assertEqual(row["market_mark_status"], "UNVERIFIED")
        self.assertIsNone(row["market_price_inr"])
        self.assertIsNone(row["unrealized_mark_pnl_inr"])

    def test_unapproved_provider_mark_unverified(self):
        fixture = self.live_swing()
        state = fixture._state()
        state["last_marks"][NAME]["provider"] = "YAHOO"
        ov._save(fixture.path, state)
        row = ov.overview(fixture.root, "swing", now=NOW)["swing_protected_positions"][0]
        self.assertEqual(row["market_mark_status"], "UNVERIFIED")
        self.assertIsNone(row["market_price_inr"])
        self.assertIsNone(row["market_price_provider"])

    def test_invalid_zero_price_unverified_without_a_live_pnl(self):
        fixture = self.live_swing()
        state = fixture._state()
        state["last_marks"][NAME]["price_inr"] = 0.0
        ov._save(fixture.path, state)
        row = ov.overview(fixture.root, "swing", now=NOW)["swing_protected_positions"][0]
        self.assertEqual(row["market_mark_status"], "UNVERIFIED")
        self.assertIsNone(row["market_price_inr"])
        self.assertIsNone(row["unrealized_mark_pnl_inr"])

    def test_legacy_eod_mark_remains_historical_not_live(self):
        fixture = self.swing()
        before = ov.overview(fixture.root, "swing", now=NOW)
        row = before["swing_protected_positions"][0]
        self.assertEqual(row["market_mark_status"], "EOD_ONLY")
        self.assertIsNone(row["market_price_inr"])
        self.assertIsNone(row["unrealized_mark_pnl_inr"])
        self.assertIsNotNone(before["eod_marked_equity_inr"])

    def test_market_closed_last_quote_just_seconds_old_is_not_live(self):
        at = datetime(2026, 11, 5, 15, 29, 59, tzinfo=IST)
        after = at + timedelta(seconds=3)
        fake_position = {"opened_at": (at - timedelta(days=1)).isoformat()}
        mark = {"mark_kind": "LIVE_INTRADAY_BROKER", "price_inr": 220.,
                "provider": "UPSTOX", "at": at.isoformat()}
        output = display_mark(mark, fake_position, after)
        self.assertEqual(output["status"], "OFF_SESSION")
        self.assertIsNone(output["price"])

    def test_positional_freshness_expires_independently_of_swing(self):
        fixture = self.positional()
        pos = fixture.state()["positions"][0]
        positional_protection.once(fixture.root, now=NOW,
                                   manager=TapeFeed(NOW, float(pos["average_cost_inr"])))
        now = ov.overview(fixture.root, "positional", now=NOW)
        later = ov.overview(fixture.root, "positional", now=NOW + timedelta(minutes=2))
        self.assertEqual(now["positional_protected_positions"][0]["market_mark_status"],
                         "FRESH")
        self.assertEqual(later["positional_protected_positions"][0]["market_mark_status"],
                         "STALE")
        self.assertIsNone(later["positional_protected_positions"][0]["market_price_inr"])
        self.assertIsNone(later["positional_protected_positions"][0]["unrealized_mark_pnl_inr"])
        self.assertEqual(reconcile(fixture.state())["status"], "BALANCED")

    def test_naive_invalid_malformed_quote_timestamp_fail_closed(self):
        pos = {"opened_at": "2026-11-04T10:00:00+05:30"}
        mark = {"mark_kind": "LIVE_INTRADAY_BROKER", "provider": "FYERS",
                "price_inr": 200., "at": "2026-11-05T11:00:00"}
        self.assertEqual(display_mark(mark, pos, NOW)["status"], "UNVERIFIED")
        mark["at"] = "invalid"
        self.assertEqual(display_mark(mark, pos, NOW)["status"], "UNVERIFIED")

    def test_opening_position_after_quote_invalidates_mark(self):
        pos = {"opened_at": (NOW + timedelta(seconds=1)).isoformat()}
        mark = {"mark_kind": "LIVE_INTRADAY_BROKER", "provider": "UPSTOX",
                "price_inr": 200., "at": NOW.isoformat()}
        self.assertEqual(display_mark(mark, pos, NOW)["status"], "UNVERIFIED")


if __name__ == "__main__":
    from unittest import main
    main()
