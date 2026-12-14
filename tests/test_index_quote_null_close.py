"""Strict Nifty 500 broker index parsing and entry-brake regressions."""
from datetime import datetime, timedelta
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
import json

from india_trader.core import IST, DataError
from india_trader.intraday_sources import upstox_nifty500_index_quote
from india_trader import intraday_orb_execution as execution
from india_trader.orb_gemini import ORBGeminiError, PROFILE

NOW = datetime(2026, 12, 14, 14, 44, 37, tzinfo=IST)


class IndexQuoteRegression(TestCase):
    def quote(self, **updates):
        item = {"instrument_token": "NSE_INDEX|Nifty 500", "last_price": 24172.5,
                "prev_close_price": None, "net_change": -54.75,
                "last_trade_time": str(int(NOW.timestamp() * 1000))}
        item.update(updates)
        payload = {"status": "success", "data": {"NSE_INDEX:Nifty 500": item}}
        return upstox_nifty500_index_quote(
            "test-only-not-a-credential", now=NOW,
            opener=lambda *a, **kw: BytesIO(json.dumps(payload).encode()))

    def test_actual_null_index_previous_close_schema(self):
        quote = self.quote()
        self.assertEqual(quote["prev_close"], 24227.25)
        self.assertEqual(quote["previous_close_source"], "last_price_minus_net_change")
        self.assertTrue(quote["entry_ready"])

    def test_explicit_previous_close_retained(self):
        quote = self.quote(prev_close_price=24227.25, net_change=None)
        self.assertEqual(quote["previous_close_source"], "prev_close_price")
        self.assertEqual(quote["prev_close"], 24227.25)

    def test_positive_and_zero_net_changes_are_absolute_points(self):
        self.assertEqual(self.quote(net_change=0)["prev_close"], 24172.5)
        self.assertEqual(self.quote(net_change=100)["prev_close"], 24072.5)

    def test_missing_invalid_or_nonfinite_net_change_fails_closed(self):
        for value in (None, True, "not-numeric", float("nan"), float("inf"), 30000):
            with self.subTest(value=value), self.assertRaises(DataError):
                self.quote(net_change=value)

    def test_invalid_explicit_close_is_not_replaced_by_fallback(self):
        for value in (0, -1, True, float("nan"), "bad"):
            with self.subTest(value=value), self.assertRaises(DataError):
                self.quote(prev_close_price=value)

    def test_stale_and_future_index_trade_times_still_fail(self):
        for delta in (-11, 1):
            at = NOW + timedelta(seconds=delta)
            with self.subTest(delta=delta), self.assertRaises(DataError):
                self.quote(last_trade_time=str(int(at.timestamp() * 1000)))

    def test_wrong_index_identity_still_fails(self):
        with self.assertRaises(DataError):
            self.quote(instrument_token="NSE_INDEX|Nifty 50")

    def test_derived_close_must_match_independent_official_close(self):
        lifecycle = SimpleNamespace(state_path=Path("/repo/trader/state/ledger.json"))
        with patch("india_trader.intraday_sources.upstox_nifty500_index_quote",
                   return_value=self.quote()):
            self.assertEqual(execution._market_index(lifecycle, NOW, 24227.25)["provider"], "UPSTOX")
            with self.assertRaisesRegex(ORBGeminiError, "PREVIOUS_CLOSE_DISAGREES"):
                execution._market_index(lifecycle, NOW, 25000)

    def test_existing_index_risk_off_limit_is_preserved(self):
        lifecycle = SimpleNamespace(state_path=Path("/repo/trader/state/ledger.json"))
        quote = self.quote(last_price=23800, net_change=-427.25)
        with patch("india_trader.intraday_sources.upstox_nifty500_index_quote", return_value=quote):
            with self.assertRaisesRegex(ORBGeminiError, "INDEX_FELL_MORE_THAN"):
                execution._market_index(lifecycle, NOW, 24227.25)

    def test_entry_history_records_only_allowlisted_data_failure_codes(self):
        for message, expected in (
                ("UPSTOX_NIFTY500_LIVE_INDEX_NOT_VERIFIED", "UPSTOX_NIFTY500_LIVE_INDEX_NOT_VERIFIED"),
                ("private-provider-payload", "DataError")):
            journal = Mock()
            lifecycle = SimpleNamespace(
                state_path=Path("/repo/trader/state/ledger.json"),
                _broker=lambda state: None, _record_decision=journal)
            report = {"entry_wait": []}
            with patch.object(execution, "read_control", side_effect=DataError(message)):
                execution.entry_one(lifecycle, {"active_strategy_version": PROFILE},
                                    {"ticker": "ABC.NS"}, {}, NOW, report)
            self.assertEqual(report["entry_wait"][0]["reason"], expected)
            self.assertEqual(journal.call_args.args[-1], expected)
