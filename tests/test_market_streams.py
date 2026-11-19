"""Offline read-only WebSocket normalization and failover tests."""
from datetime import datetime, timedelta
from pathlib import Path
import tempfile
import json
import unittest
from unittest.mock import patch

from india_trader.provider_audit import read as read_provider_audit
from india_trader.core import DataError, IST
from india_trader.market_streams import (ReadOnlyStreamSupervisor,
                                         parse_fyers_message, parse_upstox_message)

NOW = datetime(2026, 10, 28, 9, 40, tzinfo=IST)
KEY = "NSE_EQ|INE002A01018"


class MarketStreamTests(unittest.TestCase):
    def test_upstox_v3_tick_requires_subscribed_key_and_fresh_trade_time(self):
        payload = {"feeds": {KEY: {"ltpc": {"ltp": 123.4,
                   "ltt": str(int((NOW - timedelta(seconds=5)).timestamp() * 1000))}}}}
        rows = parse_upstox_message(payload, {KEY: "RELIANCE.NS"}, NOW)
        self.assertEqual(rows[0]["provider"], "UPSTOX")
        self.assertEqual(rows[0]["ticker"], "RELIANCE.NS")
        self.assertFalse(rows[0]["orders_possible"])
        with self.assertRaises(DataError):
            parse_upstox_message(payload, {"NSE_EQ|WRONG": "RELIANCE.NS"}, NOW)
        payload["feeds"][KEY]["ltpc"]["ltt"] = str(int((NOW - timedelta(minutes=2)).timestamp() * 1000))
        with self.assertRaises(DataError):
            parse_upstox_message(payload, {KEY: "RELIANCE.NS"}, NOW)

    def test_fyers_tick_rejects_wrong_symbol_and_timestamp(self):
        payload = {"symbol": "NSE:RELIANCE-EQ", "ltp": 123.4,
                   "last_traded_time": int((NOW - timedelta(seconds=5)).timestamp())}
        self.assertEqual(parse_fyers_message(payload, {"NSE:RELIANCE-EQ": "RELIANCE.NS"}, NOW)[0]
                         ["provider"], "FYERS")
        with self.assertRaises(DataError):
            parse_fyers_message(payload, {"NSE:TCS-EQ": "TCS.NS"}, NOW)
        payload["last_traded_time"] = int((NOW + timedelta(minutes=1)).timestamp())
        with self.assertRaises(DataError):
            parse_fyers_message(payload, {"NSE:RELIANCE-EQ": "RELIANCE.NS"}, NOW)

    def test_full_stream_depth_is_normalized_for_scanner_quote_gate(self):
        upstox = {"feeds": {KEY: {"fullFeed": {"marketFF": {
            "ltpc": {"ltp": 123.4, "ltt": str(int(NOW.timestamp() * 1000))},
            "marketLevel": {"bidAskQuote": [{"bidP": 123.3, "askP": 123.5}]}}}}}}
        quote = parse_upstox_message(upstox, {KEY: "RELIANCE.NS"}, NOW)[0]
        self.assertEqual((quote["bid"], quote["ask"]), (123.3, 123.5))
        fyers = {"symbol": "NSE:RELIANCE-EQ", "ltp": 123.4,
                 "last_traded_time": int(NOW.timestamp()), "bid_price": 123.3,
                 "ask_price": 123.5}
        quote = parse_fyers_message(fyers, {"NSE:RELIANCE-EQ": "RELIANCE.NS"}, NOW)[0]
        self.assertEqual((quote["bid"], quote["ask"]), (123.3, 123.5))

    def test_one_stale_upstox_symbol_does_not_clear_other_live_quotes(self):
        fresh = {"ltpc": {"ltp": 123.4,
                 "ltt": str(int((NOW - timedelta(seconds=2)).timestamp() * 1000))}}
        stale = {"ltpc": {"ltp": 55,
                 "ltt": str(int((NOW - timedelta(minutes=2)).timestamp() * 1000))}}
        other = "NSE_EQ|INE467B01029"
        payload = {"feeds": {KEY: fresh, other: stale}}
        rows = parse_upstox_message(payload, {KEY: "RELIANCE.NS", other: "TCS.NS"},
                                    NOW, ignore_invalid_quotes=True)
        self.assertEqual([row["ticker"] for row in rows], ["RELIANCE.NS"])
        quotes, statuses = [], []
        with tempfile.TemporaryDirectory() as folder:
            supervisor = ReadOnlyStreamSupervisor(["RELIANCE.NS", "TCS.NS"],
                                                  quotes.append, statuses.append,
                                                  now=NOW,
                                                  audit_path=Path(folder) / "events.jsonl")
            supervisor._active_provider = "UPSTOX"
            supervisor._message("UPSTOX", payload,
                                {KEY: "RELIANCE.NS", other: "TCS.NS"})
        self.assertEqual([row["ticker"] for row in quotes], ["RELIANCE.NS"])
        self.assertFalse(any(item["status"] == "INVALID_DATA" for item in statuses))

    def test_socket_forbidden_response_uses_auth_backoff(self):
        statuses = []
        with tempfile.TemporaryDirectory() as folder:
            supervisor = ReadOnlyStreamSupervisor(["RELIANCE.NS"], lambda _quote: None,
                                                  statuses.append, now=NOW,
                                                  audit_path=Path(folder) / "events.jsonl")
            supervisor._active_provider = "UPSTOX"
            supervisor._socket_error("UPSTOX", type("Forbidden", (), {"status_code": 403})())
            self.assertFalse(supervisor.manager.health.available("UPSTOX", NOW))
        self.assertEqual(statuses[-1]["reason"], "AUTH")

    def test_error_diagnostics_keep_codes_and_revoke_before_audit_failure(self):
        statuses = []
        with tempfile.TemporaryDirectory() as folder:
            supervisor = ReadOnlyStreamSupervisor(['RELIANCE.NS'], lambda _: None,
                statuses.append, now=NOW, audit_path=Path(folder) / 'events.jsonl')
            supervisor._active_provider = 'UPSTOX'
            supervisor._socket_error('UPSTOX', {'status': 403, 'code': 'UDAPI100003',
                'message': 'Bearer SECRET_TOKEN https://signed.invalid/token=SECRET_TOKEN'})
            self.assertEqual(statuses[-1]['http_status'], 403)
            self.assertEqual(statuses[-1]['provider_error_codes'], ['UDAPI100003'])
            self.assertNotIn('SECRET_TOKEN', json.dumps(read_provider_audit(Path(folder) / 'events.jsonl').events))
            with patch.object(supervisor.manager, '_audit', side_effect=PermissionError('unavailable')):
                with self.assertRaises(PermissionError):
                    supervisor._socket_error('UPSTOX', {'status': 401})
            self.assertEqual(statuses[-1]['status'], 'DISCONNECTED')
            self.assertEqual(statuses[-1]['http_status'], 401)
            self.assertTrue(supervisor._disconnected.is_set())

    def test_supervisor_switches_to_fyers_when_upstox_socket_unavailable(self):
        quotes, statuses = [], []
        with tempfile.TemporaryDirectory() as folder:
            supervisor = ReadOnlyStreamSupervisor(["RELIANCE.NS"], quotes.append,
                                                  statuses.append, now=NOW,
                                                  audit_path=Path(folder) / "events.jsonl",
                                                  retry_seconds=1,
                                                  credentials={"FYERS_APP_ID": "APP-1",
                                                               "FYERS_ACCESS_TOKEN": "offline-test"})
            class FakeSocket:
                def connect(self):
                    supervisor._message("FYERS", {"symbol": "NSE:RELIANCE-EQ", "ltp": 123.4,
                        "last_traded_time": int(NOW.timestamp())},
                        {"NSE:RELIANCE-EQ": "RELIANCE.NS"})
                    supervisor.stop()
                def disconnect(self):
                    pass
            with patch.object(supervisor, "_upstox_socket", side_effect=ImportError("missing SDK")), \
                    patch.object(supervisor, "_fyers_socket", return_value=FakeSocket()):
                supervisor.run()
            self.assertEqual(len(quotes), 1)
            self.assertEqual(quotes[0]["provider"], "FYERS")
            self.assertTrue(any(row["provider"] == "UPSTOX" and row["status"] == "UNAVAILABLE"
                                for row in statuses))
            self.assertIn("provider_selected", json.dumps(read_provider_audit(Path(folder) / "events.jsonl").events))


if __name__ == "__main__":
    unittest.main()
