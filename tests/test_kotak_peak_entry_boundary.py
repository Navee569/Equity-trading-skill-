"""Deferred cases for the KOTAKBANK entry/stream timestamp race.

Synthetic fixtures check paper-engine correctness, never market performance.
These cases were added without execution at the user's request.
"""
from datetime import datetime, timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from india_trader.core import IST
from india_trader import overnight_trigger_journal as journal
from india_trader.paper_accounting import reconcile
from tests import test_positional_market_hours as positional
from tests.test_swing_market_hours import TapeFeed


OPENED = datetime(2026, 12, 22, 9, 16, 15, 976686, tzinfo=IST)
PREENTRY = OPENED - timedelta(microseconds=291686)


class EntryPeakBoundaryTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state = Path(temp.name) / 'trader/state'
        self.position = {
            'ticker': 'KOTAKBANK.NS', 'signal_id': 'paper-entry-boundary',
            'opened_at': OPENED.isoformat(), 'high_water_inr': 520.07,
            'stop_inr': 442.13, 'trailing_stop_inr': 478.46,
        }
        self.peak_path = self.state / 'overnight-stream-peaks.json'
        self.write_ledger('positional')

    def write_ledger(self, strategy):
        path = self.state / 'overnight' / strategy / 'ledger.json'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({
            'portfolio_id': 'overnight-' + strategy,
            'overnight_strategy': strategy, 'account_kind': 'OVERNIGHT_PAPER',
            'mode': 'PAPER_ONLY', 'orders_possible': False,
            'positions': [self.position],
        }), encoding='utf-8')
        return path

    def quote(self, at, price=510.6):
        return {'ticker': 'KOTAKBANK.NS', 'provider': 'UPSTOX',
                'time': at.isoformat(), 'bid': price - .05,
                'ask': price + .05, 'price': price}

    def write_peak(self, *, at=PREENTRY, high=520.07, **updates):
        row = {'strategy': 'positional', **{
            k: self.position[k] for k in ('ticker', 'signal_id', 'opened_at')},
            'source_quote_at': at.isoformat(), 'high_water': high, **updates}
        key = journal._peak_id('positional', self.position)
        self.peak_path.write_text(json.dumps({
            'version': 1, 'positions': {key: row}}), encoding='utf-8')
        return self.peak_path.read_bytes()

    def test_preentry_source_received_after_fill_never_creates_peak_or_trigger(self):
        ledger = self.state / 'overnight/positional/ledger.json'
        before = ledger.read_bytes()
        self.assertEqual(journal.capture_crossings(
            self.state, self.quote(PREENTRY, 600),
            OPENED + timedelta(milliseconds=10)), 0)
        self.assertFalse(self.peak_path.exists())
        self.assertEqual(journal.pending_crossings(
            self.state, 'positional', self.position,
            OPENED + timedelta(seconds=1)), [])
        self.assertEqual(ledger.read_bytes(), before)

    def test_preentry_quote_cannot_alter_existing_valid_peak(self):
        self.write_peak(at=OPENED, high=530)
        before = self.peak_path.read_bytes()
        journal.capture_crossings(self.state, self.quote(PREENTRY, 600),
                                 OPENED + timedelta(milliseconds=10))
        self.assertEqual(self.peak_path.read_bytes(), before)

    def test_exact_open_timestamp_is_eligible(self):
        self.assertEqual(journal.capture_crossings(
            self.state, self.quote(OPENED, 530), OPENED), 0)
        self.assertEqual(journal.persisted_high_water(
            self.state, 'positional', self.position, OPENED), 530)

    def test_old_redundant_entry_baseline_reads_without_mutation_after_restart(self):
        before = self.write_peak()
        for _ in range(2):
            self.assertEqual(journal.persisted_high_water(
                self.state, 'positional', self.position,
                OPENED + timedelta(days=1)), 520.07)
        self.assertEqual(self.peak_path.read_bytes(), before)

    def test_postentry_lower_quote_replaces_legacy_timestamp_without_new_high(self):
        self.write_peak()
        at = OPENED + timedelta(seconds=1)
        self.assertEqual(journal.capture_crossings(self.state, self.quote(at), at), 0)
        row = next(iter(json.loads(self.peak_path.read_text())['positions'].values()))
        self.assertEqual(row['source_quote_at'], at.isoformat())
        self.assertEqual(row['high_water'], 520.07)
        self.assertEqual(journal.persisted_high_water(
            self.state, 'positional', self.position, at), 520.07)

    def test_preentry_higher_peak_is_not_accepted_or_silently_rewritten(self):
        before = self.write_peak(high=600)
        with self.assertRaisesRegex(journal.JournalError, 'predates position'):
            journal.persisted_high_water(self.state, 'positional', self.position, OPENED)
        with self.assertRaises(journal.JournalError):
            journal.capture_crossings(self.state, self.quote(OPENED), OPENED)
        self.assertEqual(self.peak_path.read_bytes(), before)

    def test_legacy_baseline_still_requires_exact_position_identity(self):
        for updates in ({'signal_id': 'other'}, {'ticker': 'OTHER.NS'},
                        {'strategy': 'swing'}, {'opened_at': PREENTRY.isoformat()}):
            with self.subTest(updates=updates):
                self.write_peak(**updates)
                with self.assertRaises(journal.JournalError):
                    journal.persisted_high_water(
                        self.state, 'positional', self.position, OPENED)

    def test_invalid_or_missing_source_time_still_fails_closed(self):
        for text in ('not-a-time', '2026-12-22T09:16:15'):
            with self.subTest(time=text):
                self.write_peak(source_quote_at=text)
                with self.assertRaises(journal.JournalError):
                    journal.persisted_high_water(
                        self.state, 'positional', self.position, OPENED)
        self.write_peak()
        doc = json.loads(self.peak_path.read_text())
        del next(iter(doc['positions'].values()))['source_quote_at']
        self.peak_path.write_text(json.dumps(doc), encoding='utf-8')
        with self.assertRaises(journal.JournalError):
            journal.persisted_high_water(self.state, 'positional', self.position, OPENED)

    def test_valid_future_peak_not_used_by_an_earlier_quote(self):
        self.write_peak(at=OPENED + timedelta(seconds=10), high=600)
        self.assertEqual(journal.persisted_high_water(
            self.state, 'positional', self.position,
            OPENED + timedelta(seconds=5)), 520.07)
        before = self.peak_path.read_bytes()
        journal.capture_crossings(self.state, self.quote(OPENED, 450), OPENED)
        self.assertEqual(self.peak_path.read_bytes(), before)

    def test_repaired_baseline_does_not_erase_later_postentry_peak(self):
        self.write_peak()
        high_at = OPENED + timedelta(seconds=1)
        journal.capture_crossings(self.state, self.quote(high_at, 550), high_at)
        low_at = OPENED + timedelta(seconds=2)
        journal.capture_crossings(self.state, self.quote(low_at), low_at)
        self.assertEqual(journal.persisted_high_water(
            self.state, 'positional', self.position, low_at), 550)

    def test_same_boundary_applies_to_swing_without_cross_account_leakage(self):
        self.write_ledger('swing')
        journal.capture_crossings(self.state, self.quote(PREENTRY, 600),
                                 OPENED + timedelta(milliseconds=10))
        self.assertFalse(self.peak_path.exists())
        at = OPENED + timedelta(seconds=1)
        journal.capture_crossings(self.state, self.quote(at, 530), at)
        for strategy in ('swing', 'positional'):
            self.assertEqual(journal.persisted_high_water(
                self.state, strategy, self.position, at), 530)


