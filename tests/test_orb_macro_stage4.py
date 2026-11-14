"""Stage 4: official RBI/Union Budget and adjacent NSE holiday BUY blackouts."""
from datetime import date, datetime, timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from india_trader.core import IST
from india_trader.orb_macro_blackout import (
    BUDGET, MacroBlackoutError, entry_clear, RBI_SOURCE)

AT = datetime(2026, 11, 17, 10, 15, tzinfo=IST)


class MacroSessionProof(TestCase):
    @patch("india_trader.orb_macro_blackout.trading_day")
    def test_unaffected_regular_session_is_allowed(self, trading):
        trading.return_value = (True, "")
        record = entry_clear(AT.date(), root=".", now=AT)
        self.assertEqual(record["status"], "CLEAR_FOR_ENTRY_RESEARCH")
        self.assertEqual(record["rbi_source"], RBI_SOURCE)

    @patch("india_trader.orb_macro_blackout.trading_day")
    def test_documented_december_2026_rbi_mpc_blocks_new_entry(self, trading):
        now = datetime(2026, 12, 4, 11, 0, tzinfo=IST)
        with self.assertRaisesRegex(
                MacroBlackoutError, "RBI_MPC_POLICY_DAY"):
            entry_clear(now.date(), root=".", now=now)

    @patch("india_trader.orb_macro_blackout.trading_day")
    def test_neighboring_midweek_nse_holiday_blocks_entry(self, trading):
        trading.side_effect = lambda day, **kwargs: (
            (False, "NSE holiday: official cash session closed")
            if day == date(2026, 11, 18) else (True, ""))
        with self.assertRaisesRegex(
                MacroBlackoutError, "ADJACENT_MIDWEEK_NSE_HOLIDAY"):
            entry_clear(AT.date(), root=".", now=AT)

    @patch("india_trader.orb_macro_blackout.trading_day")
    def test_unknown_future_exchange_session_never_becomes_clear(self, trading):
        trading.return_value = (False, "NSE holiday calendar not verified")
        with self.assertRaisesRegex(
                MacroBlackoutError, "ADJACENT_EXCHANGE_CALENDAR_UNVERIFIED"):
            entry_clear(AT.date(), root=".", now=AT)

    @patch("india_trader.orb_macro_blackout.trading_day")
    def test_budget_season_fails_closed_until_published_reviewed_date(
            self, trading):
        trading.return_value = (True, "")
        now = datetime(2027, 1, 29, 10, 15, tzinfo=IST)
        with TemporaryDirectory() as directory:
            with self.assertRaisesRegex(
                    MacroBlackoutError, "BUDGET_OFFICIAL_DATE_UNVERIFIED"):
                entry_clear(now.date(), root=directory, now=now)

            path = Path(directory) / BUDGET
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({
                "budget_year": 2027,
                "published_budget_date": "2027-02-01",
                "official_source_url": "https://pib.gov.in/PressReleasePage.aspx?PRID=TEST",
                "official_sha256": "a"*64,
                "reviewed_by_operator": True,
                "reviewed_at": "2027-01-28T12:15:00+05:30",
            }), encoding="utf-8")
            permitted = entry_clear(now.date(), root=directory, now=now)
            self.assertEqual(permitted["date"], "2027-01-29")
            day = datetime(2027, 2, 1, 10, 15, tzinfo=IST)
            with self.assertRaisesRegex(
                    MacroBlackoutError, "UNION_BUDGET_DAY"):
                entry_clear(day.date(), root=directory, now=day)

    def test_unknown_fiscal_year_never_reuses_expired_rbi_schedule(self):
        day = datetime(2027, 3, 5, 11, 0, tzinfo=IST)
        with self.assertRaisesRegex(
                MacroBlackoutError, "NEXT_FISCAL_YEAR_MPC_SOURCE_UNVERIFIED"):
            entry_clear(day.date(), root=".", now=day)
