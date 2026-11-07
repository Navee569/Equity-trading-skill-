"""F-07: an announced NSE cash session is not an order authorization.

Exchange/date-specific timing and security-specific permissions are distinct.
All provider fixtures are synthetic. No credential, network, real order, or
special-session paper execution path is enabled by these tests.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from india_trader import (
    market_scanner, next_market_session as schedule,
    swing_protection, positional_protection,
)
from india_trader.core import IST
from tests.test_calendar_source import event
from tests.test_next_market_session import raw_events
from tests.test_swing_market_hours import SwingProtectionTests, TapeFeed
from tests.test_positional_market_hours import PositionalProtectionTests

MUHURAT_DAY = date(2026, 11, 8)
MUHURAT_CLOCK = datetime(2026, 11, 8, 14, 21, tzinfo=IST)


class F07SessionAuthorizationTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.muhurat = raw_events(event(
            "2026-11-08", "SPECIAL_TIMING",
            opened=(("NSE", "14:20", "15:30"), ("BSE", "14:20", "15:30")),
            description="Diwali Muhurat cash session"))

    def show(self, now, payload=None):
        return schedule.next_session(
            self.root, now=now,
            fetcher=lambda _: self.muhurat if payload is None else payload)

    def assert_no_permission(self, result, reason):
        authorization = result["execution_authorization"]
        self.assertEqual(authorization["state"], "NOT_AUTHORIZED_BY_CALENDAR")
        self.assertEqual(authorization["scope"], "DISPLAY_ONLY")
        self.assertEqual(authorization["reason_code"], reason)
        self.assertFalse(authorization["paper_execution_granted_by_calendar"])
        self.assertFalse(authorization["live_execution_granted_by_calendar"])
        self.assertFalse(authorization["security_specific_eligibility_verified"])
        self.assertTrue(authorization["strategy_execution_gates_unchanged"])
        self.assertTrue(result["display_only"])
        self.assertTrue(result["execution_calendar_unchanged"])
        self.assertNotIn("orders", result)
        self.assertNotIn("broker", result)

    def test_verified_muhurat_still_does_not_authorize_any_strategy(self):
        result = self.show(datetime(2026, 11, 7, 12, 0, tzinfo=IST))
        self.assertEqual(result["status"], "VERIFIED")
        self.assertEqual(result["session"]["kind"], "SPECIAL")
        self.assertEqual(result["session"]["date"], MUHURAT_DAY.isoformat())
        self.assert_no_permission(result,
            "SPECIAL_SESSION_REQUIRES_SEPARATE_VALIDATION")
        self.assertEqual(result["session"]["security_timing_scope"],
                         "NON_CAS_REFERENCE")

    def test_preopen_and_intraday_special_session_are_display_only(self):
        for clock, active in (
            (datetime(2026, 11, 8, 14, 10, tzinfo=IST), False),
            (MUHURAT_CLOCK, True),
            (datetime(2026, 11, 8, 15, 20, tzinfo=IST), True),
        ):
            with self.subTest(clock=clock):
                result = self.show(clock)
                self.assertEqual(result["session"]["active"], active)
                self.assertIn("CAS", result["session"]["notice"])
                self.assertIn("15:15", result["session"]["notice"])
                self.assertEqual(result["session"]["security_timing_scope"],
                                 "NON_CAS_REFERENCE")
                self.assert_no_permission(result,
                    "SPECIAL_SESSION_REQUIRES_SEPARATE_VALIDATION")

    def test_regular_verified_session_still_not_authorized_by_calendar(self):
        result = self.show(datetime(2026, 11, 9, 10, 0, tzinfo=IST))
        self.assertEqual(result["session"]["kind"], "NORMAL")
        self.assert_no_permission(result, "CALENDAR_NOT_AN_EXECUTION_GATE")
        self.assertEqual(result["session"]["security_timing_scope"],
                         "GENERIC_NSE_CASH_REFERENCE")

    def test_nse_authorization_not_inferred_from_bse_only_open(self):
        fixture = raw_events(event(
            "2026-11-15", "SPECIAL_TIMING",
            opened=(("BSE", "12:20", "13:20"),),
            description="BSE-only special cash session"))
        result = self.show(datetime(2026, 11, 14, 9, 0, tzinfo=IST), fixture)
        self.assertNotEqual(result["session"]["date"], "2026-11-15")
        self.assertEqual(result["exchange"], "NSE")
        self.assert_no_permission(result, "CALENDAR_NOT_AN_EXECUTION_GATE")

    def test_far_future_weekend_special_is_discovered_but_not_authorized(self):
        # Avoid hardcoding any later-year weekend or holiday assumptions.
        first = date(2028, 11, 1)
        sunday = next(first + timedelta(days=i) for i in range(30)
                      if (first + timedelta(days=i)).weekday() == 6)
        notice = raw_events(event(
            sunday.isoformat(), "SPECIAL_TIMING",
            opened=(("NSE", "12:00", "13:00"),),
            description="Synthetic 2028 NSE special session"))
        before = datetime.combine(sunday - timedelta(days=1), time(10, 0), IST)
        result = self.show(before, notice)
        self.assertEqual(result["session"]["date"], sunday.isoformat())
        self.assertEqual(result["session"]["kind"], "SPECIAL")
        self.assertEqual(result["session"]["security_timing_scope"],
                         "GENERIC_NSE_CASH_REFERENCE")
        self.assert_no_permission(result,
            "SPECIAL_SESSION_REQUIRES_SEPARATE_VALIDATION")

    def test_outage_without_schedule_never_implies_authorization(self):
        def offline(_):
            raise OSError("provider offline")
        result = schedule.next_session(
            self.root, now=datetime(2028, 1, 2, 10, 0, tzinfo=IST),
            fetcher=offline)
        self.assertEqual(result["status"], "UNAVAILABLE")
        self.assertIsNone(result["session"])
        self.assert_no_permission(result, "NO_TRUSTWORTHY_UPCOMING_SESSION")

    def test_scanner_conservative_weekend_gate_unchanged(self):
        eligible, reason = market_scanner.trading_day(MUHURAT_DAY)
        self.assertFalse(eligible, reason)
        self.assertIsNone(market_scanner.session(MUHURAT_DAY))

    def test_scanner_rejects_weekday_special_provider_calendar(self):
        hypothetical_weekday = date(2026, 11, 12)
        with patch("india_trader.market_scanner.calendar_source.status",
                   return_value={
                       "state": "SPECIAL", "reason": "session timing amended",
                       "verified": True, "hours": {
                           "start": "12:00", "end": "13:00"}}):
            eligible, reason = market_scanner.trading_day(hypothetical_weekday)
            self.assertFalse(eligible)
            self.assertIn("special", reason)
            self.assertIsNone(market_scanner.session(hypothetical_weekday))

    def test_swing_monitor_muhurat_does_not_fetch_or_change_paper_ledger(self):
        fixture = SwingProtectionTests(
            "test_stop_breach_executes_without_ai_and_uses_bid_below_stop")
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        before = fixture.path.read_bytes()
        feed = TapeFeed(MUHURAT_CLOCK, 1.0)
        result = swing_protection.once(
            fixture.root, now=MUHURAT_CLOCK, manager=feed)
        self.assertEqual(result["status"], "MARKET_CLOSED")
        self.assertEqual(result["fills"], [])
        self.assertEqual(feed.calls, [])
        self.assertEqual(fixture.path.read_bytes(), before)

    def test_positional_monitor_muhurat_does_not_fetch_or_change_paper_ledger(self):
        fixture = PositionalProtectionTests(
            "test_stop_breach_midweek_ignores_ai_and_weekly_review")
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        before = fixture.path.read_bytes()
        feed = TapeFeed(MUHURAT_CLOCK, 1.0)
        result = positional_protection.once(
            fixture.root, now=MUHURAT_CLOCK, manager=feed)
        self.assertEqual(result["status"], "MARKET_CLOSED")
        self.assertEqual(result["fills"], [])
        self.assertEqual(feed.calls, [])
        self.assertEqual(fixture.path.read_bytes(), before)

    def test_frontend_prominently_displays_non_authorization(self):
        source = Path("frontend/src/NextNseSession.tsx").read_text(encoding="utf-8")
        self.assertIn("SPECIAL SESSION — EXECUTION NOT AUTHORIZED BY CALENDAR", source)
        self.assertIn("CALENDAR DISPLAY ONLY — EXECUTION NOT AUTHORIZED", source)
        self.assertIn("next-session-execution", source)
        self.assertIn("role={special ? 'alert' : 'status'}", source)
        self.assertIn("Schedule cross-checked (display only)", source)
        self.assertIn("security_timing_scope === 'NON_CAS_REFERENCE'", source)


if __name__ == "__main__":
    from unittest import main
    main()
