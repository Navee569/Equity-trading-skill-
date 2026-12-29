"""Verified NSE next-session banner: official Muhurat, provider updates, outages.

All source fixtures are synthetic and read-only. No trading engine or broker
order method is called and no live credentials or network are required.
"""
from __future__ import annotations

from datetime import datetime, timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from india_trader.core import IST
from india_trader import next_market_session as cal
from tests.test_calendar_source import event


def raw_events(*items):
    return json.dumps({"status": "success", "data": list(items)}).encode()


class NextNseSessionTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.normal = raw_events(
            event("2026-11-10", "TRADING_HOLIDAY", closed=("NSE", "BSE")),
            event("2026-11-08", "SPECIAL_TIMING", opened=(
                ("NSE", "14:20", "15:30"), ("BSE", "14:20", "15:30")),
                description="Muhurat trading"))

    def test_2026_muhurat_next_session_on_sunday_from_official_nse_circular(self):
        before = datetime(2026, 11, 7, 11, 30, tzinfo=IST)
        result = cal.next_session(self.root, now=before,
                                  fetcher=lambda _: self.normal)
        row = result["session"]
        self.assertEqual(result["status"], "VERIFIED")
        self.assertEqual(row["date"], "2026-11-08")
        self.assertEqual(row["kind"], "SPECIAL")
        self.assertEqual((row["start"], row["end"]), ("14:20", "15:30"))
        self.assertEqual(row["start_at"], "2026-11-08T14:20:00+05:30")
        self.assertIn("nsearchives.nseindia.com", row["source_url"])
        self.assertIn("CAS", row["notice"])
        self.assertFalse(row["active"])
        self.assertTrue(result["display_only"])
        self.assertTrue(result["execution_calendar_unchanged"])
        self.assertEqual(result["execution_authorization"]["state"],
                         "NOT_AUTHORIZED_BY_CALENDAR")
        self.assertEqual(result["execution_authorization"]["reason_code"],
                         "SPECIAL_SESSION_REQUIRES_SEPARATE_VALIDATION")
        self.assertFalse(result["execution_authorization"]
                         ["paper_execution_granted_by_calendar"])
        self.assertFalse(result["execution_authorization"]
                         ["live_execution_granted_by_calendar"])
        self.assertFalse(result["execution_authorization"]
                         ["security_specific_eligibility_verified"])
        self.assertEqual(row["security_timing_scope"], "NON_CAS_REFERENCE")
        self.assertFalse(row["security_specific_eligibility_verified"])

    def test_preopen_not_marked_continuous_trading(self):
        before = datetime(2026, 11, 8, 14, 10, tzinfo=IST)
        result = cal.next_session(self.root, now=before,
                                  fetcher=lambda _: self.normal)
        self.assertFalse(result["session"]["active"])
        active = cal.next_session(self.root, now=before.replace(hour=14, minute=21))
        self.assertTrue(active["session"]["active"])
        self.assertEqual(active["session"]["kind"], "SPECIAL")
        self.assertEqual(active["execution_authorization"]["state"],
                         "NOT_AUTHORIZED_BY_CALENDAR")
        self.assertFalse(active["execution_authorization"]
                         ["paper_execution_granted_by_calendar"])

    def test_next_regular_after_special_and_tuesday_closure(self):
        first = datetime(2026, 11, 8, 15, 31, tzinfo=IST)
        result = cal.next_session(self.root, now=first,
                                  fetcher=lambda _: self.normal)
        self.assertEqual(result["session"]["date"], "2026-11-09")
        self.assertEqual(result["session"]["start"], "09:15")
        after_monday = cal.next_session(self.root, now=first.replace(
            day=9, hour=16, minute=0))
        self.assertEqual(after_monday["session"]["date"], "2026-11-11")

    def test_unannounced_sunday_special_from_provider_overrides_weekend(self):
        before = datetime(2026, 11, 14, 18, tzinfo=IST)
        payload = raw_events(event(
            "2026-11-15", "SPECIAL_TIMING",
            opened=(("NSE", "12:20", "13:20"),), description="Special live session"))
        result = cal.next_session(self.root, now=before,
                                  fetcher=lambda _: payload)
        self.assertEqual(result["session"]["date"], "2026-11-15")
        self.assertEqual(result["session"]["kind"], "SPECIAL")
        self.assertEqual(result["session"]["start"], "12:20")
        self.assertEqual(result["status"], "VERIFIED")
        self.assertEqual(result["execution_authorization"]["reason_code"],
                         "SPECIAL_SESSION_REQUIRES_SEPARATE_VALIDATION")

    def test_public_holiday_source_override_blocks_another_weekday(self):
        before = datetime(2026, 11, 11, 17, tzinfo=IST)
        payload = raw_events(event(
            "2026-11-12", "TRADING_HOLIDAY", closed=("NSE",),
            description="Unexpected exchange closure"))
        result = cal.next_session(self.root, now=before,
                                  fetcher=lambda _: payload)
        self.assertEqual(result["session"]["date"], "2026-11-13")

    def test_official_circular_remains_available_when_provider_offline(self):
        before = datetime(2026, 11, 7, 11, 30, tzinfo=IST)
        def failed(_):
            raise OSError("API outage")
        result = cal.next_session(self.root, now=before, fetcher=failed)
        self.assertEqual(result["calendar_health"], "OFFLINE")
        self.assertEqual(result["session"]["date"], "2026-11-08")
        self.assertEqual(result["status"], "VERIFIED")
        self.assertIsNone(result["calendar_retrieved_at"])

    def test_broker_conflict_downgrades_confidence_without_inventing_time(self):
        before = datetime(2026, 11, 7, 11, 30, tzinfo=IST)
        holiday = raw_events(event(
            "2026-11-08", "TRADING_HOLIDAY", closed=("NSE",)))
        result = cal.next_session(self.root, now=before,
                                  fetcher=lambda _: holiday)
        self.assertEqual(result["status"], "PROVISIONAL")
        self.assertTrue(result["session"]["source_conflict"])
        self.assertIn("Conflicting", result["warning"])

    def test_cache_reuses_fetch_beyond_presentation_polling(self):
        before = datetime(2026, 11, 7, 11, 30, tzinfo=IST)
        called = []
        def fetch(_):
            called.append(True)
            return self.normal
        first = cal.next_session(self.root, now=before, fetcher=fetch)
        second = cal.next_session(self.root, now=before + timedelta(minutes=10),
                                  fetcher=fetch)
        self.assertEqual(len(called), 1)
        self.assertEqual(first["session"]["date"], second["session"]["date"])
        self.assertEqual(second["calendar_health"], "FRESH")

    def test_unverified_2027_holiday_list_does_not_invent_a_session(self):
        before = datetime(2027, 1, 2, 10, 30, tzinfo=IST)
        def failed(_):
            raise OSError("public endpoint unavailable")
        result = cal.next_session(self.root, now=before, fetcher=failed)
        self.assertEqual(result["status"], "UNAVAILABLE")
        self.assertIsNone(result["session"])
        self.assertEqual(result["execution_authorization"]["reason_code"],
                         "NO_TRUSTWORTHY_UPCOMING_SESSION")
        self.assertFalse(result["execution_authorization"]
                         ["paper_execution_granted_by_calendar"])

    def test_reject_malformed_source_without_replacing_good_cache(self):
        now = datetime(2026, 11, 7, 11, 30, tzinfo=IST)
        first = cal.next_session(self.root, now=now,
                                 fetcher=lambda _: self.normal)
        old = (self.root / cal.calendar_source.DEFAULT_CACHE).read_bytes()
        cache = self.root / cal.calendar_source.DEFAULT_CACHE
        cal._last_attempt.pop(str(cache.resolve()), None)
        second = cal.next_session(self.root, now=now + timedelta(hours=3),
                                  fetcher=lambda _: b'{"status":"success","data":[]}')
        self.assertEqual(second["calendar_health"], "STALE")
        self.assertEqual(second["session"]["date"], first["session"]["date"])
        self.assertEqual((self.root / cal.calendar_source.DEFAULT_CACHE).read_bytes(), old)

    def test_fresh_matching_date_timing_overrides_stale_annual_cache(self):
        now = datetime(2026, 12, 29, 11, 34, tzinfo=IST)
        annual = {"year": 2026, "retrieved_at": "2026-12-29T08:00:00+05:30",
                  "events": {}}
        crosscheck = {
            "days": {"2026-12-29": {
                "health": "FRESH", "checked_at": now.isoformat(),
                "evidence": {"state": "OPEN", "start": "09:15",
                             "end": "15:30",
                             "source_url": "https://api.upstox.com/v2/market/timings/2026-12-29"}}},
            "rss": {"health": "FRESH", "checked_at": now.isoformat(),
                    "evidence": {"notices": []}},
            "circulars_source_url": "https://www.nseindia.com/resources/exchange-communication-circulars",
        }
        with patch.object(cal, "_calendar", return_value=(annual, "STALE")), \
                patch("india_trader.session_crosscheck.check", return_value=crosscheck):
            result = cal.next_session(
                self.root, now=now, fetcher=lambda _: b"ignored",
                timing_fetcher=lambda *_: b"ignored", rss_fetcher=lambda: b"ignored")

        self.assertEqual(result["status"], "VERIFIED")
        self.assertEqual(result["session"]["date"], "2026-12-29")
        self.assertEqual(result["session"]["confidence"], "RECENT_PROVIDER_CALENDAR")
        self.assertEqual(result["crosscheck"]["date_timings"]["state"], "MATCH")
        self.assertEqual(result["crosscheck"]["nse_circulars"]["state"], "CHECKED")
        self.assertTrue(result["session"]["active"])

    def test_authenticated_web_endpoint_does_not_call_automation(self):
        from fastapi.testclient import TestClient
        from india_trader.web_api import create_app
        token = "test-only-dashboard-token-unique-string"
        app = create_app(root=self.root, token=token, frontend_dist=self.root / "missing")
        now = datetime(2026, 11, 7, 11, 30, tzinfo=IST)
        with patch("india_trader.next_market_session.next_session",
                   return_value=cal.next_session(
                       self.root, now=now, fetcher=lambda _: self.normal)) as query:
            with TestClient(app) as client:
                self.assertEqual(client.get("/api/market/next-session").status_code, 401)
                result = client.get("/api/market/next-session", headers={
                    "Authorization": "Bearer " + token})
                self.assertEqual(result.status_code, 200)
                self.assertEqual(result.json()["session"]["date"], "2026-11-08")
                self.assertTrue(result.json()["display_only"])
                self.assertEqual(result.json()["execution_authorization"]["state"],
                                 "NOT_AUTHORIZED_BY_CALENDAR")
                self.assertFalse(result.json()["execution_authorization"]
                                 ["paper_execution_granted_by_calendar"])
            # create_app canonicalizes its root; Windows can supply the same
            # directory under an 8.3 short path (RUNNER~1) or its long path.
            # Compare the canonical root while keeping the exact call count.
            query.assert_called_once_with(self.root.resolve(), refresh=False)


if __name__ == "__main__":
    from unittest import main
    main()
