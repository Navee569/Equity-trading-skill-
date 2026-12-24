"""One offline autonomous paper cycle with runtime calls across the adapted skills."""
from tests.nifty500_fixture import allow_synthetic_nifty500
from datetime import timedelta
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from india_trader import market_scanner, entry_timer, ai_committee, paper_lifecycle
from india_trader import push_notifications
from india_trader.company_context import ContextCollector
from india_trader.market_engine import ContinuousMarketEngine
from india_trader import market_engine
from india_trader.auto_paper_broker import LocalPaperBroker
from tests.test_market_engine import NOW, FakeManager as EngineManager, _series
from tests.test_ai_committee import FakeAdapter
from tests.test_paper_lifecycle import DAY, FakeManager as PaperManager, FakeSectors
from tests.test_company_context import (NewsFixture, EarningsFixture, InsiderFixture,
                                        IndexFixture)


class RuntimeTraceTests(unittest.TestCase):
    def setUp(self):
        allow_synthetic_nifty500(self)

    def test_full_paper_cycle_calls_original_skill_implementations(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            state = root / "trader/state"
            state.mkdir(parents=True)
            (root / "examples").mkdir()
            shutil.copyfile("examples/paper_lifecycle_config.json",
                            root / "examples/paper_lifecycle_config.json")
            (root / "trader/universe.txt").write_text(
                "RELIANCE.NS|Reliance Industries Limited|INE002A01018\n", encoding="utf-8")
            engine_path = state / "market-engine.json"
            committee_path = state / "ai-committee.json"
            paper_path = state / "paper-lifecycle.json"
            engine = ContinuousMarketEngine(["RELIANCE.NS"], engine_path, EngineManager(),
                                            lambda batch, now: ({batch[0]: _series()}, {}))
            context = ContextCollector(root, NewsFixture(), EarningsFixture,
                                       InsiderFixture, IndexFixture())
            replays = []
            def replay(plan, now):
                replays.append(plan["ticker"])
                return {"source": "mocked 21 sessions",
                        "mc": {"pool_sessions": 21, "p_stop": 0.25,
                               "p_stop_gap": 0.01}}
            committee = ai_committee.AICommittee(ai_committee.load_config(Path("examples/ai_committee_config.json")), committee_path,
                FakeAdapter(), sleep=lambda _: None, context_collector=context,
                time_machine_runner=replay)

            class AlignedManager(PaperManager):
                def fetch_candles(self, ticker, range_, interval, require_entry_ready, allow_yahoo):
                    result = super().fetch_candles(ticker, range_, interval,
                                                   require_entry_ready, allow_yahoo)
                    if interval == 5:
                        for bar in result["bars"][:3]:
                            bar["high"], bar["low"] = 100.6, 99.8
                    return result

            manager = AlignedManager()
            entry_at = DAY.replace(minute=42, second=0)
            # This trace exercises the committee-reviewed lifecycle explicitly.
            paper_cfg = paper_lifecycle.load_config(Path("examples/paper_lifecycle_config.json"))
            paper_cfg["ai_debate_enabled"] = True
            paper = paper_lifecycle.PaperLifecycle(paper_cfg, paper_path,
                                                   manager, sector_resolver=FakeSectors())
            real_submit = LocalPaperBroker.submit
            real_fill = LocalPaperBroker.fill
            submitted = []
            filled = []
            def record_submit(broker, order, now):
                submitted.append(order["side"])
                return real_submit(broker, order, now)
            def record_fill(broker, order, now, quote, volume, bar_start):
                filled.append(order["side"])
                return real_fill(broker, order, now, quote, volume, bar_start)
            with patch.object(market_scanner, "orb_candidate", wraps=market_scanner.orb_candidate) as scanner, \
                 patch.object(market_engine, "evaluate_entry", wraps=entry_timer.evaluate) as timer, \
                 patch.object(context, "_news", wraps=context._news) as news, \
                 patch.object(context, "_earnings", wraps=context._earnings) as earnings, \
                 patch.object(context, "_insiders", wraps=context._insiders) as insiders, \
                 patch.object(ai_committee, "calculate_exit_plan",
                              wraps=ai_committee.calculate_exit_plan) as planner, \
                 patch.object(paper_lifecycle, "size_trade",
                              wraps=paper_lifecycle.size_trade) as budget, \
                 patch.object(paper_lifecycle, "risk_review",
                              wraps=paper_lifecycle.risk_review) as risk, \
                 patch.object(LocalPaperBroker, "submit", autospec=True,
                              side_effect=record_submit) as submit, \
                 patch.object(LocalPaperBroker, "fill", autospec=True,
                              side_effect=record_fill) as fill:
                scanned = engine.cycle(NOW)
                selected = committee.review(engine_path, now=NOW)
                bought = paper.cycle(entry_at, engine_path, committee_path)
                manager.price = 99
                sold = paper.cycle(entry_at + timedelta(minutes=1), engine_path, committee_path)
            self.assertEqual(len(scanned["detailed"]["new_signals"]), 1)
            self.assertEqual(selected["decisions"][0]["time_machine"]["status"], "PASS")
            self.assertEqual(len(bought["fills"]), 1, (selected, bought))
            self.assertEqual(len(sold["fills"]), 1)
            self.assertGreaterEqual(scanner.call_count, 1)
            self.assertGreaterEqual(timer.call_count, 1)
            self.assertEqual((news.call_count, earnings.call_count, insiders.call_count),
                             (1, 1, 1))
            self.assertGreaterEqual(planner.call_count, 1)
            self.assertEqual(replays, ["RELIANCE.NS"])
            self.assertEqual(budget.call_count, 1)
            self.assertGreaterEqual(risk.call_count, 2)
            self.assertEqual(submit.call_count, 2)
            self.assertEqual(fill.call_count, 2)
            self.assertEqual(submitted, ["BUY", "SELL"])
            events = push_notifications.collect_events(root, entry_at + timedelta(minutes=1))
            self.assertEqual(len([row for row in events
                                  if row["title"] == "Paper fill recorded"]), 2)
            self.assertEqual(json.loads(paper_path.read_text())["positions"], [])
            print("A2_RUNTIME_TRACE " + json.dumps({
                "scanner": scanner.call_count, "entry_timer": timer.call_count,
                "news": news.call_count, "earnings": earnings.call_count,
                "insiders": insiders.call_count, "exit_planner": planner.call_count,
                "time_machine": len(replays), "budget": budget.call_count,
                "risk": risk.call_count, "broker_submit": submit.call_count,
                "broker_fill": fill.call_count,
                "push_fill_events": len([row for row in events
                    if row["title"] == "Paper fill recorded"])}))