class PeakFailureProtectionContinuityTests(TestCase):
    def fixture(self):
        case = positional.PositionalProtectionTests(
            'test_stop_breach_midweek_ignores_ai_and_weekly_review')
        case.setUp()
        self.addCleanup(case.doCleanups)
        return case

    def test_peak_read_error_cannot_disable_a_current_verified_stop_sell(self):
        case = self.fixture()
        with patch.object(journal, 'persisted_high_water',
                          side_effect=journal.JournalError('peak unavailable')):
            result = case.cycle(TapeFeed(positional.NOW, case.stop() - 2))
        self.assertTrue(result['fills'])
        self.assertEqual(result['fills'][0]['side'], 'SELL')
        self.assertEqual(case.state()['positions'], [])
        self.assertIn('TRAILING_PEAK_UNAVAILABLE',
                      [row['status'] for row in result['alerts']])
        self.assertEqual(result['status'], 'MONITOR_DEGRADED')
        self.assertEqual(reconcile(case.state())['status'], 'BALANCED')

    def test_peak_failure_keeps_marking_without_loosened_trail_or_forced_exit(self):
        case = self.fixture()
        before = case.state()['positions'][0]
        with patch.object(journal, 'persisted_high_water',
                          side_effect=journal.JournalError('peak unavailable')):
            result = case.cycle(TapeFeed(
                positional.NOW, float(before['high_water_inr'])))
        after = case.state()
        self.assertFalse(result['fills'])
        self.assertEqual(len(after['positions']), 1)
        self.assertGreaterEqual(after['positions'][0]['trailing_stop_inr'],
                                before['trailing_stop_inr'])
        self.assertEqual(after['last_marks'][before['ticker']]['at'],
                         (positional.NOW - timedelta(seconds=1)).isoformat())
        self.assertEqual(result['status'], 'MONITOR_DEGRADED')
        self.assertEqual(reconcile(after)['status'], 'BALANCED')

    def test_legacy_baseline_no_longer_marks_a_valid_monitor_cycle_degraded(self):
        case = self.fixture()
        p = case.state()['positions'][0]
        path = case.root / 'trader/state/overnight-stream-peaks.json'
        row = {'strategy': 'positional',
               **{k: p[k] for k in ('ticker', 'signal_id', 'opened_at')},
               'source_quote_at': (datetime.fromisoformat(p['opened_at']) -
                                   timedelta(microseconds=291686)).isoformat(),
               'high_water': p['high_water_inr']}
        path.write_text(json.dumps({'version': 1, 'positions': {
            journal._peak_id('positional', p): row}}), encoding='utf-8')
        result = case.cycle(TapeFeed(positional.NOW, float(p['high_water_inr'])))
        self.assertFalse(result['fills'])
        self.assertNotIn('TRAILING_PEAK_UNAVAILABLE',
                         [x['status'] for x in result['alerts']])
        self.assertEqual(result['status'], 'MONITOR_OK')
        self.assertEqual(reconcile(case.state())['status'], 'BALANCED')

    def test_partial_stop_and_repeated_quote_keep_existing_fill_idempotency(self):
        case = self.fixture()
        price = case.stop() - 2
        with patch.object(journal, 'persisted_high_water',
                          side_effect=journal.JournalError('peak unavailable')):
            one = case.cycle(TapeFeed(positional.NOW, price, qty=1))
            after_one = case.state()
            two = case.cycle(TapeFeed(positional.NOW, price, qty=1))
        self.assertEqual(one['fills'][0]['quantity'], 1)
        self.assertFalse(two['fills'])
        self.assertEqual(len(case.state()['orders']), len(after_one['orders']))
        self.assertEqual(reconcile(case.state())['status'], 'BALANCED')

    def test_peak_failure_does_not_enable_positional_research_target_sells(self):
        case = self.fixture()
        p = case.state()['positions'][0]
        orders = len(case.state()['orders'])
        with patch.object(journal, 'persisted_high_water',
                          side_effect=journal.JournalError('peak unavailable')):
            result = case.cycle(TapeFeed(positional.NOW, float(p['target_inr']) + 5))
        self.assertFalse(result['fills'])
        self.assertEqual(len(case.state()['orders']), orders)
        self.assertEqual(len(case.state()['positions']), 1)
        self.assertEqual(result['status'], 'MONITOR_DEGRADED')

    def test_peak_failure_does_not_authorize_a_stale_quote_fill(self):
        case = self.fixture()
        with patch.object(journal, 'persisted_high_water',
                          side_effect=journal.JournalError('peak unavailable')) as peak:
            result = case.cycle(TapeFeed(
                positional.NOW, case.stop() - 2, quote_offset=1000))
        self.assertFalse(result['fills'])
        self.assertEqual(len(case.state()['positions']), 1)
        self.assertEqual(result['status'], 'MONITOR_DEGRADED')
        peak.assert_not_called()
        self.assertEqual(reconcile(case.state())['status'], 'BALANCED')
