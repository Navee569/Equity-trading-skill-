"""R-02: streaming and UI share the evidence-backed special trading window."""
from datetime import datetime, timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from india_trader.core import IST
from india_trader import market_session_runtime as runtime
from india_trader.market_stream_bridge import MarketStreamBridge
from india_trader.overnight_mark_freshness import display_mark
from tests.test_dynamic_nse_execution_sessions import fake_schedule, fake_status

SYMBOL = "RELIANCE.NS"
SPECIAL = datetime(2028, 11, 5, 18, 10, 20, tzinfo=IST)


class SocketStub:
    def __init__(self, symbols, *_args, **_kwargs):
        self.symbols = tuple(symbols)

    def run(self):
        pass

    def stop(self):
        pass


class R02SpecialStreamAndMarkTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        state = self.root / "trader/state"
        state.mkdir(parents=True)
        ledger = state / "overnight/swing/ledger.json"
        ledger.parent.mkdir(parents=True)
        ledger.write_text(json.dumps({
            "portfolio_id": "overnight-swing", "overnight_strategy": "swing",
            "account_kind": "OVERNIGHT_PAPER", "mode": "PAPER_ONLY",
            "orders_possible": False, "orders": [],
            "positions": [{"ticker": SYMBOL}], "overnight_batches": [],
        }), encoding="utf-8")
        self.current = SPECIAL
        self.bridge = MarketStreamBridge(
            state / "market-engine.json", now=lambda: self.current,
            credentials={"UPSTOX_ANALYTICS_TOKEN": "fixture-token"},
            supervisor_factory=SocketStub)
        self.addCleanup(self.bridge.stop)

    def prove(self):
        outcome = runtime.once(
            self.root, now=self.current,
            schedule=fake_schedule(self.current, start="18:00", end="19:00",
                                   scope="GENERIC_NSE_CASH_REFERENCE"),
            status_fetcher=lambda _: fake_status(self.current),
            token="synthetic-only")
        self.assertEqual(outcome["status"], "OPEN_VERIFIED")

    def mark(self, at):
        return {"mark_kind": "LIVE_INTRADAY_BROKER", "provider": "UPSTOX",
                "price_inr": 123.4, "at": at.isoformat()}

    def position(self):
        return {"opened_at": (SPECIAL - timedelta(days=2)).isoformat()}

    def test_stream_starts_only_with_exchange_verified_evening_proof(self):
        self.bridge.sync()
        self.assertEqual(self.bridge.cache.doc["status"], "MARKET_CLOSED")
        self.prove()
        self.bridge.sync()
        self.assertIn(SYMBOL, self.bridge.cache.doc["symbols"])
        self.assertEqual(self.bridge.cache.doc["status"], "CONNECTING")
        self.current = SPECIAL.replace(hour=18, minute=46)
        self.bridge.sync()
        self.assertEqual(self.bridge.cache.doc["status"], "MARKET_CLOSED")

    def test_mark_is_live_only_inside_verified_evening_window(self):
        self.assertEqual(display_mark(self.mark(SPECIAL), self.position(),
                                      SPECIAL, root=self.root)["status"], "OFF_SESSION")
        self.prove()
        current = display_mark(self.mark(SPECIAL), self.position(),
                               SPECIAL, root=self.root)
        self.assertEqual(current["status"], "FRESH")
        self.assertEqual(current["price"], 123.4)
        after = SPECIAL.replace(minute=45, second=2)
        closed = display_mark(self.mark(after - timedelta(seconds=2)),
                              self.position(), after, root=self.root)
        self.assertEqual(closed["status"], "OFF_SESSION")

    def test_stale_exchange_proof_revokes_stream_and_live_mark(self):
        self.prove()
        self.current = SPECIAL + timedelta(seconds=41)
        self.bridge.sync()
        self.assertEqual(self.bridge.cache.doc["status"], "MARKET_CLOSED")
        self.assertEqual(display_mark(self.mark(self.current), self.position(),
                                      self.current, root=self.root)["status"], "OFF_SESSION")


if __name__ == "__main__":
    from unittest import main
    main()
