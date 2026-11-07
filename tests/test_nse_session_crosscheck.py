"""Offline NSE next-session crosschecks: annual, per-date, and official RSS.

All fixtures are synthetic. Tests never make external network requests,
invoke strategy engines, or attempt real-money orders.
"""
from datetime import date, datetime, timedelta, time
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from india_trader.core import IST
from india_trader import next_market_session as main
from india_trader import session_crosscheck as cx
from tests.test_calendar_source import event
from tests.test_next_market_session import raw_events

NOW = datetime(2026, 11, 7, 11, 30, tzinfo=IST)
CIRCULARS = "https://nsearchives.nseindia.com/content/circulars/CMTR90000.pdf"


def _timestamp(day, hour):
    return int(datetime.combine(date.fromisoformat(day), time.fromisoformat(hour), IST).timestamp() * 1000)


def timing(day, start="09:15", end="15:30", *, closed=False):
    exchange = [{"exchange": "MCX",
                 "start_time": _timestamp(day, "09:00"),
                 "end_time": _timestamp(day, "23:30")}]
    if not closed:
        exchange.append({"exchange": "NSE",
                         "start_time": _timestamp(day, start),
                         "end_time": _timestamp(day, end)})
    return json.dumps({"status": "success", "data": exchange}).encode()


def rss(*entries):
    inner = "".join(
        "<item><title>" + title + "</title><link>" + link + "</link>"
        "<pubDate>Fri, 06 Nov 2026 09:00:00 +0530</pubDate></item>"
        for title, link in entries
    )
    if not inner:
        inner = ("<item><title>Listing of equity shares</title>"
                 "<link>https://www.nseindia.com/resources/exchange-communication-circulars</link>"
                 "<pubDate>Fri, 06 Nov 2026 09:00:00 +0530</pubDate></item>")
    return ("<?xml version='1.0'?><rss version='2.0'><channel>"
            "<title>NSE circulars</title>" + inner + "</channel></rss>").encode()


