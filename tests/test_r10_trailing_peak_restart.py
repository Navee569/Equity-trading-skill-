"""R-01: persisted stream highs survive restarts; no prices become paper fills."""
from datetime import datetime, timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from india_trader.core import IST
from india_trader.overnight_trigger_journal import (
    JournalError, capture_crossings, pending_crossings, persisted_high_water,
)

SYMBOL = "RELIANCE.NS"
START = datetime(2028, 11, 5, 10, 0, tzinfo=IST)


class R01DurableTrailingHighTests(TestCase):
    def setUp(self):
        holder = TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.state = Path(holder.name) / "trader/state"
        self.ledger = self.state / "overnight/positional/ledger.json"
        self.ledger.parent.mkdir(parents=True)
        self.position = {"ticker": SYMBOL, "signal_id": "first-position",
                         "opened_at": START.isoformat(), "high_water_inr": 100.0,
                         "stop_inr": 90.0, "trailing_stop_inr": 90.0,
                         "target_inr": 140.0}
        self.write_ledger()

    def write_ledger(self):
        self.ledger.write_text(json.dumps({
            "portfolio_id": "overnight-positional",
            "overnight_strategy": "positional",
            "account_kind": "OVERNIGHT_PAPER", "mode": "PAPER_ONLY",
            "orders_possible": False, "positions": [self.position],
        }), encoding="utf-8")

    def quote(self, at, bid):
        return {"ticker": SYMBOL, "provider": "UPSTOX",
                "time": at.isoformat(), "bid": bid, "ask": bid + .1,
                "price": bid + .05}

    def test_peak_saved_without_crossing_and_reused_after_process_restarts(self):
        peak_at = START + timedelta(seconds=2)
        low_at = START + timedelta(seconds=7)
        self.assertEqual(capture_crossings(
            self.state, self.quote(peak_at, 119.95), peak_at), 0)
        path = self.state / "overnight-stream-peaks.json"
        self.assertTrue(path.is_file())
        recorded = json.loads(path.read_text())["positions"]
        self.assertEqual(next(iter(recorded.values()))["high_water"], 120.0)
        self.assertEqual(persisted_high_water(
            self.state, "positional", self.position, low_at), 120.0)
        self.assertEqual(capture_crossings(
            self.state, self.quote(low_at, 108.0), low_at), 1)
        events = pending_crossings(self.state, "positional", self.position, low_at)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["reason"], "STOP_OR_TRAIL")
        self.assertGreater(events[0]["trigger_level"], 110)
        self.assertEqual(events[0]["observed_high_water"], 120.0)

    def test_new_position_same_ticker_never_inherits_old_peak(self):
        peak_at = START + timedelta(seconds=2)
        capture_crossings(self.state, self.quote(peak_at, 119.95), peak_at)
        self.position = {**self.position,
                         "signal_id": "new-position",
                         "opened_at": (START + timedelta(seconds=3)).isoformat()}
        self.write_ledger()
        new_at = START + timedelta(seconds=5)
        self.assertEqual(capture_crossings(
            self.state, self.quote(new_at, 98.0), new_at), 0)
        self.assertLess(persisted_high_water(
            self.state, "positional", self.position, new_at), 120.0)

    def test_quote_older_than_peak_cannot_fabricate_crossing(self):
        peak_at = START + timedelta(seconds=7)
        capture_crossings(self.state, self.quote(peak_at, 119.95), peak_at)
        earlier = START + timedelta(seconds=4)
        self.assertEqual(persisted_high_water(
            self.state, "positional", self.position, earlier), 100)
        self.assertEqual(capture_crossings(
            self.state, self.quote(earlier, 89.0), earlier), 0)

    def test_symlinked_peak_file_fails_closed(self):
        target = self.state / "target.txt"
        target.write_text("safe")
        try:
            (self.state / "overnight-stream-peaks.json").symlink_to(target)
        except (OSError, NotImplementedError) as exc:
            # Windows without Developer Mode or the symlink privilege cannot
            # construct this fixture; other peak-persistence tests still run.
            if isinstance(exc, NotImplementedError) or (
                    getattr(exc, "winerror", None) == 1314):
                self.skipTest("symlink creation unavailable: " + str(exc))
            raise
        at = START + timedelta(seconds=2)
        with self.assertRaises(JournalError):
            capture_crossings(self.state, self.quote(at, 119.95), at)
        self.assertEqual(target.read_text(), "safe")


if __name__ == "__main__":
    from unittest import main
    main()
