"""F-02 multi-root idempotency and peak isolation tests (Codex deferred)."""
from datetime import datetime, timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from india_trader.core import IST
from india_trader import overnight_trigger_journal as journal

NOW = datetime(2026, 11, 5, 11, 0, 1, tzinfo=IST)
OPENED = datetime(2026, 11, 5, 9, 30, tzinfo=IST).isoformat()


def position(stop=100, high=110):
    return {
        'ticker': 'EXAMPLE.NS', 'signal_id': 'same-signal-across-roots',
        'opened_at': OPENED, 'stop_inr': stop,
        'trailing_stop_inr': stop, 'high_water_inr': high,
        'target_inr': 200, 't1_inr': 180, 't1_plan_quantity': 0,
        't1_filled_quantity': 0,
    }


def quote(bid=95, price=95.5, ask=96):
    return {'ticker': 'EXAMPLE.NS', 'provider': 'UPSTOX',
            'time': NOW.replace(second=0).isoformat(),
            'price': price, 'bid': bid, 'ask': ask}


def prepare(root):
    state = Path(root) / 'trader/state'
    directory = state / 'overnight/swing'
    directory.mkdir(parents=True, exist_ok=True)
    ledger = {'portfolio_id': 'overnight-swing',
              'overnight_strategy': 'swing', 'mode': 'PAPER_ONLY',
              'orders_possible': False, 'account_kind': 'OVERNIGHT_PAPER',
              'positions': [position()]}
    (directory / 'ledger.json').write_text(json.dumps(ledger), encoding='utf-8')
    return state


class RootIsolatedCrossingJournal(TestCase):
    def test_identical_crossings_in_separate_roots_are_both_durable(self):
        with TemporaryDirectory() as first, TemporaryDirectory() as second:
            a, b = prepare(first), prepare(second)
            self.assertEqual(journal.capture_crossings(a, quote(), NOW), 1)
            self.assertEqual(journal.capture_crossings(b, quote(), NOW), 1)
            self.assertEqual(journal.capture_crossings(a, quote(), NOW), 0)
            self.assertEqual(journal.capture_crossings(b, quote(), NOW), 0)
            self.assertEqual(len(journal.pending_crossings(
                a, 'swing', position(), NOW)), 1)
            self.assertEqual(len(journal.pending_crossings(
                b, 'swing', position(), NOW)), 1)

    def test_trailing_high_peaks_do_not_leak_across_instances(self):
        with TemporaryDirectory() as first, TemporaryDirectory() as second:
            high = quote(bid=149, price=149.5, ask=150)
            low = quote(bid=99, price=99.5, ask=100)
            self.assertIsNone(journal._event_for(position(stop=80, high=100),
                                                  'swing', high, NOW, Path(first)))
            # A 150 high from the first root must not trigger a 92% stop in
            # a second root that never saw a price above 100.
            self.assertIsNone(journal._event_for(position(stop=80, high=100),
                                                  'swing', low, NOW, Path(second)))
