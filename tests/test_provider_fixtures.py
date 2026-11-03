"""B3 capture of real adapter response shapes without credentials or network."""
from datetime import date, datetime, timedelta
import io
import json
from pathlib import Path
import tempfile
from unittest import TestCase
from unittest.mock import patch
import urllib.parse
import urllib.request

from india_trader.core import DataError, IST
from india_trader.provider_fixtures import (_capture_http, _endpoint, _sanitize,
                                            _write_fixture, record, verify)


TICKER = "RELIANCE.NS"
SESSION = date(2026, 10, 29)
NOW = datetime(2026, 11, 2, 21, 0, tzinfo=IST)
SECRET = "PRIVATE-UPSTOX-TOKEN-FOR-TEST"
ISIN = "INE002A01018"


def rows(interval):
    start = datetime(2026, 10, 29, 9, 15, tzinfo=IST)
    return [[(start + timedelta(minutes=i * interval)).isoformat(),
             100, 101, 99, 100.5, 1000] for i in range(360 // interval)]


def responses():
    quote = {"status": "success", "data": {"NSE_EQ:RELIANCE": {
        "instrument_token": "NSE_EQ|" + ISIN, "last_price": 100.5,
        "prev_close_price": 99.5,
        "last_trade_time": str(int(NOW.timestamp() * 1000)),
        "depth": {"buy": [{"price": 100.4}], "sell": [{"price": 100.6}]},
        "access_token": SECRET, "account_id": "private-account"}},
        "authorization": SECRET}
    candle_1m = {"status": "success", "data": {"candles": rows(1)},
                 "refresh_token": SECRET}
    candle_5m = {"status": "success", "data": {"candles": rows(5)}}
    stamps = [int(datetime.fromisoformat(row[0]).timestamp()) for row in rows(5)]
    yahoo = {"chart": {"result": [{"meta": {"symbol": TICKER,
        "currency": "INR", "account": SECRET}, "timestamp": stamps,
        "indicators": {"quote": [{"open": [100] * 72, "high": [101] * 72,
            "low": [99] * 72, "close": [100.5] * 72,
            "volume": [1000] * 72}]}}], "error": None}, "token": SECRET}
    return quote, candle_1m, candle_5m, yahoo


class ProviderFixtureTests(TestCase):
    def test_only_read_only_market_data_endpoints_are_captured(self):
        self.assertEqual(_endpoint(urllib.request.Request(
            "https://api.upstox.com/v3/historical-candle/intraday/NSE_EQ%7CIN0000000000/minutes/5")),
            ("UPSTOX", "5m"))
        self.assertEqual(_endpoint(urllib.request.Request(
            "https://api-t1.fyers.in/data/history?resolution=1")), ("FYERS", "1m"))
        self.assertIsNone(_endpoint(urllib.request.Request(
            "https://api.upstox.com/v2/order/place")))
        with patch("urllib.request.urlopen") as network:
            with _capture_http():
                for request in (
                    urllib.request.Request("https://api.upstox.com/v2/order/place"),
                    urllib.request.Request("https://api.upstox.com/v3/market-quote/quotes",
                                           method="POST"),
                ):
                    with self.assertRaises(DataError):
                        urllib.request.urlopen(request)
            network.assert_not_called()

    def test_allowlist_removes_unknown_private_fields(self):
        quote, one, _, yahoo = responses()
        for provider, kind, doc, isin in (("UPSTOX", "quote", quote, ISIN),
                                          ("UPSTOX", "1m", one, ISIN),
                                          ("YAHOO", "5m", yahoo, None)):
            clean = _sanitize(provider, kind, json.dumps(doc).encode(), TICKER, isin)
            self.assertNotIn(SECRET, json.dumps(clean))
            self.assertNotIn("account_id", json.dumps(clean))
            self.assertNotIn("authorization", json.dumps(clean))

    def test_write_refuses_known_token_and_leaves_no_file(self):
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as folder:
            path = Path(folder) / "trader/state/provider-fixtures/test.json"
            with self.assertRaises(DataError):
                _write_fixture(path, {"payload": {"bad": SECRET}}, [SECRET], Path(folder))
            self.assertFalse(path.exists())

    def test_recorded_files_replay_offline_and_exclude_token(self):
        quote, one, five, yahoo = responses()
        def fake_open(request, *_args, **_kwargs):
            url = request.full_url
            if "/market-quote/quotes" in url:
                doc = quote
            elif "api.upstox.com" in url and "/minutes/1/" in url:
                doc = one
            elif "api.upstox.com" in url and "/minutes/5/" in url:
                doc = five
            elif "finance.yahoo.com" in url:
                doc = yahoo
            else:
                raise AssertionError("unexpected request")
            return io.BytesIO(json.dumps(doc).encode())
        statuses = {"upstox": {"eligible_for_probe": True},
                    "fyers": {"eligible_for_probe": False}}
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as folder, \
                patch("india_trader.provider_fixtures.credential_status", return_value=statuses), \
                patch("india_trader.provider_fixtures.get_credential",
                      side_effect=lambda name, **_: SECRET if name == "UPSTOX_ANALYTICS_TOKEN" else ""), \
                patch("india_trader.intraday_sources.upstox_instrument", return_value=ISIN), \
                patch("urllib.request.urlopen", side_effect=fake_open):
            result = record(Path(folder), TICKER, SESSION, NOW)
            self.assertEqual(result["upstox_quote.json"]["status"], "PASS")
            self.assertEqual(result["upstox_1m.json"]["status"], "PASS")
            self.assertEqual(result["upstox_5m.json"]["status"], "PASS")
            self.assertEqual(result["yahoo_5m.json"]["status"], "PASS")
            self.assertEqual(result["fyers_5m.json"]["status"], "NOT_RUN")
            directory = Path(folder) / "trader/state/provider-fixtures" / str(SESSION) / "RELIANCE_NS"
            for path in directory.glob("*.json"):
                raw = path.read_text(encoding="utf-8")
                self.assertNotIn(SECRET, raw)
                self.assertNotIn("authorization", raw.lower())
                self.assertNotIn("account_id", raw)
                self.assertNotIn("https://", raw)
            with patch("urllib.request.urlopen", side_effect=AssertionError("network used")):
                checked = verify(Path(folder), TICKER, SESSION, NOW)
            self.assertEqual(checked["upstox_1m.json"]["status"], "PASS")
            self.assertEqual(checked["yahoo_5m.json"]["status"], "PASS")

    def test_fyers_fixture_shapes_record_and_replay_without_account(self):
        yahoo = responses()[3]
        fyers_quote = {"s": "ok", "d": [{"n": "NSE:RELIANCE-EQ", "v": {
            "lp": 100.5, "prev_close_price": 99.5, "tt": int(NOW.timestamp()),
            "bid": 100.4, "ask": 100.6, "access_token": SECRET}}]}
        fyers_bars = {interval: {"s": "ok", "candles": [
            [int(datetime.fromisoformat(row[0]).timestamp()), *row[1:]]
            for row in rows(interval)]} for interval in (1, 5)}
        def fake_open(request, *_args, **_kwargs):
            url = request.full_url
            if "/data/quotes" in url:
                doc = fyers_quote
            elif "/data/history" in url:
                resolution = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)["resolution"][0]
                doc = fyers_bars[int(resolution)]
            elif "finance.yahoo.com" in url:
                doc = yahoo
            else:
                raise AssertionError("unexpected request")
            return io.BytesIO(json.dumps(doc).encode())
        statuses = {"upstox": {"eligible_for_probe": False},
                    "fyers": {"eligible_for_probe": True}}
        def credential(name, **_):
            return {"FYERS_APP_ID": "TEST-100", "FYERS_ACCESS_TOKEN": SECRET}.get(name, "")
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as folder, \
                patch("india_trader.provider_fixtures.credential_status", return_value=statuses), \
                patch("india_trader.provider_fixtures.get_credential", side_effect=credential), \
                patch("urllib.request.urlopen", side_effect=fake_open):
            result = record(Path(folder), TICKER, SESSION, NOW)
            for name in ("fyers_quote.json", "fyers_1m.json", "fyers_5m.json"):
                self.assertEqual(result[name]["status"], "PASS", result[name])
                self.assertNotIn(SECRET, Path(result[name]["path"]).read_text())
            with patch("urllib.request.urlopen", side_effect=AssertionError("network used")):
                checked = verify(Path(folder), TICKER, SESSION, NOW)
            self.assertEqual(checked["fyers_5m.json"]["status"], "PASS")
