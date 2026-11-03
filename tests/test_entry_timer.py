"""Completed-bar and bounded-watch checks for Indian entry timer."""
import contextlib
from datetime import datetime, time, timedelta
import io
import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

from india_trader import entry_timer as e
from india_trader.core import IST
from india_trader.trade_workflow import exit_plan


def chart(interval="5m", gap=None, volume=1000, ticker="RELIANCE.NS"):
    step = 5 if interval == "5m" else 1
    n_open = 15 // step
    start = datetime(2026, 10, 28, 9, 15, tzinfo=IST)
    stamps, opens, highs, lows, closes, volumes = [], [], [], [], [], []
    for i in range(n_open + 3):
        if i == gap:
            continue
        close = 100 if i < n_open else 101 if i == n_open else 103
        stamps.append(int((start + timedelta(minutes=i * step)).timestamp()))
        opens.append(100)
        highs.append(102 if i < n_open else 104)
        lows.append(99)
        closes.append(close)
        volumes.append(volume)
    doc = {"chart": {"result": [{"meta": {"symbol": ticker, "currency": "INR",
                "dataGranularity": interval, "regularMarketTime": stamps[-1] + step * 60},
            "timestamp": stamps, "indicators": {"quote": [{"open": opens, "high": highs,
                 "low": lows, "close": closes, "volume": volumes}]}}]}}
    return json.dumps(doc).encode()


def at(hm):
    return datetime.fromisoformat("2026-10-28T" + hm + ("" if hm.count(":") == 2 else ":00") + "+05:30")


def candle_rows():
    payload = json.loads(chart())["chart"]["result"][0]
    quote = payload["indicators"]["quote"][0]
    return [{"timestamp": datetime.fromtimestamp(ts, IST).isoformat(),
             **{field: quote[field][i] for field in ("open", "high", "low", "close", "volume")}}
            for i, ts in enumerate(payload["timestamp"])]


