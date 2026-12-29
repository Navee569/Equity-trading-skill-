"""Behavior checks for the NSE adaptation of the upstream three-part scanner."""
import contextlib
import io
import json
import os
import tempfile
import unittest
import zipfile
from datetime import date, datetime, time, timedelta
from pathlib import Path
from types import SimpleNamespace
from tempfile import TemporaryDirectory
from unittest.mock import patch

from india_trader import market_scanner as m
from india_trader.core import IST
from india_trader.universe import parse_bse_scrip_zip


DAY = date(2026, 10, 28)


def bars(closes, volume=1000):
    base = datetime(2026, 10, 28, 9, 15, tzinfo=IST)
    return {
        "t": [int((base + timedelta(minutes=i * 5)).timestamp()) for i in range(len(closes))],
        "c": closes,
        "h": [x + 1 for x in closes],
        "l": [x - 1 for x in closes],
        "v": [volume] * len(closes),
        "meta": {"symbol": "RELIANCE.NS", "currency": "INR"},
    }


def chart(ticker, series):
    return {"chart": {"result": [{
        "meta": {"symbol": ticker, "currency": "INR"},
        "timestamp": series["t"],
        "indicators": {"quote": [{"close": series["c"], "high": series["h"],
                                   "low": series["l"], "volume": series["v"]}]},
    }], "error": None}}


