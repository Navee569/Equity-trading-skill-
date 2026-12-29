"""Stage 3 official NSE scheduled-results and ex-date blackout regression.

Synthetic exchange rows use the publicly documented bm_symbol/bm_date/
bm_purpose/bm_desc board-meeting format and symbol/date/purpose/bm_desc
event-calendar format. Tests inject all network sources; no fake records
may be used as production eligibility evidence.
"""
from datetime import date, datetime, timedelta
import json
from unittest import TestCase
from unittest.mock import patch

from india_trader.core import IST
from india_trader.swing_nse_events import (
    EventEvidenceError, _event_rows, _session_horizon, _url, check, collect)

AS_OF = date(2026, 11, 13)
ENTRY = date(2026, 11, 16)
AT = datetime(2026, 11, 16, 9, 21, tzinfo=IST)
MEMBERS = ["SYM%03d.NS" % i for i in range(500)]


def board_record(i, *, day="19-Nov-2026", purpose="Dividend only"):
    return {
        "bm_symbol": "SYM%03d" % i, "bm_date": day,
        "bm_purpose": purpose, "bm_desc": "Board Meeting Intimation",
    }


def event_record(i, *, day="19-Nov-2026", purpose="Fund Raising"):
    return {
        "symbol": "SYM%03d" % i, "date": day,
        "purpose": purpose, "bm_desc": "Board meeting",
    }


def sources(*, earn_at="18-Nov-2026", event_at="17-Nov-2026",
            other_at="19-Nov-2026"):
    board = [board_record(i + 40, day=other_at) for i in range(6)]
    board[0] = board_record(
        0, day=earn_at,
        purpose="To consider and approve audited financial results")
    calendar = [event_record(i + 50, day=other_at) for i in range(6)]
    calendar[0] = event_record(
        1, day=event_at,
        purpose="Financial Results")
    return board, calendar


def actions(*, ex_date="2026-11-18"):
    result = {ticker: [] for ticker in MEMBERS}
    result["SYM002.NS"] = [{
        "ex_date": ex_date, "classification": "CAPITAL_PRICE_CHANGE",
        "purpose": "Equity split",
    }]
    return {
        "as_of": "2026-11-25", "sha256": "a" * 64,
        "source_url": "https://www.nseindia.com/api/corporates-corporateActions",
        "stocks": result,
    }


