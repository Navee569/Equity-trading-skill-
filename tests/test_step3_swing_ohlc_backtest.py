"""Focused OHLC execution tests; synthetic bars never become performance evidence."""
from copy import deepcopy
import unittest
from unittest.mock import patch

from india_trader import swing_ohlc_backtest as s
from india_trader import swing_scan
from tests.test_step10_backtest import sample_tape


class SwingOhlcExecutionTests(unittest.TestCase):
    def setUp(self):
        self.tape = sample_tape()
        rows = self.tape["history"]["TEST.NS"]
        prices = [
            (300, 304, 296, 300),
            (301, 305, 295, 303),
            (305, 315, 300, 310),
            (310, 325, 305, 320),
            (320, 324, 315, 321),
        ]
        for i, values in enumerate(prices, start=280):
            rows[i].update(zip(("open", "high", "low", "close"), values))
            rows[i]["volume"] = 2_000_000
        self.signal = {"ticker": "TEST.NS", "entry": 302,
                       "close": 300, "stop": 290, "t1": 310, "t2": 320,
                       "sizing": {"qty": 100}, "effective_risk_pct": 1,
                       "setup": "BREAKOUT"}

    def _screen(self, *args, **kwargs):
        day = kwargs["as_of"]
        first_day = self.tape["history"]["^NSEI"][280]["date"]
        return {"status": "SCANNED", "signals": [self.signal]
                if day.isoformat() == first_day else [], "skipped": []}

    def test_next_session_entry_partial_target_then_final_target(self):
        with patch.object(swing_scan, "screen_swing", side_effect=self._screen):
            result = s.run(self.tape, first=280, last=284)
        self.assertEqual(result["acceptance"], "NOT_ACCEPTED")
        self.assertEqual(result["counts"]["ENTRY_FILLED"], 1)
        self.assertEqual([t["reason"] for t in result["trades"]],
                         ["PARTIAL_TARGET_1", "TARGET_2"])
        self.assertEqual(sum(t["quantity"] for t in result["trades"]),
                         result["fills"][0]["quantity"])
        self.assertEqual(result["open_positions"], [])

    def test_stop_wins_ambiguous_stop_and_target_bar(self):
        tape = deepcopy(self.tape)
        tape["history"]["TEST.NS"][282].update(
            {"open": 305, "high": 325, "low": 285, "close": 310})
        with patch.object(swing_scan, "screen_swing", side_effect=self._screen):
            result = s.run(tape, first=280, last=282)
        self.assertEqual(result["trades"][0]["reason"], "STOP_FIRST")
        self.assertEqual(result["open_positions"], [])

    def test_max_holding_exit_at_later_open(self):
        tape = deepcopy(self.tape)
        for i in range(282, 285):
            tape["history"]["TEST.NS"][i].update(
                {"open": 303, "high": 305, "low": 295, "close": 303})
        with patch.object(swing_scan, "screen_swing", side_effect=self._screen):
            result = s.run(tape, first=280, last=284, max_hold=3)
        self.assertEqual(result["trades"][0]["reason"], "MAX_HOLD_OPEN")
        self.assertEqual(result["trades"][0]["holding_sessions"], 3)
        self.assertEqual(result["open_positions"], [])

    def test_historical_exchange_charge_tiers_are_dated(self):
        self.assertEqual(s._schedule("2022-01-01")["exchange_txn_bps"], 0.345)
        self.assertEqual(s._schedule("2023-04-01")["exchange_txn_bps"], 0.325)
        self.assertEqual(s._schedule("2024-10-01")["exchange_txn_bps"], 0.297)


if __name__ == "__main__":
    unittest.main()
