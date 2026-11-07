"""Regression: AI consumes verified NSE special-session clocks, not 09:15–15:10.

All market evidence and AI models are synthetic. No real brokerage orders.
"""
from datetime import datetime, timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from india_trader.ai_committee import AICommittee, load_config
from india_trader.core import IST
from india_trader import market_session_runtime
from tests.test_ai_committee import FakeAdapter, signal
from tests.test_dynamic_nse_execution_sessions import fake_schedule, fake_status


OPEN = datetime(2026, 11, 8, 14, 51, 20, tzinfo=IST)


def candidate(at):
    trigger = at.replace(second=0, microsecond=0) - timedelta(minutes=1)
    begin = trigger - timedelta(minutes=5)
    return signal(
        id=f"{at.date().isoformat()}|RELIANCE.NS|orb|{begin.isoformat()}",
        trigger_at=trigger.isoformat(),
        recorded_at=at.replace(second=0).isoformat(),
        one_minute_last_bar=(at.replace(second=0)-timedelta(minutes=2)).isoformat(),
        quote_at=(at.replace(second=0)-timedelta(seconds=2)).isoformat(),
    )


class VerifiedSpecialAiCommitteeTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.state = self.root / "trader/state"
        self.state.mkdir(parents=True)
        self.config = load_config(Path("examples/ai_committee_config.json"))

    def certify(self, at):
        return market_session_runtime.once(
            self.root, now=at, token="offline-session-test",
            schedule=fake_schedule(at), status_fetcher=lambda _: fake_status(at))

    def committee(self, now):
        engine = self.state / "market-engine.json"
        committee_path = self.state / ("ai-committee-" + str(now.minute) + ".json")
        engine.write_text(json.dumps({"day": now.date().isoformat(),
                                      "signals": [candidate(now)],
                                      "orders_possible": False}))
        adapter = FakeAdapter()
        runner = lambda plan, when: {"source": "fixture",
                                     "mc": {"pool_sessions": 21,
                                            "p_stop": 0.25, "p_stop_gap": 0.01}}
        return (AICommittee(self.config, committee_path, adapter,
                            sleep=lambda _: None, time_machine_runner=runner),
                engine, adapter)

    def test_verified_sunday_special_allows_bounded_paper_ai_research(self):
        now = OPEN
        self.assertEqual(self.certify(now)["status"], "OPEN_VERIFIED")
        committee, engine, adapter = self.committee(now)
        result = committee.review(engine, now=now)
        self.assertEqual(result["status"], "DECISIONS_RECORDED", result)
        self.assertEqual([x[0] for x in adapter.calls], ["AI1", "AI4"])
        self.assertFalse(result["orders_possible"])
        self.assertLessEqual(
            datetime.fromisoformat(result["decisions"][0]["valid_until"]),
            datetime(2026, 11, 8, 15, 10, tzinfo=IST))

    def test_stale_special_proof_blocks_ai_models_without_spending_usage(self):
        self.assertEqual(self.certify(OPEN)["status"], "OPEN_VERIFIED")
        late = OPEN + timedelta(seconds=market_session_runtime.PROOF_TTL_SECONDS+1)
        committee, engine, adapter = self.committee(late)
        result = committee.review(engine, now=late)
        self.assertEqual(result["status"], "SESSION_CLOSED_NO_SELECTION")
        self.assertEqual(adapter.calls, [])
        self.assertFalse(result["orders_possible"])

    def test_verified_special_last_five_minutes_never_consumes_ai(self):
        closing = datetime(2026, 11, 8, 15, 11, 20, tzinfo=IST)
        self.assertEqual(self.certify(closing)["status"], "OPEN_VERIFIED")
        committee, engine, adapter = self.committee(closing)
        result = committee.review(engine, now=closing)
        self.assertEqual(result["status"], "SESSION_CLOSED_NO_SELECTION")
        self.assertEqual(adapter.calls, [])
        self.assertFalse(result["orders_possible"])


if __name__ == "__main__":
    unittest.main()