class EntryTimerTests(unittest.TestCase):
    def test_first_completed_orb_close_and_exit_handoff(self):
        c = e.parse_chart(chart(), "RELIANCE.NS", "5m")
        before = e.evaluate(c, at("09:39:59"))
        self.assertEqual(before["status"], "WAIT")
        result = e.evaluate(c, at("09:40"))
        self.assertEqual(result["status"], "TRIGGERED")
        self.assertEqual(result["trigger_at"], "2026-10-28T09:40:00+05:30")
        self.assertEqual(result["entry_price"], 103)
        self.assertEqual(exit_plan(result, tick_size="0.05")["status"], "PLANNED")

    def test_live_forming_candle_is_ignored_until_complete_and_settled(self):
        c = e.parse_chart(chart(), "RELIANCE.NS", "5m")
        c["entry_ready"] = True
        c["data_time"] = at("09:40:30")
        forming = e.evaluate(c, at("09:40:30"), live=True)
        self.assertNotEqual(forming["status"], "TRIGGERED")
        self.assertEqual(forming["completed_bars"], 4)
        c["data_time"] = at("09:41:00")
        settled = e.evaluate(c, at("09:41:00"), live=True)
        self.assertEqual(settled["status"], "TRIGGERED")
        self.assertEqual(settled["trigger_bar_start"], at("09:35").isoformat())

    def test_live_stale_chart_does_not_reemit_old_breakout(self):
        c = e.parse_chart(chart(), "RELIANCE.NS", "5m")
        c["entry_ready"] = True
        c["data_time"] = at("09:40:00")
        self.assertEqual(e.evaluate(c, at("09:50:31"), live=True)["status"], "STALE_DATA")
        # A current metadata timestamp must not revive an old completed bar.
        c["data_time"] = at("09:50:31")
        self.assertEqual(e.evaluate(c, at("09:50:31"), live=True)["status"], "STALE_DATA")

    def test_completed_five_minute_bar_remains_current_until_next_bar_settles(self):
        c = e.parse_chart(chart(), "RELIANCE.NS", "5m")
        c["entry_ready"] = True
        c["data_time"] = at("09:43:30")
        result = e.evaluate(c, at("09:43:30"), live=True)
        self.assertEqual(result["status"], "TRIGGERED")
        self.assertEqual(result["trigger_at"], at("09:40").isoformat())

    def test_live_entry_window_and_session_cutoffs(self):
        c = e.parse_chart(chart(), "RELIANCE.NS", "5m")
        c["entry_ready"] = True
        c["data_time"] = at("09:40:00")
        settings = {"no_entries_before": time(9, 45), "no_entries_after": time(15, 10)}
        self.assertEqual(e.evaluate(c, at("09:41"), live=True, settings=settings)["status"],
                         "WAIT")
        settings = {"no_entries_before": time(9, 15), "no_entries_after": time(9, 40)}
        self.assertEqual(e.evaluate(c, at("09:41"), live=True, settings=settings)["status"],
                         "EXPIRED")
        self.assertEqual(e.evaluate(c, at("09:14"), live=True)["status"], "NOT_OPEN")
        self.assertEqual(e.evaluate(c, datetime(2026, 10, 20, 9, 41, tzinfo=IST),
                                    live=True)["status"], "MARKET_CLOSED")

    def test_one_minute_and_volume_rule(self):
        c = e.parse_chart(chart("1m"), "RELIANCE.NS", "1m")
        self.assertEqual(e.evaluate(c, at("09:32"), interval="1m")["status"], "TRIGGERED")
        self.assertEqual(e.evaluate(c, at("09:32"), interval="1m", min_volume_x=1.5)["status"], "WAIT")

    def test_missing_bars_block_and_optional_volume_filter(self):
        self.assertEqual(e.evaluate(e.parse_chart(chart(gap=1), "RELIANCE.NS", "5m"), at("09:40"))["status"],
                         "DATA_GAP")
        zero = e.parse_chart(chart(volume=0), "RELIANCE.NS", "5m")
        self.assertEqual(e.evaluate(zero, at("09:40"))["status"], "TRIGGERED")
        self.assertEqual(e.evaluate(zero, at("09:40"))["volume_quality"], "MISSING_OR_ZERO")
        self.assertEqual(e.evaluate(zero, at("09:40"), min_volume_x=1)["status"], "VOLUME_UNVERIFIED")

    def test_wrong_symbol_currency_and_interval_rejected(self):
        with self.assertRaises(e.EntryError):
            e.parse_chart(chart(), "TCS.NS", "5m")
        with self.assertRaises(e.EntryError):
            e.parse_chart(chart(), "RELIANCE.NS", "1m")
        self.assertEqual(e.ticker("500325.BO"), "500325.BO")

    def test_bse_cash_chart_uses_explicit_calendar_proxy_note(self):
        c = e.parse_chart(chart(ticker="500325.BO"), "500325.BO", "5m")
        with patch.object(e.calendar_source, "status", return_value={"state": "UNKNOWN"}):
            result = e.evaluate(c, at("09:40"))
        self.assertEqual(result["status"], "TRIGGERED")
        self.assertIn("BSE closures unverified", result["calendar_note"])

    def test_bse_public_calendar_closure_blocks_entry(self):
        c = e.parse_chart(chart(ticker="500325.BO"), "500325.BO", "5m")
        with patch.object(e.calendar_source, "status", return_value={"state": "SPECIAL", "reason": "Muhurat"}):
            result = e.evaluate(c, at("09:40"))
        self.assertEqual(result["status"], "MARKET_CLOSED")
        self.assertIn("BSE special", result["reason"])

    def test_preopen_watch_waits_without_fetching(self):
        current = [at("09:00")]
        calls = []
        def provider(now):
            calls.append(now)
            raise AssertionError("no chart should be fetched before the first close")
        def sleep(seconds):
            current[0] += timedelta(seconds=seconds)
        with tempfile.TemporaryDirectory() as folder:
            result = e.watch_loop(provider, lambda: current[0], sleep, lambda line: None,
                SimpleNamespace(interval="5m", every=30), "RELIANCE.NS", at("09:00"),
                at("09:10"), str(Path(folder) / "state.json"), str(Path(folder) / "entry.json"),
                simulated=True)
        self.assertEqual(result, 1)
        self.assertEqual(calls, [])

    def test_live_requires_provider_last_trade_time(self):
        c = e.parse_chart(chart(), "RELIANCE.NS", "5m")
        c["data_time"] = None
        self.assertEqual(e.evaluate(c, at("09:40"), live=True)["status"], "DATA_UNVERIFIED")

    def test_market_closed_and_expiry(self):
        c = e.parse_chart(chart(), "RELIANCE.NS", "5m")
        self.assertEqual(e.evaluate(c, datetime(2026, 10, 20, 10, tzinfo=IST))["status"], "MARKET_CLOSED")
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "entry.json"
            p.write_bytes(chart())
            with contextlib.redirect_stdout(io.StringIO()):
                code = e.main(["check", "RELIANCE", "--offline", str(p), "--now", "2026-10-28T09:31:00+05:30"])
            self.assertEqual(code, 1)

    def test_offline_watch_writes_once_and_replays_bars(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "RELIANCE.NS.json").write_bytes(chart())
            state, out = root / "state.json", root / "entry.json"
            args = ["watch", "RELIANCE", "--offline", str(root), "--now", "2026-10-28T09:15:00+05:30",
                    "--until", "09:45", "--state", str(state), "--out", str(out)]
            with contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(e.main(args), 0)
            self.assertIn("09:35 bar closed", output.getvalue())
            self.assertEqual(json.loads(out.read_text())["status"], "TRIGGERED")
            first = out.read_bytes()
            with contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(e.main(args), 1)
            self.assertIn("ALREADY_RECORDED", output.getvalue())
            self.assertEqual(first, out.read_bytes())

    def test_watchlist_checks_each_symbol(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "RELIANCE.NS.json").write_bytes(chart())
            (root / "watchlist.json").write_text('{"hits":[{"symbol":"RELIANCE.NS"},{"symbol":"TCS.NS"}]}')
            with contextlib.redirect_stdout(io.StringIO()) as output:
                code = e.main(["watchlist", "--watchlist", str(root / "watchlist.json"),
                               "--offline", str(root), "--now", "2026-10-28T09:40:00+05:30", "--json"])
            self.assertEqual(code, 0)
            rows = json.loads(output.getvalue())
            self.assertEqual(rows[0]["result"]["status"], "TRIGGERED")
            self.assertIsNotNone(rows[1]["error"])

    def test_configured_upstox_precedes_yahoo_and_labels_fallback(self):
        day = datetime(2026, 10, 28, tzinfo=IST).date()
        with patch.dict("os.environ", {"UPSTOX_ANALYTICS_TOKEN": "test-token"}), \
                patch("india_trader.intraday_sources.upstox_instrument", return_value="INE002A01018"), \
                patch("india_trader.intraday_sources.upstox_bars", return_value=candle_rows()) as up, \
                patch("india_trader.entry_timer._fetch_yahoo") as yahoo:
            result = e.get_chart("RELIANCE.NS", "5m", day)
        self.assertIn("Upstox", result["source"])
        up.assert_called_once()
        yahoo.assert_not_called()
        with patch.dict("os.environ", {"UPSTOX_ANALYTICS_TOKEN": "test-token"}), \
                patch("india_trader.intraday_sources.upstox_instrument", side_effect=ValueError("test")), \
                patch("india_trader.entry_timer._fetch_yahoo", return_value=chart()):
            result = e.get_chart("RELIANCE.NS", "5m", day)
        self.assertIn("Yahoo", result["source"])
        self.assertEqual(result["provider_attempts"][0]["status"], "FAILED")

    def test_fyers_between_upstox_and_yahoo(self):
        day = datetime(2026, 10, 28, tzinfo=IST).date()
        with patch.dict("os.environ", {"UPSTOX_ANALYTICS_TOKEN": "test-token",
                                    "FYERS_APP_ID": "APP-100", "FYERS_ACCESS_TOKEN": "test-token"}), \
                patch("india_trader.intraday_sources.upstox_instrument", side_effect=ValueError("test")), \
                patch("india_trader.intraday_sources.fyers_bars", return_value=candle_rows()) as fyers, \
                patch("india_trader.entry_timer._fetch_yahoo") as yahoo:
            result = e.get_chart("RELIANCE.NS", "5m", day)
        self.assertIn("FYERS", result["source"])
        self.assertEqual(result["provider_attempts"][0]["source"], "UPSTOX")
        fyers.assert_called_once()
        yahoo.assert_not_called()


if __name__ == "__main__":
    unittest.main()