class MarketScannerTests(unittest.TestCase):
    def test_spark_bad_currency_keeps_other_symbol_and_records_reason(self):
        def item(sym, currency):
            return {"symbol": sym, "response": [{"meta": {"symbol": sym, "currency": currency},
                    "timestamp": [1793169000], "indicators": {"quote": [{"close": [100.0]}]}}]}
        wanted = {"RELIANCE.NS": "RELIANCE.NS", "TCS.NS": "TCS.NS"}
        errors = {}
        result = m.parse_spark({"spark": {"result": [item("RELIANCE.NS", "INR"),
                                                     item("TCS.NS", "USD")]}}, wanted, errors)
        self.assertIn("RELIANCE.NS", result)
        self.assertNotIn("TCS.NS", result)
        self.assertIn("INR", errors["TCS.NS"])

    def test_yahoo_fallback_fetches_symbols_one_by_one(self):
        args = SimpleNamespace(max_source_fallback=0, json=True, quiet=True)
        with patch("india_trader.provider_credentials.get_credential", return_value=""), \
                patch.object(m, "yahoo_get", side_effect=m.ScanError("bad chart")) as yahoo:
            data, failed = m.fetch_spark(["RELIANCE.NS", "TCS.NS"], "1d", "5m", 0, args)
        self.assertEqual(data, {})
        self.assertEqual(set(failed), {"RELIANCE.NS", "TCS.NS"})
        self.assertEqual(yahoo.call_count, 2)
        self.assertIn("/chart/RELIANCE.NS", yahoo.call_args_list[0].args[0])
        self.assertIn("/chart/TCS.NS", yahoo.call_args_list[1].args[0])

    def test_bse_stage_one_prefers_upstox_before_yahoo(self):
        from india_trader.market_data_manager import MarketDataManager

        ticker = "500325.BO"
        series = bars([100, 100, 100, 105, 106])
        rows = [{"timestamp": datetime.fromtimestamp(ts, IST).isoformat(),
                 "open": series["c"][i], "high": series["h"][i],
                 "low": series["l"][i], "close": series["c"][i],
                 "volume": series["v"][i]} for i, ts in enumerate(series["t"])]
        args = SimpleNamespace(max_source_fallback=0, json=True, quiet=True)
        with TemporaryDirectory() as root, \
                patch.dict(os.environ, {"UPSTOX_ANALYTICS_TOKEN": "test-token",
                                        "UPSTOX_ANALYTICS_EXPIRES_AT": ""}), \
                patch("india_trader.market_data_manager.MarketDataManager",
                      side_effect=lambda: MarketDataManager(
                          audit_path=Path(root) / "provider-events.jsonl",
                          root=root)), \
                patch.object(m, "yahoo_get") as yahoo, \
                patch("india_trader.intraday_sources.upstox_instrument", return_value="INE002A01018"), \
                patch("india_trader.intraday_sources.upstox_bars", return_value=rows) as up:
            data, failed = m.fetch_spark([ticker], "1d", "5m", 0, args, DAY)
        self.assertIn(ticker, data)
        self.assertIn("Upstox", data[ticker]["meta"]["data_provider"])
        self.assertEqual(failed, {})
        up.assert_called_once()
        yahoo.assert_not_called()

    def test_ist_window_and_holiday(self):
        self.assertEqual(m.to_ist(datetime(2026, 10, 28, 4, 0)), datetime(2026, 10, 28, 9, 30))
        self.assertFalse(m.trading_day(date(2026, 10, 20))[0])
        self.assertFalse(m.trading_day(date(2026, 11, 8))[0])
        self.assertTrue(m.trading_day(date(2027, 1, 4))[0])
        self.assertFalse(m.trading_day(date(2027, 1, 26))[0])
        self.assertFalse(m.trading_day(date(2028, 1, 4))[0])
        with self.assertRaises(m.ScanError):
            m.orb_window(m.parse_now("2026-10-20 10:00"), m.parse_hhmm("10:00"), 15,
                         m.parse_hhmm("15:10"))
        with self.assertRaises(m.ScanError):
            m.orb_window(m.parse_now("2026-10-28 09:25"), None, 15,
                         m.parse_hhmm("15:10"))
        with self.assertRaises(m.ScanError):
            m.orb_window(m.parse_now("2026-10-28 16:00"), None, 15,
                         m.parse_hhmm("15:10"))

    def test_two_stage_limit_reports_unconfirmed(self):
        cutoff = datetime(2026, 10, 28, 9, 40)
        symbols = ["A.NS", "B.NS", "C.NS"]
        # A and C pass the necessary close-only test; A has higher turnover.
        stage1 = {"A.NS": bars([100, 100, 100, 105, 106], 1000),
                  "B.NS": bars([100, 100, 100, 99, 99], 1000),
                  "C.NS": bars([100, 100, 100, 105, 106], 10)}
        confirmed = []
        def confirm(ticker):
            confirmed.append(ticker)
            return stage1[ticker]
        hits, counts, failed = m.scan_orb(stage1, symbols, DAY, cutoff, 15,
                                          min_price=20, confirm=confirm, max_confirm=1)
        self.assertEqual(confirmed, ["A.NS"])
        self.assertEqual([h["symbol"] for h in hits], ["A.NS"])
        self.assertEqual(counts["unconfirmed"], 1)
        self.assertEqual(counts["scanned"], 3)
        self.assertEqual(failed, {})

    def test_stage_two_confirms_against_yahoo_v8_chart_ohlcv(self):
        symbols = ["A.NS", "B.NS"]
        stage1 = {ticker: bars([100, 100, 100, 105, 106], 1200)
                  for ticker in symbols}
        responses = {}
        for ticker in symbols:
            payload = chart(ticker, stage1[ticker])
            record = payload["chart"]["result"][0]
            record["meta"].update({"exchangeTimezoneName": "Asia/Kolkata",
                                   "regularMarketPrice": 106.0})
            record["indicators"]["quote"][0]["open"] = [100, 100, 100, 105, 106]
            responses[ticker] = json.loads(json.dumps(payload))
        # Spark only has closes. The full chart reveals that A never broke its
        # actual opening-range high, while B did.
        responses["A.NS"]["chart"]["result"][0]["indicators"]["quote"][0]["high"][0] = 107
        confirmed = []
        def confirm(ticker):
            confirmed.append(ticker)
            return m.parse_chart(responses[ticker], ticker)
        hits, counts, failed = m.scan_orb(stage1, symbols, DAY,
                                          datetime(2026, 10, 28, 9, 40), 15,
                                          confirm=confirm)
        self.assertEqual(confirmed, symbols)
        self.assertEqual([hit["symbol"] for hit in hits], ["B.NS"])
        self.assertEqual(counts["confirmed"], 2)
        self.assertEqual(failed, {})

    def test_orb_command_uses_yahoo_v8_as_stage_two_fallback(self):
        series = bars([100, 100, 100, 105, 106], 1200)
        payload = chart("RELIANCE.NS", series)
        payload["chart"]["result"][0]["meta"]["exchangeTimezoneName"] = "Asia/Kolkata"
        payload["chart"]["result"][0]["indicators"]["quote"][0]["open"] = [100, 100, 100, 105, 106]
        original_parse_now = m.parse_now
        def fixed_now(value):
            return original_parse_now(value or "2026-10-28 09:40")
        class UnavailableManager:
            def fetch_candles(self, *_args, **_kwargs):
                raise m.ScanError("broker feed unavailable")
        output = io.StringIO()
        with patch.object(m, "parse_now", side_effect=fixed_now), \
                patch.object(m, "fetch_spark", return_value=({"RELIANCE.NS": series}, {})), \
                patch("india_trader.market_data_manager.MarketDataManager",
                      return_value=UnavailableManager()), \
                patch.object(m, "yahoo_get", return_value=json.dumps(payload)) as yahoo, \
                contextlib.redirect_stdout(output):
            code = m.main(["orb", "--symbols", "RELIANCE", "--now", "2026-10-28 09:40",
                           "--pause", "0", "--no-write", "--json"])
        self.assertEqual(code, 0)
        result = json.loads(output.getvalue())
        self.assertEqual(result["hits"][0]["symbol"], "RELIANCE.NS")
        self.assertEqual(result["hits"][0]["confirmation_source"],
                         "Yahoo Finance unofficial fallback")
        self.assertEqual(result["counts"]["confirmed"], 1)
        yahoo.assert_called_once()

    def test_incomplete_or_gap_does_not_confirm(self):
        s = bars([100, 100, 100, 105, 106])
        s["t"].pop(1)
        for key in ("c", "h", "l", "v"):
            s[key].pop(1)
        hits, counts, _ = m.scan_orb({"A.NS": s}, ["A.NS"], DAY,
                                     datetime(2026, 10, 28, 9, 40), 15)
        self.assertEqual(hits, [])
        self.assertEqual(counts["unusable"], 1)

    def test_zero_volume_blocks_confirmation(self):
        s = bars([100, 100, 100, 105, 106])
        s["v"][3] = 0
        hits, counts, failed = m.scan_orb({"A.NS": s}, ["A.NS"], DAY,
                                           datetime(2026, 10, 28, 9, 40), 15)
        self.assertEqual(hits, [])
        self.assertEqual(counts["zero_or_missing_volume"], 1)
        self.assertIn("A.NS", failed)

    def test_zero_confirmation_cap_checks_every_candidate(self):
        cutoff = datetime(2026, 10, 28, 9, 40)
        s = bars([100, 100, 100, 105, 106])
        stage1 = {"A.NS": s, "B.NS": s}
        called = []
        def confirm(ticker):
            called.append(ticker)
            return s
        hits, counts, _ = m.scan_orb(stage1, list(stage1), DAY, cutoff, 15,
                                     confirm=confirm, max_confirm=0)
        self.assertEqual(len(called), 2)
        self.assertEqual(len(hits), 2)
        self.assertEqual(counts["unconfirmed"], 0)

    def test_daily_meta_volume_must_match_completed_day(self):
        days = []
        cursor = date(2026, 10, 29)
        while len(days) < 30:
            if cursor.weekday() < 5:
                days.append(cursor)
            cursor -= timedelta(days=1)
        days.reverse()
        stamps = [int(datetime.combine(d, time(9, 15), tzinfo=IST).timestamp()) for d in days]
        data = {"RELIANCE.NS": {"t": stamps, "c": [100] * 29 + [110],
                                 "v": None, "meta": {"symbol": "RELIANCE.NS", "currency": "INR",
                                                    "regularMarketTime": stamps[-1],
                                                    "regularMarketVolume": 200000}}}
        after = m.scan_daily(data, ["RELIANCE.NS"], m.parse_now("2026-10-29 16:00"), 20, 100000)
        intraday = m.scan_daily(data, ["RELIANCE.NS"], m.parse_now("2026-10-29 12:00"), 20, 100000)
        self.assertEqual(after[1]["scanned"], 1)
        self.assertEqual(intraday[1]["scanned"], 0)

    def test_wrong_currency_or_symbol_rejected(self):
        s = bars([100, 100, 100, 105, 106])
        wrong = chart("A.NS", s)
        wrong["chart"]["result"][0]["meta"]["currency"] = "USD"
        with self.assertRaises(m.ScanError):
            m.parse_chart(wrong, "A.NS")
        wrong["chart"]["result"][0]["meta"] = {"symbol": "B.NS", "currency": "INR"}
        with self.assertRaises(m.ScanError):
            m.parse_chart(wrong, "A.NS")

    def test_offline_orb_writes_handoff(self):
        s = bars([100, 100, 100, 105, 106])
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "RELIANCE.NS.json"
            out = Path(tmp) / "watchlist.json"
            source.write_text(json.dumps(chart("RELIANCE.NS", s)), encoding="utf-8")
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                code = m.main(["orb", "--offline", str(source), "--symbols", "RELIANCE",
                               "--now", "2026-10-28 09:40", "--at", "09:40",
                               "--out", str(out), "--json"])
            self.assertEqual(code, 0)
            payload = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(payload["mode"], "orb")
            self.assertEqual(payload["hits"][0]["symbol"], "RELIANCE.NS")
            self.assertEqual(payload["as_of"], "2026-10-28 09:40 IST")
            self.assertEqual(payload["status"], "OK")
            self.assertEqual(payload["clock_mode"], "HISTORICAL_REPLAY")

    def test_offline_universe_exports_only_validated_nifty500(self):
        from tests.test_nifty500_upstox_only import csv_rows
        with tempfile.TemporaryDirectory() as tmp:
            csv_path = Path(tmp) / "ind_nifty500list.csv"
            out = Path(tmp) / "nifty500-universe.txt"
            csv_path.write_bytes(csv_rows())
            with patch.object(m, "load_nifty500_master",
                              side_effect=AssertionError("offline export must not touch live cache")), \
                 contextlib.redirect_stdout(io.StringIO()):
                code = m.main(["universe", "--offline", str(csv_path),
                               "--out", str(out), "--json"])
            self.assertEqual(code, 0)
            self.assertEqual(len(out.read_text(encoding="utf-8").splitlines()), 500)
            self.assertIn("STK0000.NS|", out.read_text(encoding="utf-8"))

    def test_bse_universe_filters_cash_equity_and_duplicate_hash_symbol(self):
        csv_text = ("FinInstrmId,TckrSymb,SctySrs,FinInstrmNm,ISIN,NewBrdLotQty,SctyTpFlg,Sts\n"
                    "500325,RELIANCE,A,Reliance Industries,INE002A01018,1,EQ,A\n"
                    "100325,RELIANCE#,A,Reliance Industries,INE002A01018,1,EQ,A\n"
                    "501479,SPRINGFORM,P,Springform,INE000A01011,50,EQ,A\n"
                    "500111,EXAMPLE,A,Example,INE001A01012,1,EQ,S\n")
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as archive:
            archive.writestr("SCRIP/BSE_EQ_SCRIP_29102026.csv", csv_text)
        rows, source_date = parse_bse_scrip_zip(buf.getvalue())
        self.assertEqual([r["ticker"] for r in rows], ["500325.BO"])
        self.assertEqual(source_date, "2026-10-29")


if __name__ == "__main__":
    unittest.main()
