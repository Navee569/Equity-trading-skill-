"""Deferred quote-gap cases. Synthetic data only; no live evidence claims.

The user requested source fixes without regression execution. These cases
remain unrun until the later authorized validation step.
"""
from copy import deepcopy
from datetime import timedelta, time
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from india_trader import market_data_manager as mdm
from india_trader import intraday_sources as sources
from india_trader import quote_observation as evidence
from india_trader import overnight_trigger_journal as journal
from india_trader import overnight_paper as ov
from india_trader.auto_paper_broker import LocalPaperBroker
from india_trader.core import DataError
from india_trader.paper_accounting import reconcile
from tests import test_positional_market_hours as fixtures
from tests.test_swing_market_hours import TapeFeed

NOW = fixtures.NOW
BOUNDS = (time(9, 15), time(15, 15))


def book(ticker, price=1000, *, at=NOW):
    return {'ticker': ticker, 'provider': 'UPSTOX', 'currency': 'INR',
            'price': float(price), 'bid': float(price)-.05, 'ask': float(price)+.05,
            'bid_quantity': 100, 'ask_quantity': 100,
            'time': (at-timedelta(seconds=120)).isoformat(),
            'book_at': (at-timedelta(seconds=1)).isoformat(),
            'book_time_source': 'UPSTOX_V3_RESPONSE_TIMESTAMP'}


class BookEvidenceTests(TestCase):
    def test_book_is_not_a_fresh_trade_or_fill_authority(self):
        doc = book('RELIANCE.NS')
        result = evidence.protective_book(doc, doc['ticker'], NOW, BOUNDS)
        self.assertEqual(result['time'], doc['time'])
        self.assertEqual(result['price'], doc['price'])
        self.assertFalse(result['entry_ready'])
        self.assertFalse(result['broker_quote_fresh'])
        self.assertFalse(result['execution_authorized'])
        self.assertTrue(result['fresh_book_observation'])
        self.assertEqual(result['trade_age_seconds'], 120)
        self.assertEqual(result['book_age_seconds'], 1)

    def test_missing_stale_future_or_naive_book_time_cannot_be_refreshed_locally(self):
        for at in (None, (NOW-timedelta(seconds=31)).isoformat(),
                   (NOW+timedelta(seconds=1)).isoformat(), NOW.replace(tzinfo=None).isoformat()):
            with self.subTest(at=at):
                doc = book('RELIANCE.NS')
                doc['book_at'] = at
                with self.assertRaises(DataError):
                    evidence.protective_book(doc, doc['ticker'], NOW, BOUNDS)

    def test_identity_provider_and_timestamp_source_must_be_verified(self):
        for changes in ({'provider': 'YAHOO'}, {'ticker': 'OTHER.NS'},
                        {'currency': 'USD'}, {'book_time_source': 'LOCAL_RECEIPT'}):
            with self.subTest(changes=changes):
                with self.assertRaises(DataError):
                    evidence.protective_book({**book('RELIANCE.NS'), **changes},
                                             'RELIANCE.NS', NOW, BOUNDS)

    def test_empty_crossed_nonfinite_or_unquantified_book_is_rejected(self):
        for changes in ({'bid': 0}, {'ask': 1}, {'bid_quantity': 0},
                        {'bid_quantity': True}, {'ask_quantity': None}, {'price': float('nan')}):
            with self.subTest(changes=changes):
                with self.assertRaises(DataError):
                    evidence.protective_book({**book('RELIANCE.NS'), **changes},
                                             'RELIANCE.NS', NOW, BOUNDS)

    def test_book_observation_still_requires_same_session_and_price_consistency(self):
        for changes in ({'price': 1100}, {'time': (NOW+timedelta(seconds=1)).isoformat()},
                        {'time': (NOW-timedelta(days=1)).isoformat()}):
            with self.subTest(changes=changes):
                with self.assertRaises(DataError):
                    evidence.protective_book({**book('RELIANCE.NS'), **changes},
                                             'RELIANCE.NS', NOW, BOUNDS)
        with self.assertRaises(DataError):
            evidence.protective_book(book('RELIANCE.NS'), 'RELIANCE.NS', NOW, None)

    def test_trade_freshness_codes_distinguish_stale_future_and_session_failures(self):
        self.assertEqual(evidence.timing_issue(NOW-timedelta(seconds=31), NOW, 30, BOUNDS), 'QUOTE_STALE')
        self.assertEqual(evidence.timing_issue(NOW+timedelta(seconds=1), NOW, 30, BOUNDS), 'QUOTE_FROM_FUTURE')
        self.assertEqual(evidence.timing_issue(NOW-timedelta(days=1), NOW, 30, BOUNDS), 'QUOTE_WRONG_SESSION_DATE')
        self.assertEqual(evidence.timing_issue(NOW, NOW, 30, None), 'CONTINUOUS_SESSION_UNVERIFIED')

    def test_rest_parser_retains_original_trade_and_separate_response_times(self):
        doc = book('RELIANCE.NS')
        payload = {'status': 'success', 'data': {'NSE_EQ:RELIANCE': {
            'instrument_token': 'NSE_EQ|INE002A01018', 'last_price': 1000,
            'prev_close_price': 995,
            'last_trade_time': str(int((NOW-timedelta(seconds=120)).timestamp()*1000)),
            'timestamp': doc['book_at'],
            'depth': {'buy': [{'price': 999.95, 'quantity': 100}],
                      'sell': [{'price': 1000.05, 'quantity': 100}]}}}}
        class Response:
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def read(self, size): return json.dumps(payload).encode()
        with patch.object(sources, 'upstox_instrument', return_value='INE002A01018'), \
             patch.object(sources.urllib.request, 'urlopen', return_value=Response()) as request:
            quote = sources.upstox_quote('RELIANCE.NS', token='synthetic-test-credential')
        self.assertEqual(quote['time'], doc['time'])
        self.assertEqual(quote['book_at'], doc['book_at'])
        self.assertEqual(request.call_args.kwargs['timeout'], 5)


class QuoteRecoveryManagerTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.manager = mdm.MarketDataManager(audit_path=None, now=NOW, root=self.root)
        self.events = []
        self.manager._audit = self.events.append
        self.enterContext(patch.object(mdm, 'get_credential', side_effect=lambda name, **kwargs:
            'synthetic-test-credential' if name == 'UPSTOX_ANALYTICS_TOKEN' else ''))
        self.enterContext(patch.object(mdm, 'credential_status', return_value={
            'upstox': {'status': 'CONFIGURED'}, 'fyers': {'status': 'NOT_CONFIGURED'}}))
        self.enterContext(patch('india_trader.market_scanner.session', return_value=BOUNDS))
        self.enterContext(patch('india_trader.market_scanner.trading_day', return_value=(True, 'synthetic')))

    def test_stale_trade_stays_rejected_but_fresh_cached_book_can_be_observed(self):
        doc = book('RELIANCE.NS')
        with patch.object(sources, 'upstox_quote', return_value=doc) as request:
            with self.assertRaises(mdm.FeedUnavailable) as caught:
                self.manager.fetch_quote('RELIANCE.NS', require_fresh=True)
            observed = self.manager.fetch_protective_book('RELIANCE.NS')
        self.assertEqual(request.call_count, 1, 'reuse the actual response; no duplicate REST fetch')
        failure = caught.exception.attempts[0]
        self.assertEqual(failure['validation_reason'], 'QUOTE_STALE')
        self.assertEqual(failure['quote_at'], doc['time'])
        self.assertEqual(failure['age_seconds'], 120)
        self.assertFalse(observed['execution_authorized'])
        self.assertEqual(observed['time'], doc['time'])
        self.assertNotIn(('RELIANCE.NS', 'quotes'), self.manager.last_source)

    def test_expired_cached_book_is_never_retimestamped(self):
        self.manager._quote_observations['RELIANCE.NS'] = book('RELIANCE.NS')
        self.manager.now = NOW+timedelta(seconds=40)
        with patch.object(sources, 'upstox_quote', return_value=book('RELIANCE.NS')):
            with self.assertRaises(DataError):
                self.manager.fetch_protective_book('RELIANCE.NS')

    def test_negative_open_cache_recovers_when_independent_session_proof_recovers(self):
        self.manager.status_cache['NSE'] = {'checked_at': NOW-timedelta(seconds=5),
            'result': {'exchange': 'NSE', 'state': 'NORMAL_OPEN', 'open': True,
                       'entry_ready': False, 'attempts': []}}
        with patch.object(sources, 'upstox_market_status', side_effect=AssertionError('fresh open response already cached')):
            result = self.manager.fetch_market_status('NSE', require_open=True)
        self.assertTrue(result['entry_ready'])

    def test_negative_broker_cache_requeries_instead_of_holding_portfolio_unready(self):
        self.manager.status_cache['NSE'] = {'checked_at': NOW-timedelta(seconds=5),
            'result': {'exchange': 'NSE', 'state': 'PRE_OPEN_END', 'open': False,
                       'entry_ready': False, 'attempts': []}}
        with patch.object(sources, 'upstox_market_status', return_value={
                'exchange': 'NSE', 'state': 'NORMAL_OPEN', 'open': True}) as request:
            result = self.manager.fetch_market_status('NSE', require_open=True)
        self.assertTrue(result['entry_ready'])
        request.assert_called_once()

    def test_unknown_session_remains_blocked_and_records_specific_reason(self):
        with patch('india_trader.market_scanner.session', return_value=None), \
             patch.object(sources, 'upstox_market_status', return_value={
                'exchange': 'NSE', 'state': 'NORMAL_OPEN', 'open': True}):
            with self.assertRaises(mdm.FeedUnavailable):
                self.manager.fetch_market_status('NSE', require_open=True)
        failures = [x for x in self.events if x.get('kind') == 'provider_failed']
        self.assertEqual(failures[-1]['validation_code'], 'CONTINUOUS_SESSION_UNVERIFIED')

    def test_status_response_is_validated_after_io_not_at_cycle_start(self):
        self.manager.now = NOW.replace(hour=15, minute=14, second=59)
        def slow(*args):
            self.manager.now += timedelta(seconds=2)
            return {'exchange': 'NSE', 'state': 'NORMAL_OPEN', 'open': True}
        with patch.object(sources, 'upstox_market_status', side_effect=slow):
            with self.assertRaises(mdm.FeedUnavailable):
                self.manager.fetch_market_status('NSE', require_open=True)
        self.assertEqual(self.manager.status_cache['NSE']['checked_at'], self.manager.now)
        self.assertFalse(self.manager.status_cache['NSE']['result']['entry_ready'])

    def test_new_stream_trade_after_rest_delay_can_recover_without_reusing_old_quote(self):
        self.manager.stream_cache_path = self.root / 'stream.json'
        streamed = {**book('RELIANCE.NS'), 'time': (NOW-timedelta(seconds=1)).isoformat(),
                    'stream_received_at': NOW.isoformat(), 'orders_possible': False}
        with patch('india_trader.stream_cache.fresh_quote', side_effect=[None, streamed]), \
             patch.object(sources, 'upstox_quote', return_value=book('RELIANCE.NS')), \
             patch.object(self.manager, 'fetch_market_status', return_value={'entry_ready': True}):
            result = self.manager.fetch_quote('RELIANCE.NS', require_fresh=True)
        self.assertEqual(result['quote_transport'], 'WEBSOCKET')
        self.assertEqual(result['time'], streamed['time'])
        self.assertEqual(result['attempts'][0]['validation_reason'], 'QUOTE_STALE')

    def test_advisory_observation_audit_failure_does_not_discard_valid_book(self):
        self.manager._quote_observations['RELIANCE.NS'] = book('RELIANCE.NS')
        with patch.object(self.manager, '_audit', side_effect=OSError('synthetic audit unavailable')):
            observed = self.manager.fetch_protective_book('RELIANCE.NS')
        self.assertEqual(observed['observation_audit_status'], 'UNAVAILABLE')
        self.assertFalse(observed['execution_authorized'])
        self.assertEqual(observed['time'], book('RELIANCE.NS')['time'])

    def test_nested_session_validation_code_survives_safe_monitor_diagnostics(self):
        from india_trader.swing_protection import _data_failure_details
        exc = mdm.FeedUnavailable([{'source': 'UPSTOX', 'status': 'MARKET_NOT_OPEN',
            'validation_code': 'CONTINUOUS_SESSION_UNVERIFIED', 'Authorization': 'PRIVATE_FIXTURE'}])
        result = _data_failure_details(exc)
        attempt = result['failure']['provider_attempts'][0]
        self.assertEqual(attempt['validation_code'], 'CONTINUOUS_SESSION_UNVERIFIED')
        self.assertNotIn('PRIVATE_FIXTURE', json.dumps(result))
    def test_quote_diagnostics_stay_bounded_without_private_exception_payloads(self):
        from india_trader.swing_protection import _data_failure_details
        attempts = [{'source': 'UPSTOX', 'status': 'FAILED', 'reason': 'INVALID_DATA',
            'validation_code': 'QUOTE_STALE_OR_SESSION_UNVERIFIED',
            'validation_reason': 'QUOTE_STALE', 'quote_at': NOW.isoformat(),
            'checked_at': NOW.isoformat(), 'age_seconds': 120,
            'allowed_age_seconds': 30, 'Authorization': 'PRIVATE_FIXTURE',
            'failure': {'reason': 'INVALID_DATA', 'locations': [
                {'module': 'market_data_manager.py', 'function': 'fetch_quote', 'line': 1}]*16}}
            for _ in range(12)]
        result = _data_failure_details(mdm.FeedUnavailable(attempts))
        self.assertLessEqual(len(json.dumps(result, sort_keys=True).encode()), 2048)
        self.assertNotIn('PRIVATE_FIXTURE', json.dumps(result))
        self.assertEqual(result['provider_attempts'][0]['validation_reason'], 'QUOTE_STALE')

    def test_stream_trade_cannot_postdate_its_callback_receipt(self):
        self.manager.stream_cache_path = self.root / 'stream.json'
        streamed = {**book('RELIANCE.NS'), 'time': (NOW-timedelta(seconds=1)).isoformat(),
                    'stream_received_at': (NOW-timedelta(seconds=2)).isoformat()}
        with patch('india_trader.stream_cache.fresh_quote', return_value=streamed), \
             patch.object(self.manager, 'fetch_market_status', return_value={'entry_ready': True}):
            with self.assertRaises(DataError):
                self.manager._fresh_stream_quote('RELIANCE.NS', 'UPSTOX', 30)
        self.assertNotIn(('RELIANCE.NS', 'quotes'), self.manager.last_source)

