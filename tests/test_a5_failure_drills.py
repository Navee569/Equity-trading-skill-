"""Mocked A5 failure drills: no broker orders, accounts, or model calls."""
from contextlib import closing
from datetime import timedelta
import json
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import urllib.error

from tests.nifty500_fixture import allow_synthetic_nifty500
from india_trader.provider_audit import read as read_provider_audit
from india_trader.ai_committee import AICommittee, load_config as ai_config
from india_trader.ai_provider import AIProviderError, CodexCLIAdapter
from india_trader.deployment import _record, connect
from india_trader.market_data_manager import (FeedUnavailable, MarketDataManager,
                                              provider_token_status)
from india_trader.market_streams import ReadOnlyStreamSupervisor
from india_trader.paper_accounting import reconcile
from india_trader.paper_lifecycle import PaperLifecycle, load_config as paper_config
from india_trader.stream_cache import StreamQuoteCache, fresh_quote
from tests.test_ai_committee import FakeAdapter, NOW as AI_NOW, signal as ai_signal
from tests.test_market_data_manager import NOW, TICKER, candles, env
from tests.test_market_streams import KEY
from tests.test_paper_lifecycle import (DAY, FakeManager as PaperManager, FakeSectors,
                                        decision, signal as paper_signal)


class FailureDrills(unittest.TestCase):
    def setUp(self):
        allow_synthetic_nifty500(self)
        self.folder = tempfile.TemporaryDirectory(prefix="a5-drill-", dir=Path.cwd())
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        # These lifecycle drills supply committee decisions, not direct replay data.
        self.paper_cfg = paper_config(Path("examples/paper_lifecycle_config.json"))
        self.paper_cfg["ai_debate_enabled"] = True

    def _paper(self, manager=None):
        engine = self.root / "engine.json"
        committee = self.root / "committee.json"
        engine.write_text(json.dumps({"day": DAY.date().isoformat(),
            "signals": [paper_signal()], "orders_possible": False}), encoding="utf-8")
        committee.write_text(json.dumps({"day": DAY.date().isoformat(),
            "decisions": [decision()], "last_run": {"status": "DECISIONS_RECORDED"},
            "orders_possible": False}), encoding="utf-8")
        path = self.root / "paper.json"
        return PaperLifecycle(dict(self.paper_cfg), path, manager or PaperManager(),
                              sector_resolver=FakeSectors()), path, engine, committee

    def test_provider_outage_uses_independent_fyers_fallback(self):
        unavailable = urllib.error.HTTPError("https://api.upstox.com", 503,
                                              "mock outage", None, None)
        with env(UPSTOX_ANALYTICS_TOKEN="mock-upstox-token",
                 FYERS_APP_ID="APP-100", FYERS_ACCESS_TOKEN="mock-fyers-token"), \
                patch("india_trader.intraday_sources.upstox_instrument",
                      return_value="INE002A01018"), \
                patch("india_trader.intraday_sources.upstox_bars",
                      side_effect=unavailable), \
                patch("india_trader.intraday_sources.fyers_bars",
                      return_value=candles()):
            result = MarketDataManager(None, NOW).fetch_candles(TICKER, "1d",
                allow_yahoo=False)
        self.assertEqual(result["provider"], "FYERS")
        self.assertEqual(result["attempts"][0]["reason"], "OUTAGE")

    def test_401_and_403_are_auth_failures_and_never_authorize_entry(self):
        for code in (401, 403):
            with self.subTest(code=code):
                audit = self.root / "trader/state/data-provider-events.jsonl"
                error = urllib.error.HTTPError("https://api.upstox.com", code,
                                               "mock auth failure", None, None)
                with env(UPSTOX_ANALYTICS_TOKEN="private-dummy-token"), \
                        patch("india_trader.intraday_sources.upstox_instrument",
                              return_value="INE002A01018"), \
                        patch("india_trader.intraday_sources.upstox_bars",
                              side_effect=error):
                    manager = MarketDataManager(audit, NOW)
                    with self.assertRaises(FeedUnavailable) as raised:
                        manager.fetch_candles(TICKER, "1d", require_entry_ready=True,
                                              allow_yahoo=False)
                    status = provider_token_status(self.root, NOW,
                                                   compose_dir=self.root / "missing")
                self.assertEqual(raised.exception.attempts[0]["reason"], "AUTH")
                self.assertEqual(status["upstox"]["auth_status"], "AUTH_FAILED")
                self.assertNotIn("private-dummy-token", json.dumps(read_provider_audit(audit).events))
                self.assertNotIn("private-dummy-token", json.dumps(status))

    def test_websocket_disconnect_clears_quote_before_fyers_handoff(self):
        cache = StreamQuoteCache(self.root / "stream.json", now=lambda: NOW)
        cache.reset([TICKER])
        supervisor = ReadOnlyStreamSupervisor([TICKER], cache.on_quote,
            cache.on_status, now=NOW, audit_path=self.root / "events.jsonl")
        supervisor._active_provider = "UPSTOX"
        supervisor._status("UPSTOX", "CONNECTED")
        supervisor._message("UPSTOX", {"feeds": {KEY: {"fullFeed": {"marketFF": {
            "ltpc": {"ltp": 123.4, "ltt": str(int(NOW.timestamp() * 1000))},
            "marketLevel": {"bidAskQuote": [{"bidP": 123.3, "askP": 123.5}]}}}}}},
            {KEY: TICKER})
        self.assertIsNotNone(fresh_quote(cache.path, TICKER, NOW, 30))
        supervisor._socket_closed("UPSTOX")
        self.assertIsNone(fresh_quote(cache.path, TICKER, NOW, 30))
        supervisor._active_provider = "FYERS"
        supervisor._status("FYERS", "CONNECTED")
        supervisor._message("FYERS", {"symbol": "NSE:RELIANCE-EQ", "ltp": 124,
            "last_traded_time": int(NOW.timestamp()),
            "bid_price": 123.9, "ask_price": 124.1},
            {"NSE:RELIANCE-EQ": TICKER})
        self.assertEqual(fresh_quote(cache.path, TICKER, NOW, 30)["provider"], "FYERS")

    def test_ai_timeout_and_invalid_json_leave_no_selection(self):
        engine = self.root / "engine.json"
        engine.write_text(json.dumps({"day": AI_NOW.date().isoformat(),
            "signals": [ai_signal()], "orders_possible": False}), encoding="utf-8")
        replay = lambda plan, now: {"mc": {"pool_sessions": 21, "p_stop": 0.25}}

        class InvalidJsonAdapter:
            def invoke(self, *_args):
                raise AIProviderError("AI_INVALID_JSON")

        for adapter in (FakeAdapter(fail="AI4"), InvalidJsonAdapter()):
            with self.subTest(adapter=type(adapter).__name__):
                path = self.root / "committee.json"
                path.unlink(missing_ok=True)
                committee = AICommittee(ai_config(), path, adapter, sleep=lambda _: None,
                                        time_machine_runner=replay)
                result = committee.review(engine, now=AI_NOW)
                self.assertEqual(result["status"], "AI_UNAVAILABLE_NO_SELECTION")
                self.assertEqual(result["decisions"], [])
                self.assertEqual(json.loads(path.read_text())["decisions"], [])

    def test_malformed_cli_json_is_rejected_before_committee_can_use_it(self):
        def fake_run(command, **_kwargs):
            if command[1:3] == ["login", "status"]:
                return subprocess.CompletedProcess(command, 0,
                                                   "Logged in using ChatGPT", "")
            output = Path(command[command.index("--output-last-message") + 1])
            output.write_text("{malformed JSON", encoding="utf-8")
            return subprocess.CompletedProcess(command, 0, "", "")

        adapter = CodexCLIAdapter(self.root, executable="codex.cmd", run=fake_run)
        spec = {"id": "AI4", "provider": "codex_cli", "model": None,
                "timeout_seconds": 30, "max_prompt_chars": 5000}
        with self.assertRaises(AIProviderError) as raised:
            adapter.invoke(spec, "mock paper prompt", {"type": "object"})
        self.assertEqual(raised.exception.category, "AI_INVALID_JSON")

    def test_restart_during_partial_order_does_not_duplicate_fill(self):
        manager = PaperManager(volume=20)
        paper, path, engine, committee = self._paper(manager)
        first = paper.cycle(DAY, engine, committee)
        self.assertEqual(first["fills"][0]["status"], "PARTIAL")
        restarted = PaperLifecycle(dict(self.paper_cfg), path, manager,
                                   sector_resolver=FakeSectors())
        self.assertEqual(restarted.cycle(DAY, engine, committee)["fills"], [])
        later = restarted.cycle(DAY + timedelta(minutes=1), engine, committee)
        self.assertEqual(later["fills"][0]["side"], "BUY")
        ledger = json.loads(path.read_text())
        self.assertEqual(len([o for o in ledger["orders"] if o["side"] == "BUY"]), 1)
        self.assertEqual(len([e for e in ledger["events"]
                              if e["kind"] == "SIMULATED_FILL"]), 2)
        self.assertEqual(reconcile(ledger)["status"], "BALANCED")

    def test_duplicate_worker_state_events_and_paper_decision_are_once_only(self):
        content = json.dumps({"orders_possible": False,
                              "signals": [{"id": "signal-1"}]}).encode()
        _record(self.root, "scanner", "MONITORING", 0, 1, content)
        _record(self.root, "scanner", "MONITORING", 0, 1, content)
        with closing(connect(self.root)) as db:
            count = db.execute("SELECT count(*) FROM orchestration_events "
                               "WHERE kind='SCANNER_SIGNAL'").fetchone()[0]
        self.assertEqual(count, 1)
        paper, path, engine, committee = self._paper()
        self.assertEqual(len(paper.cycle(DAY, engine, committee)["fills"]), 1)
        self.assertEqual(paper.cycle(DAY, engine, committee)["fills"], [])
        self.assertEqual(len(json.loads(path.read_text())["orders"]), 1)

    def test_wrong_candle_timestamp_rejects_entry(self):
        wrong = candles()
        wrong[-1]["timestamp"] = (NOW + timedelta(minutes=5)).isoformat()
        with env(UPSTOX_ANALYTICS_TOKEN="mock-upstox-token"), \
                patch("india_trader.intraday_sources.upstox_instrument",
                      return_value="INE002A01018"), \
                patch("india_trader.intraday_sources.upstox_bars", return_value=wrong):
            with self.assertRaises(FeedUnavailable) as raised:
                MarketDataManager(None, NOW).fetch_candles(TICKER, "1d",
                    require_entry_ready=True, allow_yahoo=False)
        self.assertEqual(raised.exception.attempts[0]["reason"], "INVALID_DATA")

    def test_database_interruption_rolls_back_then_retry_succeeds(self):
        content = json.dumps({"orders_possible": False,
                              "signals": [{"id": "signal-1"}]}).encode()
        with closing(connect(self.root)):
            pass
        with patch("india_trader.orchestrator.record_state_events",
                   side_effect=sqlite3.OperationalError("mock database interruption")):
            with self.assertRaises(sqlite3.OperationalError):
                _record(self.root, "scanner", "MONITORING", 0, 1, content)
        with closing(connect(self.root)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM worker_status").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM state_snapshots").fetchone()[0], 0)
        _record(self.root, "scanner", "MONITORING", 0, 1, content)
        with closing(connect(self.root)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM state_snapshots").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT count(*) FROM orchestration_events "
                                        "WHERE kind='SCANNER_SIGNAL'").fetchone()[0], 1)


if __name__ == "__main__":
    unittest.main()
