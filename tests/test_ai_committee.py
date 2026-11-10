"""Offline Stage 4 committee contract tests. No model or broker calls."""
from copy import deepcopy
from contextlib import redirect_stdout
from datetime import datetime, timedelta
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

from tests.nifty500_fixture import allow_synthetic_nifty500
from india_trader.ai_committee import AICommittee, load_config, main
from india_trader.company_context import ContextCollector
from india_trader.core import IST
from india_trader import news_monitor


NOW = datetime(2026, 10, 28, 9, 41, tzinfo=IST)
SIGNAL_ID = "2026-10-28|RELIANCE.NS|orb|2026-10-28T09:35:00+05:30"


def signal(**overrides):
    result = {"id": SIGNAL_ID, "ticker": "RELIANCE.NS", "setup": "orb",
              "trigger_at": "2026-10-28T09:40:00+05:30",
              "recorded_at": "2026-10-28T09:41:00+05:30",
              "one_minute_last_bar": "2026-10-28T09:39:00+05:30",
              "one_minute_last_close": 103.0,
              "five_minute_last_close": 103.0,
              "opening_range_high": 100.6,
              "opening_range_low": 99.5,
              "quote_at": "2026-10-28T09:40:58+05:30", "quote_price": 103.0,
              "market_status_verified": True,
              "exchange": "NSE", "instrument_id": "NSE:RELIANCE-EQ",
              "instrument_id_type": "NSE_EQ_SYMBOL",
              "five_minute_bar_complete": True, "data_gaps": 0,
              "volume_quality": "POSITIVE", "source_5m": "UPSTOX",
              "source_1m": "FYERS", "quote_source": "UPSTOX",
              "metrics": {"day_volume": 15000, "turnover_inr": 1500000,
                          "range_pct": 2.0, "vwap": 102.0, "spread_pct": 0.2,
                          "ma20": None, "rsi14": None, "atr14": None},
              "status": "AWAITING_AI_REVIEW", "orders_possible": False}
    result.update(overrides)
    return result


class FakeAdapter:
    def __init__(self, outcome="SELECT", bad_judge=False, fail=None, invalid_first=False):
        self.outcome, self.bad_judge, self.fail = outcome, bad_judge, fail
        self.invalid_first = invalid_first
        self.calls = []

    def invoke(self, spec, prompt, schema, max_answer_chars):
        from india_trader.ai_provider import AIProviderError
        payload = json.loads(prompt.split("\n", 1)[1])
        self.calls.append((spec["id"], payload["phase"], payload["payload"]))
        if self.fail == spec["id"]:
            raise AIProviderError("AI_TIMEOUT")
        evidence = (payload["payload"]["evidence"] if payload["phase"] == "final_judgment"
                    else payload["payload"]["evidence"] if payload["phase"].startswith("debate")
                    else payload["payload"])
        candidates = evidence["candidates"]
        if spec["id"] == "AI4":
            answer = {"overall_reasoning": "Only the supplied market evidence was considered.",
                      "decisions": [{"candidate_id": c["candidate_id"],
                                     "outcome": self.outcome,
                                     "rank": 2 if self.bad_judge else
                                             i if self.outcome in ("SELECT", "MONITOR") else 0,
                                     "score": 60, "reasoning": "Bounded paper research assessment.",
                                     "evidence_ids": ["MARKET_" + c["candidate_id"]],
                                     "risk_concerns": ["No executable fill is established."],
                                     "entry_conditions": ["Check next completed bar"],
                                     "valid_for_seconds": 180} for i, c in enumerate(candidates, 1)]}
        else:
            answer = {"analyst_id": spec["id"], "phase": payload["phase"],
                      "assessments": [{"candidate_id": c["candidate_id"],
                                       "stance": "UNCERTAIN", "reasoning": "Evidence is limited.",
                                       "evidence_ids": ["MARKET_" + c["candidate_id"]],
                                       "risk_concerns": ["No verified news supplied."],
                                       "challenges": [], "confidence": 0.5}
                                      for c in candidates]}
            if self.invalid_first and len(self.calls) == 1:
                answer["assessments"][0]["evidence_ids"] = ["MADE_UP_EVIDENCE"]
        return {"answer": answer, "usage": {"input_tokens": 100,
                "output_tokens": 100, "source": "LOCAL_ESTIMATE"}}


