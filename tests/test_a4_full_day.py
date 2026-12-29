"""One mocked NSE day through the autonomous paper pipeline and dashboard API."""
from datetime import timedelta
import importlib.util
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from tests.nifty500_fixture import allow_synthetic_nifty500
from india_trader.ai_committee import AICommittee, load_config as ai_config
from india_trader.company_context import ContextCollector
from india_trader.market_engine import ContinuousMarketEngine
from india_trader.paper_accounting import report as account_report
from india_trader.paper_lifecycle import PaperLifecycle, load_config as paper_config
from india_trader.time_machine import normalize_plan, run_machine
from india_trader.web_dashboard import snapshot
from tests.test_ai_committee import FakeAdapter
from tests.test_company_context import (NewsFixture, EarningsFixture, InsiderFixture,
                                        IndexFixture)
from tests.test_market_engine import NOW, FakeManager as EngineManager, _series
from tests.test_paper_lifecycle import DAY, FakeManager as PaperManager, FakeSectors
from tests.test_time_machine import fixture as history_fixture


@unittest.skipUnless(importlib.util.find_spec("fastapi") and
                     importlib.util.find_spec("httpx"),
                     "dashboard API test needs requirements-web.txt")
class FullDayIntegrationTests(unittest.TestCase):
    def setUp(self):
        allow_synthetic_nifty500(self)

    def test_scanner_to_dashboard_after_simulated_exit(self):
        from fastapi.testclient import TestClient
        from india_trader.web_api import create_app

        # Keep temporary test state outside the checked-out source tree. Some
        # Windows workspaces apply guarded directory creation to the checkout,
        # which can hang tempfile's collision retry loop instead of testing the
        # paper pipeline.
        with tempfile.TemporaryDirectory(prefix="a4-paper-day-") as folder:
            root = Path(folder)
            state = root / "trader/state"
            state.mkdir(parents=True)
            (root / "examples").mkdir()
            for name in ("paper_lifecycle_config.json", "ai_committee_config.json"):
                shutil.copyfile(Path("examples") / name, root / "examples" / name)
            (root / "trader/universe.txt").write_text(
                "RELIANCE.NS|Reliance Industries Limited|INE002A01018\n", encoding="utf-8")
            engine_path = state / "market-engine.json"
            committee_path = state / "ai-committee.json"
            paper_path = state / "paper-lifecycle.json"
            daily = lambda **_kwargs: {"status": "OK", "reports": 35,
                                      "latest_report": "2026-10-27", "hits": []}
            engine = ContinuousMarketEngine(["RELIANCE.NS"], engine_path, EngineManager(),
                                            lambda batch, now: ({batch[0]: _series()}, {}),
                                            daily_fetch=daily)
            context = ContextCollector(root, NewsFixture(), EarningsFixture(),
                                       InsiderFixture(), IndexFixture())
            chart, prior_days = history_fixture()
            replay_results = []

            def replay(plan, now):
                result = run_machine(chart, normalize_plan(plan), now, replays=64,
                                     source="mocked archived five-minute bars")
                replay_results.append(result)
                return result

            adapter = FakeAdapter()
            committee = AICommittee(ai_config(), committee_path, adapter,
                                    sleep=lambda _: None, context_collector=context,
                                    time_machine_runner=replay)

            class AlignedPaperManager(PaperManager):
                def fetch_candles(self, ticker, range_, interval, require_entry_ready,
                                  allow_yahoo):
                    result = super().fetch_candles(ticker, range_, interval,
                                                   require_entry_ready, allow_yahoo)
                    if interval == 5:
                        for bar in result["bars"][:3]:
                            bar["high"], bar["low"] = 100.6, 99.8
                    return result

            manager = AlignedPaperManager()
            paper_settings = paper_config(Path("examples/paper_lifecycle_config.json"))
            paper_settings["ai_debate_enabled"] = True  # Explicit AI-on E2E scenario.
            paper = PaperLifecycle(paper_settings, paper_path, manager,
                                   sector_resolver=FakeSectors())
            premarket = engine.cycle(NOW.replace(hour=8, minute=40))
            self.assertEqual(premarket["status"], "WAIT_SESSION")
            scanned = engine.cycle(NOW)
            self.assertEqual(len(scanned["detailed"]["new_signals"]), 1)
            selected = committee.review(engine_path, now=NOW)
            self.assertEqual(selected["status"], "DECISIONS_RECORDED")
            self.assertEqual(selected["decisions"][0]["time_machine"]["status"], "PASS")
            self.assertEqual(replay_results[0]["mc"]["pool_sessions"], 22)
            self.assertEqual(replay_results[0]["mc"]["pool_to"], prior_days[-2].isoformat())
            self.assertEqual(adapter.calls[-1][0], "AI4")

            entry_at = DAY.replace(minute=42, second=0)
            bought = paper.cycle(entry_at, engine_path, committee_path)
            self.assertEqual([fill["side"] for fill in bought["fills"]], ["BUY"])
            self.assertEqual(bought["selected"], 1)
            manager.price = 99
            sold = paper.cycle(entry_at + timedelta(minutes=1), engine_path,
                               committee_path)
            self.assertEqual([fill["side"] for fill in sold["fills"]], ["SELL"])
            close = NOW.replace(hour=15, minute=16)
            engine.cycle(close)
            paper.cycle(close, engine_path, committee_path)
            ledger = json.loads(paper_path.read_text(encoding="utf-8"))
            account = account_report(ledger, now=close)
            self.assertEqual(account["open_positions"], [])
            self.assertEqual(len(account["trade_history"]), 1)
            self.assertLess(account["realized_pnl_inr"], 0)
            self.assertEqual(account["balance"]["reserved_inr"], 0)

            token = "a4-local-dashboard-test-key-1234567890"
            app = create_app(root=root, token=token, frontend_dist=root / "missing")
            with patch("india_trader.web_api.snapshot", side_effect=lambda path: snapshot(path, close)):
                with TestClient(app) as client:
                    self.assertEqual(client.get("/api/overview").status_code, 401)
                    response = client.get("/api/overview",
                        headers={"Authorization": "Bearer " + token})
            self.assertEqual(response.status_code, 200)
            view = response.json()
            self.assertTrue(view["paper_only"])
            self.assertEqual(view["summary"]["open_positions"], 0)
            self.assertEqual(len(view["trading"]["trades"]), 1)
            self.assertAlmostEqual(view["summary"]["total_realized_pnl_inr"],
                                   account["realized_pnl_inr"])
            self.assertEqual(view["market"]["status"], "CLOSED")
            self.assertNotIn(token, response.text)


if __name__ == "__main__":
    unittest.main()