class DateSpecificNseChecks(unittest.TestCase):
    def setUp(self):
        f = TemporaryDirectory()
        self.addCleanup(f.cleanup)
        self.root = Path(f.name)
        self.annual = raw_events(
            event("2026-11-10", "TRADING_HOLIDAY", closed=("NSE",)),
            event("2026-11-08", "SPECIAL_TIMING",
                  opened=(("NSE", "14:20", "15:30"),),
                  description="Diwali Muhurat"))

    def _schedule(self, when=NOW, by_day=None, rss_feed=None, annual=None):
        by_day = by_day or {}
        feed = rss() if rss_feed is None else rss_feed
        return main.next_session(
            self.root, now=when, fetcher=lambda token: self.annual if annual is None else annual,
            timing_fetcher=lambda day, token: by_day.get(day, timing(day, closed=True)),
            rss_fetcher=lambda: feed)

    def test_upstox_timestamp_milliseconds_are_checked_for_local_day(self):
        doc = cx.parse_timing(timing("2026-11-08", "14:20", "15:30"), "2026-11-08")
        self.assertEqual(doc["state"], "OPEN")
        self.assertEqual((doc["start"], doc["end"]), ("14:20", "15:30"))
        with self.assertRaises(cx.CrosscheckError):
            cx.parse_timing(timing("2026-11-08"), "2026-11-09")

    def test_malformed_seconds_duplicate_nse_and_empty_source_rejected(self):
        day = "2026-11-09"
        for raw in (
            b'{"status":"success","data":[]}',
            b'{"status":"success","data":[{"exchange":"NSE","start_time":1690000000,"end_time":1690080000}]}',
            b'{"status":"success","data":[{"exchange":"NSE"},{"exchange":"NSE"}]}',
        ):
            with self.subTest(payload=raw):
                with self.assertRaises(cx.CrosscheckError):
                    cx.parse_timing(raw, day)

    def test_missing_nse_but_valid_other_exchange_confirms_closed(self):
        self.assertEqual(cx.parse_timing(timing("2026-11-10", closed=True),
                                         "2026-11-10")["state"], "CLOSED")

    def test_weekend_special_from_daily_feed_preempts_normal_monday(self):
        now = datetime(2026, 11, 14, 17, tzinfo=IST)
        annual = raw_events(event("2026-11-24", "TRADING_HOLIDAY", closed=("NSE",)))
        result = self._schedule(now, annual=annual, by_day={
            "2026-11-15": timing("2026-11-15", "12:20", "13:20"),
            "2026-11-16": timing("2026-11-16"),
        })
        self.assertEqual(result["session"]["date"], "2026-11-15")
        self.assertEqual(result["session"]["kind"], "SPECIAL")
        self.assertEqual(result["crosscheck"]["date_timings"]["state"], "DATE_API_DISCOVERY")
        self.assertEqual(result["status"], "VERIFIED")

    def test_sudden_holiday_closure_prevents_stale_weekday_schedule(self):
        now = datetime(2026, 11, 9, 16, tzinfo=IST)
        result = self._schedule(now, by_day={
            "2026-11-10": timing("2026-11-10", closed=True),
            "2026-11-11": timing("2026-11-11", closed=True),
            "2026-11-12": timing("2026-11-12"),
        })
        self.assertEqual(result["session"]["date"], "2026-11-12")
        self.assertEqual(result["crosscheck"]["date_timings"]["state"], "MATCH")
        self.assertTrue(result["crosscheck"]["date_timings"]["revisions"])

    def test_annual_nse_holiday_vs_daily_open_is_provisional_not_silent(self):
        now = datetime(2026, 11, 9, 16, tzinfo=IST)
        result = self._schedule(now, by_day={
            "2026-11-10": timing("2026-11-10", "09:15", "15:30")
        })
        self.assertEqual(result["session"]["date"], "2026-11-10")
        self.assertEqual(result["session"]["kind"], "SPECIAL")
        self.assertEqual(result["status"], "PROVISIONAL")
        self.assertTrue(result["session"]["source_conflict"])
        self.assertEqual(result["crosscheck"]["date_timings"]["state"], "CONFLICT")
        self.assertIn("Conflicting", result["warning"])

    def test_two_provider_feeds_cannot_override_published_nse_holiday(self):
        now = datetime(2026, 11, 9, 16, tzinfo=IST)
        annual_open = raw_events(event(
            "2026-11-10", "SPECIAL_TIMING",
            opened=(("NSE", "09:15", "15:30"),),
            description="Unexpected special opening"))
        result = self._schedule(now, annual=annual_open, by_day={
            "2026-11-10": timing("2026-11-10", "09:15", "15:30")
        })
        self.assertEqual(result["session"]["date"], "2026-11-10")
        self.assertTrue(result["session"]["source_conflict"])
        self.assertEqual(result["status"], "PROVISIONAL")
        self.assertEqual(result["crosscheck"]["date_timings"]["state"], "CONFLICT")

    def test_published_2026_closure_conflict_when_annual_feed_offline(self):
        now = datetime(2026, 11, 9, 16, tzinfo=IST)
        def down(_):
            raise OSError("annual source down")
        result = main.next_session(self.root, now=now, fetcher=down,
                                   timing_fetcher=lambda day, _: (
                                       timing(day) if day == "2026-11-10"
                                       else timing(day, closed=True)),
                                   rss_fetcher=rss)
        self.assertEqual(result["session"]["date"], "2026-11-10")
        self.assertEqual(result["status"], "PROVISIONAL")
        self.assertTrue(result["session"]["source_conflict"])

    def test_date_specific_disagreement_with_annual_is_flagged(self):
        when = datetime(2026, 11, 9, 8, tzinfo=IST)
        result = self._schedule(when, by_day={
            "2026-11-09": timing("2026-11-09", "10:30", "12:30")
        })
        self.assertEqual(result["session"]["kind"], "SPECIAL")
        self.assertEqual(result["session"]["start"], "10:30")
        self.assertEqual(result["status"], "PROVISIONAL")
        self.assertTrue(result["session"]["source_conflict"])

    def test_circular_pinned_special_cannot_be_silently_overridden(self):
        result = self._schedule(NOW, by_day={
            "2026-11-08": timing("2026-11-08", "13:30", "14:30")
        })
        self.assertEqual(result["session"]["date"], "2026-11-08")
        self.assertEqual(result["session"]["start"], "14:20")
        self.assertEqual(result["status"], "PROVISIONAL")
        self.assertEqual(result["crosscheck"]["date_timings"]["state"], "CONFLICT")

    def test_new_relevant_nse_circular_is_visible_not_auto_applied(self):
        feed = rss(("Special trading session on November 9, 2026", CIRCULARS))
        result = self._schedule(NOW, by_day={
            "2026-11-08": timing("2026-11-08", "14:20", "15:30")
        }, rss_feed=feed)
        self.assertEqual(result["status"], "PROVISIONAL")
        notices = result["crosscheck"]["nse_circulars"]
        self.assertEqual(notices["state"], "REVIEW_REQUIRED")
        self.assertEqual(notices["notices"][0]["url"], CIRCULARS)
        self.assertIn("manual verification", result["warning"])

    def test_unrelated_nse_circular_does_not_trigger_false_alarm(self):
        feed = rss(("Schedule for Reporting of Holding Statement on account "
                    "of Diwali - Muhurat Trading Session on Sunday", CIRCULARS))
        result = self._schedule(NOW, by_day={
            "2026-11-08": timing("2026-11-08", "14:20", "15:30")
        }, rss_feed=feed)
        self.assertEqual(result["crosscheck"]["nse_circulars"]["state"], "CHECKED")
        self.assertEqual(result["status"], "VERIFIED")

    def test_nse_rss_unreachable_results_in_provisional_schedule(self):
        def failed():
            raise OSError("feed currently blocked")
        result = main.next_session(
            self.root, now=NOW, fetcher=lambda _: self.annual,
            timing_fetcher=lambda day, token: (
                timing(day, "14:20", "15:30") if day == "2026-11-08"
                else timing(day, closed=True)), rss_fetcher=failed)
        self.assertEqual(result["crosscheck"]["nse_circulars"]["state"], "UNAVAILABLE")
        self.assertEqual(result["status"], "PROVISIONAL")

    def test_date_specific_unreachable_is_not_claimed_verified(self):
        def failed(day, token):
            raise TimeoutError("Upstox provider unavailable")
        result = main.next_session(self.root, now=NOW,
                                   fetcher=lambda _: self.annual,
                                   timing_fetcher=failed, rss_fetcher=rss)
        self.assertEqual(result["session"]["date"], "2026-11-08")
        self.assertEqual(result["status"], "PROVISIONAL")
        self.assertEqual(result["crosscheck"]["date_timings"]["health"], "UNAVAILABLE")

    def test_year_2028_uses_new_annual_session_plus_live_date_api(self):
        now = datetime(2028, 1, 1, 11, 0, tzinfo=IST)
        annual = raw_events(event("2028-01-26", "TRADING_HOLIDAY",
                                  closed=("NSE",)))
        rss_now = ("<rss><channel><item><title>Quarterly company listing</title>"
                   "<link>https://www.nseindia.com/resources/exchange-communication-circulars</link>"
                   "<pubDate>Fri, 31 Dec 2027 09:00:00 +0530</pubDate>"
                   "</item></channel></rss>").encode()
        result = self._schedule(now, annual=annual, rss_feed=rss_now, by_day={
            "2028-01-03": timing("2028-01-03")
        })
        self.assertEqual(result["session"]["date"], "2028-01-03")
        self.assertEqual(result["status"], "VERIFIED")
        self.assertEqual(result["crosscheck"]["date_timings"]["state"],
                         "MATCH")

    def test_2028_still_discovers_date_when_annual_source_is_offline(self):
        now = datetime(2028, 1, 1, 11, tzinfo=IST)
        future_rss = ("<rss><channel><item><title>Quarterly company listing</title>"
                      "<link>https://www.nseindia.com/resources/exchange-communication-circulars</link>"
                      "<pubDate>Fri, 31 Dec 2027 09:00:00 +0530</pubDate>"
                      "</item></channel></rss>").encode()
        def annual_failed(_):
            raise OSError("holiday API currently inaccessible")
        result = main.next_session(
            self.root, now=now, fetcher=annual_failed,
            timing_fetcher=lambda day, _: (timing("2028-01-03")
                        if day == "2028-01-03" else timing(day, closed=True)),
            rss_fetcher=lambda: future_rss)
        self.assertEqual(result["session"]["date"], "2028-01-03")
        self.assertEqual(result["crosscheck"]["date_timings"]["state"],
                         "DATE_API_DISCOVERY")
        self.assertEqual(result["status"], "VERIFIED")

    def test_same_hour_refresh_does_not_repeat_date_queries_or_rss(self):
        seen = []
        def by_day(day, token):
            seen.append(day)
            return timing(day, "14:20", "15:30") if day == "2026-11-08" else timing(day, closed=True)
        fetched = []
        def rss_fetch():
            fetched.append(True)
            return rss()
        a = main.next_session(self.root, now=NOW,
                              fetcher=lambda _: self.annual,
                              timing_fetcher=by_day, rss_fetcher=rss_fetch)
        b = main.next_session(self.root, now=NOW + timedelta(minutes=20),
                              fetcher=lambda _: self.annual,
                              timing_fetcher=by_day, rss_fetcher=rss_fetch)
        self.assertEqual(a["session"]["date"], b["session"]["date"])
        self.assertEqual(len(fetched), 1)
        self.assertEqual(len(seen), len(set(seen)))

    def test_rss_rejects_dtd_entity_and_untrusted_link(self):
        xml = b"<!DOCTYPE foo [<!ENTITY leak SYSTEM 'file:///etc/passwd'>]><rss/>"
        with self.assertRaises(cx.CrosscheckError):
            cx.parse_nse_rss(xml, NOW)
        bad = rss(("Special trading session", "https://evil.invalid/malicious"))
        with self.assertRaises(cx.CrosscheckError):
            cx.parse_nse_rss(bad, NOW)

    def test_old_official_archive_http_link_is_upgraded_to_https(self):
        feed = rss(("Special trading session on November 9, 2026",
                    "http://archives.nseindia.com/content/circulars/CMTR90000.pdf"))
        doc = cx.parse_nse_rss(feed, NOW)
        self.assertTrue(doc["notices"][0]["url"].startswith(
            "https://archives.nseindia.com/"))

    def test_session_display_does_not_authorize_real_or_paper_orders(self):
        result = self._schedule(NOW, by_day={
            "2026-11-08": timing("2026-11-08", "14:20", "15:30")
        })
        self.assertTrue(result["display_only"])
        self.assertTrue(result["execution_calendar_unchanged"])
        self.assertNotIn("orders", result)
        self.assertNotIn("broker", result)


if __name__ == "__main__":
    unittest.main()