class CommitteeTests(unittest.TestCase):
    def test_running_worker_pauses_when_debate_is_disabled(self):
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as folder, \
                patch("india_trader.paper_lifecycle.load_config",
                      return_value={"ai_debate_enabled": False}), \
                patch("india_trader.ai_committee.AICommittee.review") as review, \
                redirect_stdout(io.StringIO()):
            state = Path(folder) / "committee.json"
            code = main(["run", "--max-cycles", "1", "--state", str(state),
                         "--config", "examples/ai_committee_config.json"])
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(state.read_text())["last_run"]["status"], "DISABLED")
            review.assert_not_called()

    def setUp(self):
        allow_synthetic_nifty500(self)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.engine_path = root / "market-engine.json"
        self.state_path = root / "committee.json"
        self.config = load_config(Path("examples/ai_committee_config.json"))
        self._write_engine([signal()])

    def _write_engine(self, signals):
        self.engine_path.write_text(json.dumps({"day": NOW.date().isoformat(),
                                               "signals": signals,
                                               "orders_possible": False}), encoding="utf-8")

    def _committee(self, adapter=None, config=None):
        return AICommittee(config or self.config, self.state_path,
                           adapter or FakeAdapter(), sleep=lambda _: None,
                           time_machine_runner=self._replay)

    @staticmethod
    def _replay(plan, now):
        return {"source": "fixture", "mc": {"pool_sessions": 21,
                "p_stop": 0.25, "p_stop_gap": 0.01}}

    def test_single_analyst_then_independent_ai4_no_artificial_debate(self):
        adapter = FakeAdapter()
        committee = self._committee(adapter)
        result = committee.review(self.engine_path, now=NOW)
        self.assertEqual(result["status"], "DECISIONS_RECORDED")
        self.assertEqual([(id_, phase) for id_, phase, _ in adapter.calls],
                         [("AI1", "independent"), ("AI4", "final_judgment")])
        self.assertEqual(result["debate_rounds"], 0)
        decision = result["decisions"][0]
        self.assertEqual(decision["outcome"], "SELECT")
        self.assertEqual(decision["instrument_id"], "NSE:RELIANCE-EQ")
        self.assertEqual(decision["rank"], 1)
        self.assertFalse(decision["orders_possible"])
        self.assertEqual(decision["time_machine"]["status"], "PASS")
        self.assertEqual(decision["time_machine"]["pool_sessions"], 21)
        self.assertEqual(decision["exit_plan"]["stop"], 100.05)
        self.assertIn("Independent paper capital and risk review before any simulated order",
                      decision["entry_conditions"])
        self.assertEqual(decision["valid_until"], "2026-10-28T09:44:00+05:30")
        again = self._committee(FakeAdapter()).review(self.engine_path, now=NOW)
        self.assertEqual(again["status"], "NO_ELIGIBLE_CANDIDATES")

    def test_replay_blocks_selection_when_unavailable_short_or_stop_heavy(self):
        for replay in (lambda plan, now: (_ for _ in ()).throw(OSError("offline")),
                       lambda plan, now: {"source": "fixture", "mc": {"pool_sessions": 19,
                              "p_stop": 0.2}},
                       lambda plan, now: {"source": "fixture", "mc": {"pool_sessions": 21,
                              "p_stop": 0.9}}):
            with self.subTest(replay=replay):
                self.state_path.unlink(missing_ok=True)
                committee = AICommittee(self.config, self.state_path, FakeAdapter(),
                                        sleep=lambda _: None, time_machine_runner=replay)
                result = committee.review(self.engine_path, now=NOW)
                self.assertEqual(result["decisions"][0]["outcome"], "SELECT")
                self.assertEqual(result["decisions"][0]["time_machine"]["status"], "BLOCK")

    def test_replay_cache_reuses_same_symbol_plan_for_day(self):
        calls = []
        def replay(plan, now):
            calls.append(plan["ticker"])
            return self._replay(plan, now)
        from india_trader.ai_committee import _blank_state, _signal
        committee = AICommittee(self.config, self.state_path, FakeAdapter(),
                                sleep=lambda _: None, time_machine_runner=replay)
        state = _blank_state(NOW.date().isoformat())
        candidate = _signal(signal(), NOW, 300)
        committee._replay_gate(candidate, state, NOW)
        committee._replay_gate(candidate, state, NOW)
        self.assertEqual(calls, ["RELIANCE.NS"])

    def test_two_analysts_receive_same_evidence_then_debate_and_judge(self):
        config = deepcopy(self.config)
        config["analysts"][1]["enabled"] = True
        adapter = FakeAdapter()
        result = self._committee(adapter, config).review(self.engine_path, now=NOW)
        self.assertEqual(result["debate_rounds"], 1)
        self.assertEqual([(id_, phase) for id_, phase, _ in adapter.calls],
                         [("AI1", "independent"), ("AI2", "independent"),
                          ("AI1", "debate_1"), ("AI2", "debate_1"),
                          ("AI4", "final_judgment")])
        self.assertEqual(adapter.calls[0][2], adapter.calls[1][2])
        self.assertEqual(len(result["decisions"][0]["debate"]), 2)

    def test_automatic_company_context_reaches_every_agent_and_is_saved(self):
        class Collector:
            def collect(self, tickers, now):
                assert tickers == {"RELIANCE.NS"}
                return {"items": [{"evidence_id": "AUTO_FILING_1", "ticker": "RELIANCE.NS",
                                   "kind": "EARNINGS", "observed_at": now.isoformat(),
                                   "source_url": "https://nsearchives.nseindia.com/corporate/xbrl/RESULT.xml",
                                   "summary": "Filed revenue 120 INR.",
                                   "verification": "NSE_XBRL_FACTS_VALIDATED"}],
                        "sources": {"earnings:RELIANCE.NS": "OK"}}
        config = deepcopy(self.config)
        config["analysts"][1]["enabled"] = True
        adapter = FakeAdapter()
        committee = AICommittee(config, self.state_path, adapter, sleep=lambda _: None,
                                context_collector=Collector(), time_machine_runner=self._replay)
        result = committee.review(self.engine_path, now=NOW)
        self.assertEqual(result["status"], "DECISIONS_RECORDED")
        self.assertTrue(all(call[2]["context"][0]["verification"] ==
                            "NSE_XBRL_FACTS_VALIDATED" for call in adapter.calls[:2]))
        self.assertEqual(result["decisions"][0]["company_context"][0]["evidence_id"],
                         "AUTO_FILING_1")
        self.assertEqual(result["decisions"][0]["context_sources"]["earnings:RELIANCE.NS"], "OK")
        saved = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertEqual(saved["decisions"][0]["company_context"][0]["kind"], "EARNINGS")

    def test_news_failure_empty_feed_and_dated_links_reach_ai_as_evidence(self):
        class NoEarnings:
            def index(self, symbol, kind):
                return []
            def announcements(self, symbol):
                return []
        class NoInsiders:
            def index(self, archive, symbol):
                return []
        class NoIndex:
            def indices(self):
                return []
            def memberships(self, symbol):
                return []
        class NewsFetcher:
            def __init__(self, mode):
                self.mode = mode
            def get(self, url, name):
                if self.mode == "failed":
                    raise news_monitor.NewsError("source unavailable")
                if self.mode == "valid" and name == "yahoo-RELIANCE.NS.xml":
                    return (b"<rss><channel><item><title>Reliance Industries India update</title>"
                            b"<pubDate>Wed, 28 Oct 2026 09:40:00 +0530</pubDate>"
                            b"<link>https://finance.yahoo.com/news/dated-story</link>"
                            b"</item><item><title>Reliance Industries without link</title>"
                            b"<pubDate>Wed, 28 Oct 2026 09:40:00 +0530</pubDate>"
                            b"</item></channel></rss>")
                return b"<rss><channel></channel></rss>"

        original_collect = news_monitor.collect
        for mode in ("failed", "empty", "valid"):
            with self.subTest(mode=mode):
                self.state_path.unlink(missing_ok=True)
                root = self.state_path.parent / mode
                root.mkdir()
                collector = ContextCollector(root, NewsFetcher(mode), NoEarnings,
                                             NoInsiders, NoIndex())
                adapter = FakeAdapter()
                committee = AICommittee(self.config, self.state_path, adapter,
                                        sleep=lambda _: None, context_collector=collector,
                                        time_machine_runner=self._replay)
                with patch("india_trader.company_context.news.collect",
                           wraps=original_collect) as collect_call:
                    result = committee.review(self.engine_path, now=NOW)
                self.assertEqual(collect_call.call_count, 1)
                self.assertEqual(result["status"], "DECISIONS_RECORDED")
                self.assertEqual(result["decisions"][0]["outcome"], "SELECT")
                evidence = adapter.calls[0][2]
                self.assertEqual(evidence, adapter.calls[-1][2]["evidence"])
                sources = evidence["context_sources"]
                if mode == "failed":
                    self.assertEqual(sources["headlines:RELIANCE.NS"], "UNAVAILABLE")
                    self.assertEqual(sources["market_news"], "UNAVAILABLE")
                    self.assertEqual(evidence["context"], [])
                elif mode == "empty":
                    self.assertEqual(sources["headlines:RELIANCE.NS"], "NO_RECENT_ITEMS")
                    self.assertEqual(sources["market_news"], "NO_RECENT_ITEMS")
                    self.assertEqual(evidence["context"], [])
                else:
                    self.assertEqual(sources["headlines:RELIANCE.NS"], "OK")
                    self.assertEqual(len(evidence["context"]), 1)
                    for item in evidence["context"]:
                        self.assertIsNotNone(datetime.fromisoformat(item["observed_at"]).tzinfo)
                        self.assertEqual(urlsplit(item["source_url"]).scheme, "https")
                        self.assertTrue(urlsplit(item["source_url"]).hostname)
                        self.assertEqual(item["verification"],
                                         "SYNDICATED_HEADLINE_UNVERIFIED")
                    self.assertEqual(result["decisions"][0]["company_context"],
                                     evidence["context"])

    def test_maximum_candidate_context_stays_within_model_prompt_limit(self):
        tickers = ["RELIANCE", "TCS", "INFY", "HDFCBANK", "SBIN"]
        self._write_engine([signal(id=f"2026-10-28|{ticker}.NS|orb|2026-10-28T09:35:00+05:30",
                                   ticker=f"{ticker}.NS", instrument_id=f"NSE:{ticker}-EQ")
                            for ticker in tickers])
        config = deepcopy(self.config)
        config["max_candidates_per_cycle"] = 5
        class FullCollector:
            def collect(self, symbols, now):
                return {"items": [{"evidence_id": f"AUTO_{ticker}_{n}", "ticker": ticker,
                                   "kind": "NEWS", "observed_at": now.isoformat(),
                                   "source_url": "https://news.google.com/example",
                                   "summary": "A" * 300,
                                   "verification": "SYNDICATED_HEADLINE_UNVERIFIED"}
                                  for ticker in sorted(symbols) for n in range(4)],
                        "sources": {"market_news": "OK"}}
        adapter = FakeAdapter()
        result = AICommittee(config, self.state_path, adapter, sleep=lambda _: None,
                             context_collector=FullCollector(),
                             time_machine_runner=self._replay).review(self.engine_path, now=NOW)
        self.assertEqual(result["status"], "DECISIONS_RECORDED")
        self.assertEqual(len(result["decisions"]), 5)

    def test_three_analysts_and_two_bounded_debate_rounds(self):
        config = deepcopy(self.config)
        config["analysts"][1]["enabled"] = True
        config["analysts"][2]["enabled"] = True
        config["max_debate_rounds"] = 2
        adapter = FakeAdapter()
        result = self._committee(adapter, config).review(self.engine_path, now=NOW)
        self.assertEqual(result["status"], "DECISIONS_RECORDED")
        self.assertEqual(result["analyst_count"], 3)
        self.assertEqual(result["debate_rounds"], 2)
        self.assertEqual(len(adapter.calls), 10)
        self.assertEqual(adapter.calls[-1][0], "AI4")

    def test_judge_ranks_multiple_candidates(self):
        second = signal(id="2026-10-28|TCS.NS|orb|2026-10-28T09:35:00+05:30",
                        ticker="TCS.NS", instrument_id="NSE:TCS-EQ")
        self._write_engine([signal(), second])
        result = self._committee().review(self.engine_path, now=NOW)
        self.assertEqual(result["status"], "DECISIONS_RECORDED")
        self.assertEqual([d["rank"] for d in result["decisions"]], [1, 2])
        self.assertEqual({d["ticker"] for d in result["decisions"]},
                         {"RELIANCE.NS", "TCS.NS"})

    def test_judge_can_reject_every_candidate(self):
        result = self._committee(FakeAdapter(outcome="NO_TRADE")).review(
            self.engine_path, now=NOW)
        self.assertEqual(result["decisions"][0]["outcome"], "NO_TRADE")
        self.assertEqual(result["decisions"][0]["rank"], 0)

    def test_processed_id_remains_once_only_after_decision_archive_rolls_off(self):
        first = self._committee().review(self.engine_path, now=NOW)
        self.assertEqual(first["status"], "DECISIONS_RECORDED")
        saved = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertEqual(saved["processed_ids"], [SIGNAL_ID])
        saved["decisions"] = []
        self.state_path.write_text(json.dumps(saved), encoding="utf-8")
        adapter = FakeAdapter()
        second = self._committee(adapter).review(self.engine_path, now=NOW)
        self.assertEqual(second["status"], "NO_ELIGIBLE_CANDIDATES")
        self.assertEqual(adapter.calls, [])

    def test_invalid_judge_or_unavailable_model_blocks_selection(self):
        for adapter in (FakeAdapter(bad_judge=True), FakeAdapter(fail="AI4")):
            with self.subTest(adapter=adapter):
                self.state_path.unlink(missing_ok=True)
                result = self._committee(adapter).review(self.engine_path, now=NOW)
                self.assertEqual(result["status"], "AI_UNAVAILABLE_NO_SELECTION")
                self.assertEqual(result["decisions"], [])
                saved = json.loads(self.state_path.read_text(encoding="utf-8"))
                self.assertEqual(saved["decisions"], [])

    def test_invalid_analyst_evidence_is_retried_only_within_limit(self):
        config = deepcopy(self.config)
        config["analysts"][0]["max_retries"] = 1
        adapter = FakeAdapter(invalid_first=True)
        result = self._committee(adapter, config).review(self.engine_path, now=NOW)
        self.assertEqual(result["status"], "DECISIONS_RECORDED")
        self.assertEqual(len(adapter.calls), 3)

    def test_stale_or_nonbroker_signal_never_reaches_ai(self):
        for bad in (signal(source_1m="YAHOO"),
                    signal(instrument_id="NSE:OTHER-EQ"),
                    signal(data_gaps=1), signal(metrics={"spread_pct": None}),
                    signal(quote_price=110.0),
                    signal(one_minute_last_close=99.0),
                    signal(trigger_at="2026-10-28T09:30:00+05:30")):
            with self.subTest(bad=bad.get("id")):
                self.state_path.unlink(missing_ok=True)
                self._write_engine([bad])
                adapter = FakeAdapter()
                result = self._committee(adapter).review(self.engine_path, now=NOW)
                self.assertEqual(result["status"], "NO_ELIGIBLE_CANDIDATES")
                self.assertEqual(adapter.calls, [])

    def test_closed_session_and_missing_engine_do_not_call_model(self):
        adapter = FakeAdapter()
        committee = self._committee(adapter)
        late = signal(id="2026-10-28|RELIANCE.NS|orb|2026-10-28T15:05:00+05:30",
                      trigger_at="2026-10-28T15:10:00+05:30",
                      recorded_at="2026-10-28T15:10:30+05:30",
                      one_minute_last_bar="2026-10-28T15:09:00+05:30",
                      quote_at="2026-10-28T15:10:29+05:30")
        self._write_engine([late])
        result = committee.review(self.engine_path, now=NOW.replace(hour=15, minute=11))
        self.assertEqual(result["status"], "SESSION_CLOSED_NO_SELECTION")
        self.assertEqual(adapter.calls, [])
        self.engine_path.unlink()
        result = committee.review(self.engine_path, now=NOW)
        self.assertEqual(result["status"], "WAIT_ENGINE")

    def test_usage_budget_blocks_judge_and_records_no_selection(self):
        config = deepcopy(self.config)
        config["analysts"][1]["enabled"] = True
        config["max_calls_per_day"] = 2
        adapter = FakeAdapter()
        result = self._committee(adapter, config).review(self.engine_path, now=NOW)
        self.assertEqual(result["status"], "AI_UNAVAILABLE_NO_SELECTION")
        self.assertEqual(result["reason"], "AI_USAGE_BUDGET")
        self.assertEqual(len(adapter.calls), 2)

    def test_check_validates_without_model_call(self):
        adapter = FakeAdapter()
        result = self._committee(adapter).review(self.engine_path, now=NOW, execute=False)
        self.assertEqual(result["status"], "INPUT_VALIDATED_NO_MODEL_CALL")
        self.assertEqual(adapter.calls, [])


if __name__ == "__main__":
    unittest.main()
