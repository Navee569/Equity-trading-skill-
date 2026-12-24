"""Deferred ORB recovery integration cases; synthetic data, no market claims.

These cases are intentionally not executed as part of the source-only fixes.
Original NSE archive/provenance validators remain covered by their own suite.
"""
from copy import deepcopy
from datetime import timedelta
import hashlib
import json
from pathlib import Path
import secrets
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from india_trader import intraday_orb_universe as orb
from india_trader import market_data_manager as mdm
from india_trader import positional_evidence_recovery as recovery
from tests import test_intraday_orb_universe_stage4 as fixture

TARGET = 'TEST499.NS'


def recovered():
    bars = [
        {'date': (fixture.TODAY - timedelta(days=259-i)).isoformat(),
         'open': 1000 + i * 2, 'high': 1002 + i * 2,
         'low': 999 + i * 2, 'close': 1001 + i * 2,
         'volume': 2_000_000 if i == 259 else 1_000_000}
        for i in range(260)]
    sha = hashlib.sha256(json.dumps(bars, sort_keys=True,
                                    allow_nan=False).encode()).hexdigest()
    return {'provider': 'NSE', 'bars': bars,
            'source': 'DATED_NSE_RAW_DUAL_SOURCE_PRICE_HISTORY',
            'source_history_sha256': sha,
            'source_captured_at': fixture.EOD.isoformat(), 'orders_possible': False}


def with_proof(doc):
    result = fixture.audit()
    result[TARGET].update(
        _verified_adjusted_ticker=TARGET,
        _verified_adjusted_history=deepcopy(doc['bars']),
        price_history_sha256=doc['source_history_sha256'],
        price_history_recovered_at=doc['source_captured_at'])
    return result


class HistoryManager:
    def __init__(self, target=None):
        self.target = target
        self.calls = []

    def fetch_daily_history(self, ticker, as_of, *, allow_short_history=False,
                            recover_nse=False):
        if not allow_short_history or not recover_nse:
            raise AssertionError('ORB must retain short history AND enable verified recovery')
        self.calls.append(ticker)
        return deepcopy(self.target) if ticker == TARGET and self.target else fixture.daily(ticker, as_of)


class IntradayRecoveryIntegrationTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.enterContext(patch.object(orb, 'trading_day', return_value=(True, 'synthetic')))
        self.enterContext(patch.object(orb, 'first_session', return_value=fixture.MORNING.date()))

    def build(self, *, manager=None, fetcher=None, eligibility=None, reload=False,
              as_attempt=False):
        kwargs = dict(now=fixture.EOD, manager=manager or HistoryManager(),
                      memberships=fixture.SYMBOLS, events=fixture.official_events())
        if not reload:
            kwargs['eligibility'] = fixture.audit() if eligibility is None else eligibility
        if fetcher is not None:
            kwargs['fetcher'] = fetcher
        fn = orb.attempt if as_attempt else orb.research
        return fn(self.root, fixture.TODAY, **kwargs)

    def archives(self):
        return sorted((self.root / orb.HISTORY / str(fixture.TODAY)).glob('*.json'))

    def test_default_manager_requests_recovery_and_still_checks_all_members(self):
        manager = HistoryManager()
        report = self.build(manager=manager)
        self.assertEqual(report['status'], 'READY')
        self.assertEqual(set(manager.calls), set(fixture.SYMBOLS) | {'^NIFTY500', '^INDIAVIX'})
        self.assertEqual(report['coverage']['checked'], 500)
        self.assertEqual(len(report['watchlist']), 25)

    def test_verified_recovered_history_can_enter_rank_without_relaxing_51_sessions(self):
        doc = recovered()
        report = self.build(manager=HistoryManager(doc), eligibility=with_proof(doc))
        self.assertEqual(report['status'], 'READY')
        self.assertEqual(report['history_sources'][TARGET]['provider'], 'NSE')
        self.assertEqual(report['history_sources'][TARGET]['bars'], 260)
        self.assertEqual(report['coverage']['source_failures'], 0)
        self.assertIn(TARGET, [row['ticker'] for row in report['watchlist']])
        self.assertEqual(orb.load(self.root, fixture.MORNING, fixture.SYMBOLS)['status'], 'READY')

    def test_newly_published_proof_is_reloaded_through_existing_validator(self):
        doc = recovered()
        with patch.object(orb, 'load_eligibility', side_effect=[fixture.audit(), with_proof(doc)]) as load:
            report = self.build(manager=HistoryManager(doc), reload=True)
        self.assertEqual(report['status'], 'READY')
        self.assertEqual(load.call_count, 2)
        self.assertEqual(load.call_args.kwargs['now'], fixture.EOD)

    def test_future_or_unavailable_proof_is_not_promoted_to_verified(self):
        doc = recovered()
        with patch.object(orb, 'load_eligibility', side_effect=[fixture.audit(), fixture.audit()]):
            report = self.build(manager=HistoryManager(doc), reload=True)
        self.assertEqual(report['status'], 'DATA_INCOMPLETE')
        self.assertEqual(report['watchlist'], [])
        self.assertEqual(report['source_failures'][TARGET], 'ORB_DAILY_RECOVERY_PROOF_MISMATCH')

    def test_recovered_label_alone_does_not_authorize_nse_history(self):
        report = self.build(manager=HistoryManager(recovered()))
        self.assertEqual(report['coverage']['source_failures'], 1)
        self.assertEqual(report['status'], 'DATA_INCOMPLETE')
        self.assertFalse(report['watchlist'])

    def test_altered_recovered_bar_hash_blocks_whole_watchlist(self):
        original = recovered()
        changed = deepcopy(original)
        changed['bars'][0]['volume'] += 1
        report = self.build(manager=HistoryManager(changed), eligibility=with_proof(original))
        self.assertEqual(report['source_failures'][TARGET], 'ORB_DAILY_RECOVERY_PROOF_MISMATCH')
        self.assertEqual(report['watchlist'], [])

    def test_mismatched_source_proof_digest_blocks_whole_watchlist(self):
        doc = recovered()
        flags = with_proof(doc)
        flags[TARGET]['price_history_sha256'] = '0' * 64
        report = self.build(manager=HistoryManager(doc), eligibility=flags)
        self.assertEqual(report['status'], 'DATA_INCOMPLETE')
        self.assertFalse(report['watchlist'])

    def test_recovered_series_still_requires_benchmark_session_alignment(self):
        doc = recovered()
        doc['bars'].pop(-4)
        doc['bars'].insert(0, {**doc['bars'][0], 'date': (fixture.TODAY-timedelta(days=260)).isoformat()})
        doc['source_history_sha256'] = hashlib.sha256(json.dumps(
            doc['bars'], sort_keys=True, allow_nan=False).encode()).hexdigest()
        report = self.build(manager=HistoryManager(doc), eligibility=with_proof(doc))
        self.assertEqual(report['status'], 'DATA_INCOMPLETE')
        self.assertFalse(report['watchlist'])

    def test_yahoo_fallback_is_never_a_recovered_official_watchlist(self):
        def unofficial(ticker, day):
            doc = fixture.daily(ticker, day)
            if ticker == TARGET:
                doc['provider'] = 'YAHOO'
            return doc
        report = self.build(fetcher=unofficial)
        self.assertEqual(report['source_failures'][TARGET], 'ORB_OFFICIAL_DAILY_HISTORY_UNAVAILABLE')
        self.assertEqual(report['status'], 'DATA_INCOMPLETE')
        self.assertEqual(report['watchlist'], [])

    def test_real_strategy_exclusion_remains_distinct_from_missing_data(self):
        def illiquid(ticker, day):
            doc = fixture.daily(ticker, day)
            if ticker == TARGET:
                for bar in doc['bars']:
                    bar['volume'] = 1
            return doc
        report = self.build(fetcher=illiquid)
        self.assertEqual(report['status'], 'READY')
        self.assertEqual(report['coverage']['source_failures'], 0)
        self.assertEqual(report['exclusions'][TARGET], 'ORB_STOCK_PRICE_TREND_OR_LIQUIDITY_EXCLUSION')
        self.assertNotIn(TARGET, [row['ticker'] for row in report['watchlist']])

    def test_provider_details_are_retained_without_private_payloads(self):
        token = secrets.token_urlsafe(32)
        def unavailable(ticker, day):
            doc = fixture.daily(ticker, day)
            if ticker == TARGET:
                doc.update(provider='YAHOO', attempts=[{
                    'source': 'UPSTOX', 'status': 'FAILED', 'reason': 'AUTH',
                    'Authorization': token, 'body': token}])
            return doc
        report = self.build(fetcher=unavailable)
        detail = report['source_failure_details'][TARGET]
        self.assertEqual(detail['provider_attempts'][0]['reason'], 'AUTH')
        self.assertNotIn(token, json.dumps(report))
        self.assertNotIn(token, self.archives()[0].read_text())

    def test_many_outages_keep_all_reasons_and_bound_detailed_diagnostics(self):
        def outage(ticker, day):
            if ticker in fixture.SYMBOLS:
                raise ValueError('synthetic offline source')
            return fixture.daily(ticker, day)
        report = self.build(fetcher=outage)
        self.assertEqual(report['coverage']['source_failures'], 500)
        self.assertEqual(len(report['source_failures']), 500)
        self.assertEqual(len(report['source_failure_details']), orb.MAX_FAILURE_DETAILS)
        self.assertIs(report['source_failure_details_truncated'], True)
        self.assertEqual(report['watchlist'], [])
        self.assertLessEqual((self.root / orb.FILE).stat().st_size, orb.MAX_BYTES)

    def test_retries_keep_both_incomplete_and_recovered_attempts_immutable(self):
        def outage(ticker, day):
            if ticker == TARGET:
                raise ValueError('synthetic missing source')
            return fixture.daily(ticker, day)
        first = self.build(fetcher=outage)
        old = {path: path.read_bytes() for path in self.archives()}
        second = self.build()
        self.assertEqual(first['status'], 'DATA_INCOMPLETE')
        self.assertEqual(second['status'], 'READY')
        self.assertEqual(len(self.archives()), 2)
        for path, raw in old.items():
            self.assertEqual(path.read_bytes(), raw)
        self.assertEqual(json.loads((self.root / orb.FILE).read_text())['status'], 'READY')

    def test_global_benchmark_failure_clears_latest_ready_and_keeps_old_archive(self):
        self.build()
        old = {path: path.read_bytes() for path in self.archives()}
        def wrong_benchmark(ticker, day):
            doc = fixture.daily(ticker, day)
            if ticker == '^NIFTY500':
                doc['provider'] = 'NSE'
            return doc
        report = self.build(fetcher=wrong_benchmark, as_attempt=True)
        self.assertEqual(report['status'], 'BLOCKED')
        self.assertIsNone(report['entry_date'])
        self.assertEqual(report['reason'], 'ORB_VERIFIED_UPSTOX_NIFTY500_VIX_REQUIRED')
        self.assertEqual(report['watchlist'], [])
        for path, raw in old.items():
            self.assertEqual(path.read_bytes(), raw)
        with self.assertRaises(orb.ORBGeminiError):
            orb.load(self.root, fixture.MORNING, fixture.SYMBOLS)

    def test_successful_refresh_does_not_touch_paper_ledger_or_staged_state(self):
        sentinel = self.root / 'trader/state/paper-lifecycle.json'
        sentinel.parent.mkdir(parents=True)
        raw = b'{"synthetic-preservation-fixture":true}'
        sentinel.write_bytes(raw)
        self.build()
        self.assertEqual(sentinel.read_bytes(), raw)

    def test_archive_directory_symlink_is_rejected_without_external_write(self):
        destination = self.root / 'outside'
        destination.mkdir()
        history = self.root / orb.HISTORY
        history.parent.mkdir(parents=True)
        try:
            history.symlink_to(destination, target_is_directory=True)
        except (OSError, NotImplementedError) as exc:
            if isinstance(exc, NotImplementedError) or getattr(exc, 'winerror', None) == 1314:
                self.skipTest('Windows symlink privilege unavailable')
            raise
        with self.assertRaisesRegex(orb.ORBGeminiError, 'SYMLINK'):
            self.build()
        self.assertEqual(list(destination.iterdir()), [])

    def test_manager_falls_back_to_verified_nse_before_unofficial_sources(self):
        doc = recovered()
        manager = mdm.MarketDataManager(root=self.root, now=fixture.EOD, audit_path=None)
        with patch.object(mdm, 'get_credential', side_effect=lambda name: 'synthetic-token' if name == 'UPSTOX_ANALYTICS_TOKEN' else ''), \
             patch('india_trader.intraday_sources.upstox_instrument', return_value='synthetic-key'), \
             patch('india_trader.intraday_sources.upstox_daily_bars', side_effect=ValueError('synthetic broker outage')), \
             patch.object(recovery, 'verified_nse_history', return_value=doc) as restore, \
             patch.object(manager, '_nse_daily', side_effect=AssertionError('short fallback must not replace verified recovery')), \
             patch('india_trader.swing_scan.yahoo_daily_history', side_effect=AssertionError('no unofficial fallback needed')):
            result = manager.fetch_daily_history(TARGET, fixture.TODAY,
                allow_short_history=True, recover_nse=True)
        self.assertEqual(result['provider'], 'NSE')
        self.assertEqual(result['source_history_sha256'], doc['source_history_sha256'])
        restore.assert_called_once()

    def test_recovery_never_turns_an_unverified_adjustment_flag_positive(self):
        doc = recovered()
        flags = with_proof(doc)
        flags[TARGET]['adjusted_prices_verified'] = False
        report = self.build(manager=HistoryManager(doc), eligibility=flags)
        self.assertEqual(report['exclusions'][TARGET], 'ORB_DATED_NSE_ELIGIBILITY_UNVERIFIED')
        self.assertNotIn(TARGET, [row['ticker'] for row in report['watchlist']])
        self.assertIs(flags[TARGET]['adjusted_prices_verified'], False)

    def test_recovery_preserves_the_independent_event_blackout(self):
        doc = recovered()
        events = fixture.official_events()
        events['stocks'][TARGET]['clear'] = False
        report = orb.research(self.root, fixture.TODAY, now=fixture.EOD,
            manager=HistoryManager(doc), memberships=fixture.SYMBOLS,
            eligibility=with_proof(doc), events=events)
        self.assertEqual(report['exclusions'][TARGET], 'ORB_FUTURE_EVENTS_UNVERIFIED_OR_BLOCKED')
        self.assertNotIn(TARGET, [row['ticker'] for row in report['watchlist']])

    def test_partial_reloaded_eligibility_blocks_instead_of_widening_universe(self):
        doc = recovered()
        partial = with_proof(doc)
        partial.pop('TEST000.NS')
        with patch.object(orb, 'load_eligibility', side_effect=[fixture.audit(), partial]):
            report = self.build(manager=HistoryManager(doc), reload=True)
        self.assertEqual(report['status'], 'DATA_INCOMPLETE')
        self.assertEqual(report['watchlist'], [])
        self.assertEqual(report['source_failures'][TARGET], 'ORB_DAILY_RECOVERY_ELIGIBILITY_UNAVAILABLE')

    def test_scanner_exposes_sanitized_preselection_failure_instead_of_only_class(self):
        from india_trader.market_engine import ContinuousMarketEngine
        self.build(fetcher=lambda ticker, day: (
            {**fixture.daily(ticker, day), 'provider': 'YAHOO'} if ticker == TARGET
            else fixture.daily(ticker, day)))
        engine = object.__new__(ContinuousMarketEngine)
        engine.settings = {'intraday_strategy_version': orb.PROFILE}
        engine.state_path = self.root / 'trader/state/market-engine.json'
        engine.state = {}
        with patch('india_trader.nifty500_universe.current_nifty500_master',
                   return_value=fixture.SYMBOLS):
            result = engine._premarket(fixture.MORNING)
        self.assertEqual(result['status'], 'BLOCKED')
        self.assertEqual(result['watchlist'], [])
        self.assertEqual(result['reason'], 'ORB_STALE_OR_CORRUPT_PRESELECTION')
        self.assertEqual(result['failure']['stage'], 'ORB_PRESELECTION')
        self.assertIn('cause', result['failure'])