class BookOnlyFeed(TapeFeed):
    def __init__(self, at, ticker, price):
        super().__init__(at, price)
        self.ticker = ticker
    def fetch_quote(self, *args, **kwargs):
        raise mdm.FeedUnavailable([{'source': 'UPSTOX', 'status': 'FAILED',
            'reason': 'INVALID_DATA', 'validation_code': 'QUOTE_STALE_OR_SESSION_UNVERIFIED'}])
    def fetch_protective_book(self, ticker, max_age_seconds=30):
        assert ticker == self.ticker
        return book(ticker, self.price, at=self.now)


class BookStopProtectionTests(TestCase):
    def fixture(self):
        case = fixtures.PositionalProtectionTests('test_stop_breach_midweek_ignores_ai_and_weekly_review')
        case.setUp()
        self.addCleanup(case.doCleanups)
        return case

    def test_fresh_book_crossing_latches_stop_without_any_fill_or_peak_change(self):
        case = self.fixture()
        before = case.state()
        p = before['positions'][0]
        result = case.cycle(BookOnlyFeed(NOW, p['ticker'], case.stop()-2))
        after = case.state()
        self.assertFalse(result['fills'])
        self.assertEqual(len(after['positions']), 1)
        self.assertEqual(after['positions'][0]['high_water_inr'], p['high_water_inr'])
        self.assertEqual(after['positions'][0]['trailing_stop_inr'], p['trailing_stop_inr'])
        self.assertEqual(after['last_marks'], before['last_marks'])
        self.assertEqual(after['orders'][-1]['side'], 'SELL')
        self.assertEqual(after['orders'][-1]['status'], 'PENDING')
        self.assertEqual(after['orders'][-1]['trigger_evidence_kind'], 'BROKER_BOOK_OBSERVATION_ONLY')
        self.assertEqual(result['status'], 'MONITOR_DEGRADED')
        self.assertEqual(result['latency_telemetry_status'], 'RECORDED')
        self.assertEqual(reconcile(after)['status'], 'BALANCED')

    def test_repeated_book_cycles_preserve_one_pending_exit(self):
        case = self.fixture()
        p = case.state()['positions'][0]
        feed = BookOnlyFeed(NOW, p['ticker'], case.stop()-2)
        case.cycle(feed)
        count = len(case.state()['orders'])
        second = case.cycle(feed)
        self.assertEqual(len(case.state()['orders']), count)
        self.assertFalse(second['fills'])
        self.assertEqual(len(second['pending_exits']), 1)

    def test_pending_book_stop_executes_only_after_fresh_trade_and_completed_bar(self):
        case = self.fixture()
        p = case.state()['positions'][0]
        price = case.stop()-2
        case.cycle(BookOnlyFeed(NOW, p['ticker'], price))
        pending_id = case.state()['orders'][-1]['id']
        later = NOW+timedelta(seconds=15)
        result = case.cycle(TapeFeed(later, price-1), at=later)
        self.assertTrue(result['fills'])
        self.assertEqual(case.state()['orders'][-1]['id'], pending_id)
        self.assertEqual(case.state()['positions'], [])
        self.assertEqual(reconcile(case.state())['status'], 'BALANCED')

    def test_book_quote_marker_is_rejected_by_broker_even_with_fresh_time(self):
        case = self.fixture()
        p = case.state()['positions'][0]
        case.cycle(BookOnlyFeed(NOW, p['ticker'], case.stop()-2))
        state = case.state()
        before = deepcopy(state)
        broker = LocalPaperBroker(state, {**ov._broker_settings(state),
            'intraday_book_required': True, 'session_root': str(case.root)})
        quote = {**book(p['ticker'], case.stop()-2), 'time': NOW.isoformat(),
                 'fresh_book_observation': True}
        with self.assertRaisesRegex(ValueError, 'OBSERVATION_ONLY_BOOK'):
            broker.fill(state['orders'][-1], NOW, quote, 200000,
                        (NOW-timedelta(minutes=1)).isoformat())
        self.assertEqual(state, before)

    def test_book_stop_remains_available_if_journal_replay_fails(self):
        case = self.fixture()
        p = case.state()['positions'][0]
        with patch.object(journal, 'pending_crossings', side_effect=journal.JournalError('unavailable')):
            result = case.cycle(BookOnlyFeed(NOW, p['ticker'], case.stop()-2))
        self.assertFalse(result['fills'])
        self.assertEqual(case.state()['orders'][-1]['side'], 'SELL')
        self.assertTrue(result['pending_exits'])

    def test_no_stop_crossing_does_not_force_exit_or_change_last_trade_mark(self):
        case = self.fixture()
        before = case.state()
        p = before['positions'][0]
        result = case.cycle(BookOnlyFeed(NOW, p['ticker'], p['high_water_inr']))
        self.assertFalse(result['fills'])
        self.assertFalse(result['pending_exits'])
        self.assertEqual(len(case.state()['orders']), len(before['orders']))
        self.assertEqual(case.state()['last_marks'], before['last_marks'])
        self.assertTrue(result['book_observations'])

    def test_historical_verified_peak_can_trigger_intent_without_stale_ltp_ratchet(self):
        case = self.fixture()
        p = case.state()['positions'][0]
        feed = BookOnlyFeed(NOW, p['ticker'], float(p['high_water_inr'])*1.05)
        with patch.object(journal, 'persisted_high_water', return_value=float(p['high_water_inr'])*1.2):
            result = case.cycle(feed)
        self.assertFalse(result['fills'])
        self.assertTrue(result['pending_exits'])
        self.assertEqual(case.state()['positions'][0]['high_water_inr'], p['high_water_inr'])
        self.assertGreater(case.state()['orders'][-1]['trigger_stop_inr'], feed.price)

    def test_unknown_observation_status_cannot_leak_into_heartbeat(self):
        case = self.fixture()
        p = case.state()['positions'][0]
        feed = BookOnlyFeed(NOW, p['ticker'], p['high_water_inr'])
        with patch.object(feed, 'fetch_protective_book', return_value={
                **book(p['ticker'], p['high_water_inr']),
                'observation_audit_status': 'PRIVATE_FIXTURE'}):
            result = case.cycle(feed)
        self.assertNotIn('PRIVATE_FIXTURE', json.dumps(result))
        self.assertEqual(result['book_observations'][0]['observation_audit_status'], 'NOT_REPORTED')