class VerifiedFutureEvents(TestCase):
    @staticmethod
    def dates(day, **kwargs):
        return (day.weekday() < 5, "weekend" if day.weekday() >= 5 else "")

    def fixture(self, **kwargs):
        rows = sources(**kwargs)
        def fetch(route, first, last, *, opener=None):
            body = rows[0] if route == "board" else rows[1]
            return json.dumps(body).encode(), body
        return fetch

    @patch("india_trader.swing_nse_events.trading_day")
    @patch("india_trader.swing_nse_events.nse_corporate_actions")
    @patch("india_trader.swing_nse_events._fetch")
    def test_two_session_blackout_merges_three_real_source_families(
            self, fetch, nse_actions, sessions):
        sessions.side_effect = self.dates
        fetch.side_effect = self.fixture()
        nse_actions.return_value = actions()
        proof = collect(".", AS_OF, MEMBERS, entry_day=ENTRY, now=AT)
        self.assertEqual(
            proof["horizon_sessions"],
            ["2026-11-16", "2026-11-17", "2026-11-18"])
        for t in ("SYM000.NS", "SYM001.NS", "SYM002.NS"):
            clear, hits = check(proof, t, ENTRY, now=AT, max_age_seconds=300)
            self.assertFalse(clear, t)
            self.assertTrue(hits)
        clear, hits = check(
            proof, "SYM003.NS", ENTRY, now=AT, max_age_seconds=300)
        self.assertTrue(clear)
        self.assertEqual(hits, [])
        self.assertEqual(proof["sources"]["board"]["market_row_count"], 6)
        self.assertEqual(proof["sources"]["calendar"]["market_row_count"], 6)
        self.assertTrue(proof["paper_only"])
        self.assertFalse(proof["orders_possible"])

    def test_no_api_rows_cannot_prove_all_stocks_event_free(self):
        payload = json.dumps([]).encode()
        with self.assertRaisesRegex(
                EventEvidenceError, "MARKET_COVERAGE_UNVERIFIED"):
            _event_rows(payload, [], "calendar",
                        ENTRY, ENTRY + timedelta(days=10))

    def test_board_meeting_sample_schema_detects_financial_results(self):
        rows = [board_record(i + 10) for i in range(6)]
        rows[0] = board_record(
            0, day="17-Nov-2026",
            purpose="Unaudited Financial Results for the Quarter")
        result = _event_rows(
            json.dumps(rows).encode(), rows, "board",
            ENTRY, ENTRY + timedelta(days=10))
        self.assertTrue(any(e["ticker"] == "SYM000.NS" and
                            e["kind"] == "EARNINGS_OR_FINANCIAL_RESULTS"
                            for e in result["relevant_events"]))

    def test_calendar_bm_desc_is_a_real_purpose_field(self):
        rows = [event_record(i + 10) for i in range(6)]
        rows[0] = event_record(1, purpose="Board Meeting")
        rows[0]["bm_desc"] = (
            "To approve audited financial results for the quarter")
        result = _event_rows(
            json.dumps(rows).encode(), rows, "calendar",
            ENTRY, ENTRY + timedelta(days=10))
        self.assertIn(
            "SYM001.NS", {r["ticker"] for r in result["relevant_events"]})

    def test_invalid_or_future_lying_calendar_rows_fail_closed(self):
        rows, _ = sources()
        rows[1] = {**rows[1], "bm_date": "30-Dec-2028"}
        with self.assertRaisesRegex(
                EventEvidenceError, "OUTSIDE_REQUEST_WINDOW"):
            _event_rows(
                json.dumps(rows).encode(), rows, "board",
                ENTRY, ENTRY + timedelta(days=10))

    def test_missing_known_symbol_or_hash_is_not_clear(self):
        document = {
            "schema": 1, "entry_day": ENTRY.isoformat(),
            "paper_only": True, "orders_possible": False,
            "sources": {
                "board": {"sha256": "a" * 64},
                "calendar": {"sha256": "b" * 64},
                "nse_actions": {"sha256": "c" * 64},
            },
            "stocks": {"SYM000.NS": {"clear": True, "blackout": []}},
            "captured_at": AT.isoformat(),
        }
        with self.assertRaisesRegex(
                EventEvidenceError, "TICKER_PROOF_UNAVAILABLE"):
            check(document, "SYM049.NS", ENTRY, now=AT)
        with self.assertRaisesRegex(
                EventEvidenceError, "PROOF_STALE"):
            check(document, "SYM000.NS", ENTRY,
                  now=AT + timedelta(minutes=6),
                  max_age_seconds=300)

    @patch("india_trader.swing_nse_events.trading_day")
    @patch("india_trader.swing_nse_events.nse_corporate_actions")
    @patch("india_trader.swing_nse_events._fetch")
    def test_weekend_does_not_shrink_two_trading_session_blackout(
            self, fetch, nse_actions, sessions):
        friday = date(2026, 11, 20)
        clock = datetime(2026, 11, 20, 9, 20, tzinfo=IST)
        sessions.side_effect = self.dates
        fetch.side_effect = self.fixture(
            earn_at="23-Nov-2026", event_at="24-Nov-2026",
            other_at="23-Nov-2026")
        official = actions(ex_date="2026-11-24")
        official["as_of"] = "2026-12-01"
        nse_actions.return_value = official
        proof = collect(".", AS_OF, MEMBERS, entry_day=friday, now=clock)
        self.assertEqual(
            proof["horizon_sessions"],
            ["2026-11-20", "2026-11-23", "2026-11-24"])
        self.assertFalse(check(proof, "SYM000.NS", friday)[0])

    @patch("india_trader.swing_nse_events.trading_day")
    def test_future_session_uncertainty_blocks(self, sessions):
        sessions.return_value = (
            False, "NSE holiday calendar not verified for 2027")
        with self.assertRaisesRegex(
                EventEvidenceError, "FUTURE_SESSION_HOLIDAYS_UNVERIFIED"):
            collect(".", AS_OF, MEMBERS, entry_day=ENTRY, now=AT)

    def test_official_2027_calendar_covers_year_boundary_event_horizon(self):
        clock = datetime(2026, 12, 29, 14, 9, tzinfo=IST)
        horizon = _session_horizon(date(2026, 12, 30), now=clock, root=".")
        self.assertEqual(horizon, [
            date(2026, 12, 30), date(2026, 12, 31), date(2027, 1, 1)])

    def test_source_url_stays_on_exact_nse_origin(self):
        self.assertEqual(
            _url("calendar", ENTRY, ENTRY + timedelta(days=10)).split("?")[0],
            "https://www.nseindia.com/api/event-calendar")
        with self.assertRaises(EventEvidenceError):
            _url("external", ENTRY, ENTRY + timedelta(days=1))


if __name__ == "__main__":
    import unittest
    unittest.main()
