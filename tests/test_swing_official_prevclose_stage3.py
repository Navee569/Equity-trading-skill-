"""Stage 3: official date-scoped raw close proof for split/bonus history."""
from datetime import date, datetime
from unittest import TestCase
from unittest.mock import patch

from india_trader.core import IST
from india_trader.swing_official_prevclose import (
    PrevCloseEvidenceError, collect)

AT = datetime(2026, 11, 16, 8, 31, tzinfo=IST)


def csv_blob(include_second=True):
    text = ("SYMBOL,SERIES,PREV_CLOSE,HIGH_PRICE,LOW_PRICE,CLOSE_PRICE\n"
            "ABC,EQ,990.00,1010.00,980.00,1000.00\n")
    if include_second:
        text += "XYZ,EQ,150.00,155.00,146.00,152.00\n"
    text += "UNRELATED,EQ,90.00,92.00,89.00,91.00\n"
    return text.encode("utf-8")


class NSEPreExBhavProof(TestCase):
    @patch("india_trader.swing_official_prevclose.trading_day")
    @patch("india_trader.swing_official_prevclose.official_get")
    def test_exact_previous_session_source_and_closes(self, fetch, day):
        day.side_effect = lambda session, **kwargs: (
            session.weekday() < 5, "weekend")
        fetch.return_value = csv_blob()
        source = collect(
            ".", date(2026, 11, 16), ["ABC.NS", "XYZ.NS"], now=AT)
        self.assertEqual(source["as_of"], "2026-11-13")
        self.assertEqual(source["closes"], {
            "ABC.NS": 1000.0, "XYZ.NS": 152.0})
        self.assertTrue(source["source_url"].endswith(
            "sec_bhavdata_full_13112026.csv"))
        self.assertEqual(len(source["sha256"]), 64)

    @patch("india_trader.swing_official_prevclose.trading_day")
    @patch("india_trader.swing_official_prevclose.official_get")
    def test_missing_member_cannot_be_treated_as_original_close(self, fetch, day):
        day.side_effect = lambda session, **kwargs: (
            session.weekday() < 5, "weekend")
        fetch.return_value = csv_blob(include_second=False)
        with self.assertRaisesRegex(
                PrevCloseEvidenceError, "STOCK_COVERAGE_UNVERIFIED"):
            collect(
                ".", date(2026, 11, 16), ["ABC.NS", "XYZ.NS"], now=AT)

    @patch("india_trader.swing_official_prevclose.trading_day")
    def test_uncertain_exchange_calendar_blocks_factor_proof(self, day):
        day.return_value = (False, "NSE holiday calendar not verified")
        with self.assertRaisesRegex(
                PrevCloseEvidenceError, "PRE_EX_CALENDAR_UNVERIFIED"):
            collect(".", date(2026, 11, 16), ["ABC.NS"], now=AT)
