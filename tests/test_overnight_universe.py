"""The midnight pass saves each symbol and never stages a partial ranking."""
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import shutil
import pandas as pd

from tests.nifty500_fixture import allow_synthetic_nifty500
from india_trader.core import IST
from india_trader.overnight_universe import once
from india_trader.overnight_universe import _refresh_credentials
from india_trader.provider_credentials import save_credential
from india_trader.overnight_settings import DEFAULT
from india_trader.overnight_paper import initialize
from india_trader.overnight_paper import _path as ledger_path
from india_trader import overnight_paper
from tests.test_step5_swing_daily import FakeManager, fetch_source
from tests.test_step9_ai_and_api import FakeReviewAdapter
from tests.test_step6_positional import Manager as PositionalManager, historical_source
from tests.test_step8_overnight import (NextDayFeed, NAME, SETTLE_TIME,
                                       SECOND_TIME, SECOND_DAY)


def finish_paper_roundtrip(root, strategy):
    ledger = json.loads(ledger_path(root, strategy).read_text())
    buy = next(a for b in ledger['overnight_batches'] for a in b['actions']
               if a['side'] == 'BUY')
    price = buy['reference_close']
    filled = overnight_paper.settle(root, strategy,
        manager=NextDayFeed({NAME: price}), now=SETTLE_TIME)
    assert filled['status'] == 'SETTLED' and any(
        f['side'] == 'BUY' for f in filled['fills']), filled
    stop_check = overnight_paper.monitor_eod(root, strategy,
        manager=NextDayFeed({NAME: price * .60}, day=SECOND_DAY),
        now=SECOND_TIME)
    assert stop_check['status'] == 'STOP_EXITS_STAGED', stop_check
    class ThirdDayFeed(NextDayFeed):
        def fetch_daily(self, ticker, end_day=None):
            doc = super().fetch_daily(ticker, end_day=end_day)
            p = price * .59
            doc['bars'].append({'date': '2026-11-06', 'open': p,
                'high': p * 1.01, 'low': p * .99, 'close': p,
                'volume': 5_000_000})
            return doc
    sold = overnight_paper.settle(root, strategy,
        manager=ThirdDayFeed({NAME: price * .60}, day=SECOND_DAY),
        now=datetime(2026, 11, 6, 19, tzinfo=IST))
    assert sold['status'] == 'SETTLED' and any(
        f['side'] == 'SELL' for f in sold['fills']), sold
    final = json.loads(ledger_path(root, strategy).read_text())
    assert not final['positions'] and final['trades'], final


class Provider:
    def __init__(self):
        self.calls = []

    def fetch_daily(self, ticker, end_day=None):
        self.calls.append(ticker)
        return {'provider': 'UPSTOX', 'orders_possible': False,
                'entry_ready': False, 'bars': []}


class UniversePassTests(unittest.TestCase):
    def setUp(self):
        allow_synthetic_nifty500(self, overnight_members=True)

    def test_gemini_resume_replaces_fallback_and_preserves_screen_coverage(self):
        from india_trader.overnight_paper import activate_swing_donchian
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as folder:
            root = Path(folder)
            (root / 'trader/settings').mkdir(parents=True)
            (root / 'trader/universe.txt').write_text('TEST.NS\n')
            (root / 'trader/settings/overnight_automation.json').write_text(json.dumps({
                **DEFAULT, 'universe_enabled': True, 'automation_enabled': True,
                'ai_veto_enabled': False,
                'swing': {**DEFAULT['swing'], 'enabled': True}}))
            now = datetime(2026, 11, 4, 0, 30, tzinfo=IST)
            initialize(root, 'swing', 500000, now=now)
            activate_swing_donchian(root, now=now)
            row = {'date': '2026-11-03', 'open':100, 'high':102,
                   'low':99, 'close':101, 'volume':100000}
            providers = iter(('NSE+YAHOO', 'UPSTOX'))
            fetched = []
            def history(ticker, day):
                provider = next(providers)
                fetched.append(provider)
                return {'provider':provider, 'bars':[row]}
            def screen(*args, **kwargs):
                provider = kwargs['history_fetcher']('TEST.NS', now.date().replace(day=3))['provider']
                valid = int(provider == 'UPSTOX')
                return {'status':'SCANNED' if valid else 'INCOMPLETE_UNIVERSE_RESEARCH_ONLY',
                        'as_of':'2026-11-03', 'signals':[],
                        'universe_coverage':{'total':1,'valid':valid,'excluded':1-valid,
                                             'complete':bool(valid),'paper_staging_eligible':bool(valid)}}
            with patch('india_trader.overnight_universe.swing_scan.screen_swing', side_effect=screen):
                for expected in (False, True, True):
                    once(root, now=now, manager=Provider(), history_fetcher=history,
                         research_only=True, swing_only=True)
                    report = json.loads((root / 'trader/state/overnight/research/swing.json').read_text())
                    self.assertEqual(report['universe_coverage']['complete'], expected)
                    self.assertEqual(report['universe_coverage']['paper_staging_eligible'], expected)
            self.assertEqual(fetched, ['NSE+YAHOO', 'UPSTOX'])
            self.assertEqual(json.loads(ledger_path(root, 'swing').read_text())['overnight_batches'], [])

    def test_research_only_swing_pass_writes_report_without_paper_batch(self):
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as folder:
            root = Path(folder)
            (root / 'trader/settings').mkdir(parents=True)
            (root / 'trader/universe.txt').write_text('TEST.NS\n')
            settings = {**DEFAULT, 'universe_enabled': True,
                        'automation_enabled': True,
                        'swing': {**DEFAULT['swing'], 'enabled': True}}
            (root / 'trader/settings/overnight_automation.json').write_text(json.dumps(settings))
            at = datetime(2026, 11, 4, 0, 30, tzinfo=IST)
            initialize(root, 'swing', 500000, now=at)
            result = once(root, now=at, manager=FakeManager(),
                          history_fetcher=fetch_source(), research_only=True,
                          swing_only=True)
            self.assertEqual(result['status'], 'COMPLETE')
            self.assertEqual(result['staging']['swing'], 'RESEARCH_ONLY_NO_PAPER_ORDERS')
            self.assertTrue((root / 'trader/state/overnight/research/swing.json').is_file())
            self.assertEqual(json.loads(ledger_path(root, 'swing').read_text())['overnight_batches'], [])
            self.assertFalse((root / 'trader/state/overnight/research/positional.json').exists())

    def test_blocked_swing_retry_preserves_last_good_research_and_exposes_attempt(self):
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as folder:
            root = Path(folder)
            (root / 'trader/settings').mkdir(parents=True)
            (root / 'trader/universe.txt').write_text('TEST.NS\\n'.replace('\\n', '\n'))
            (root / 'trader/settings/overnight_automation.json').write_text(
                json.dumps({**DEFAULT, 'universe_enabled': True}))
            now = datetime(2026, 11, 4, 0, 30, tzinfo=IST)
            initialize(root, 'swing', 500000, now=now)
            original = once(root, now=now, manager=FakeManager(),
                            history_fetcher=fetch_source(),
                            research_only=True, swing_only=True)
            self.assertEqual(original['status'], 'COMPLETE')
            saved_path = root / 'trader/state/overnight/research/swing.json'
            original_bytes = saved_path.read_bytes()
            blocked = {
                'status': 'BLOCKED', 'as_of': None,
                'reason': 'BENCHMARK_UNAVAILABLE_OR_INVALID',
                'benchmark_error_category': 'FeedUnavailable',
                'benchmark_provider_attempts': [
                    {'source': 'UPSTOX', 'status': 'FAILED', 'reason': 'HTTP'}],
                'orders_possible': False,
            }
            with patch('india_trader.overnight_universe.swing_scan.screen_swing',
                       return_value=blocked):
                retry = once(root, now=now, manager=FakeManager(),
                             history_fetcher=fetch_source(),
                             research_only=True, swing_only=True)
            self.assertEqual(retry['status'], 'SCREEN_BLOCKED')
            self.assertEqual(saved_path.read_bytes(), original_bytes)
            attempt = json.loads((saved_path.parent /
                                  'swing-latest-attempt.json').read_text())
            self.assertIs(attempt['orders_possible'], False)
            self.assertIs(attempt['paper_only'], True)
            self.assertEqual(attempt['requested_session'], '2026-11-03')
            self.assertEqual(attempt['status'], 'BLOCKED')
            self.assertEqual(attempt['benchmark_error_category'], 'FeedUnavailable')
            self.assertEqual(attempt['benchmark_provider_attempts'][0]['source'],
                             'UPSTOX')
            self.assertEqual(attempt['universe_coverage']['valid'], 1)
            self.assertEqual(json.loads(ledger_path(root, 'swing').read_text())
                             ['overnight_batches'], [])

    def test_worker_refreshes_dashboard_data_token_between_passes(self):
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as folder, \
                patch('india_trader.overnight_universe._BASE_CREDENTIAL_ENV', {}), \
                patch.dict(os.environ, {}, clear=True):
            root = Path(folder)
            at = datetime(2026, 11, 4, 0, 30, tzinfo=IST)
            first = 'example-read-only-analytics-token'
            second = 'replacement-read-only-analytics-token'
            save_credential(root, 'upstox', {'analytics_token': first})
            _refresh_credentials(root, at)
            self.assertEqual(os.environ['UPSTOX_ANALYTICS_TOKEN'], first)
            save_credential(root, 'upstox', {'analytics_token': second})
            _refresh_credentials(root, at)
            self.assertEqual(os.environ['UPSTOX_ANALYTICS_TOKEN'], second)

    def test_positional_full_pass_ai_off_select_and_reject(self):
        for mode, decision, expected in ((False, None, True),
                                         (True, 'SELECT', True),
                                         (True, 'REJECT', False)):
            with self.subTest(ai_enabled=mode, decision=decision), \
                    tempfile.TemporaryDirectory(dir=Path.cwd()) as folder:
                root = Path(folder)
                (root / 'trader/settings').mkdir(parents=True)
                (root / 'examples').mkdir()
                source = Path(__file__).resolve().parents[1] / 'examples'
                for name in ('ai_committee_config.json', 'paper_lifecycle_config.json'):
                    shutil.copyfile(source / name, root / 'examples' / name)
                (root / 'trader/universe.txt').write_text('TEST.NS\n')
                settings = {**DEFAULT, 'universe_enabled': True,
                            'automation_enabled': True, 'ai_veto_enabled': mode,
                            'positional': {**DEFAULT['positional'], 'enabled': True,
                                           'review_weekday': 1}}
                (root / 'trader/settings/overnight_automation.json').write_text(json.dumps(settings))
                now = datetime(2026, 11, 4, 0, 30, tzinfo=IST)
                initialize(root, 'positional', 500000, now=now)
                adapter = FakeReviewAdapter(decision) if mode else None
                result = once(root, now=now, manager=PositionalManager(),
                              history_fetcher=historical_source(), ai_adapter=adapter)
                self.assertEqual(result['status'], 'COMPLETE')
                ledger = json.loads(ledger_path(root, 'positional').read_text())
                buys = [action for batch in ledger['overnight_batches']
                        if batch['status'] == 'STAGED'
                        for action in batch['actions'] if action['side'] == 'BUY']
                self.assertEqual(bool(buys), expected)
                if expected:
                    finish_paper_roundtrip(root, 'positional')
                if mode:
                    self.assertIn('AI4', adapter.calls)

    def test_swing_full_pass_ai_off_select_and_reject(self):
        for mode, decision, expected in ((False, None, True),
                                         (True, 'SELECT', True),
                                         (True, 'REJECT', False)):
            with self.subTest(ai_enabled=mode, decision=decision), \
                    tempfile.TemporaryDirectory(dir=Path.cwd()) as folder:
                root = Path(folder)
                (root / 'trader/settings').mkdir(parents=True)
                (root / 'examples').mkdir()
                source = Path(__file__).resolve().parents[1] / 'examples'
                for name in ('ai_committee_config.json', 'paper_lifecycle_config.json'):
                    shutil.copyfile(source / name, root / 'examples' / name)
                (root / 'trader/universe.txt').write_text('TEST.NS\n')
                settings = {**DEFAULT, 'universe_enabled': True,
                            'automation_enabled': True, 'ai_veto_enabled': mode,
                            'swing': {**DEFAULT['swing'], 'enabled': True}}
                (root / 'trader/settings/overnight_automation.json').write_text(json.dumps(settings))
                now = datetime(2026, 11, 4, 0, 30, tzinfo=IST)
                initialize(root, 'swing', 500000, now=now)
                adapter = FakeReviewAdapter(decision) if mode else None
                result = once(root, now=now, manager=FakeManager(),
                              history_fetcher=fetch_source(), ai_adapter=adapter)
                self.assertEqual(result['status'], 'COMPLETE')
                ledger = json.loads(ledger_path(root, 'swing').read_text())
                self.assertEqual(bool(ledger['overnight_batches']), expected)
                if expected:
                    finish_paper_roundtrip(root, 'swing')
                if mode:
                    self.assertIn('AI4', adapter.calls)

    def test_completed_pass_runs_both_strategies_from_saved_history(self):
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as folder:
            root = Path(folder)
            (root / 'trader/settings').mkdir(parents=True)
            (root / 'trader/universe.txt').write_text('TCS.NS\n')
            settings = {**DEFAULT, 'universe_enabled': True,
                        'automation_enabled': True,
                        'swing': {**DEFAULT['swing'], 'enabled': True},
                        'positional': {**DEFAULT['positional'], 'enabled': True,
                                       'review_weekday': 1}}
            (root / 'trader/settings/overnight_automation.json').write_text(json.dumps(settings))
            now = datetime(2026, 11, 4, 0, 5, tzinfo=IST)
            initialize(root, 'swing', 500000, now=now)
            initialize(root, 'positional', 500000, now=now)
            days = pd.bdate_range(end='2026-11-03', periods=270)
            rows = [{'date': d.date().isoformat(), 'open': 100+i*.1,
                     'high': 101+i*.1, 'low': 99+i*.1,
                     'close': 100+i*.1, 'volume': 1000000}
                    for i, d in enumerate(days)]
            class CompleteProvider:
                def fetch_daily(self, ticker, end_day=None):
                    return {'provider': 'UPSTOX', 'orders_possible': False,
                            'entry_ready': False, 'bars': rows}
            result = once(root, now=now, manager=CompleteProvider(),
                          history_fetcher=lambda *_: rows)
            self.assertEqual(result['status'], 'COMPLETE')
            self.assertEqual(result['completed'], 1)
            self.assertTrue((root / 'trader/state/overnight/research/swing.json').is_file())
            self.assertTrue((root / 'trader/state/overnight/research/positional.json').is_file())

    def test_retries_one_stock_three_times_then_excludes_it_and_advances(self):
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as folder:
            root = Path(folder)
            (root / 'trader/settings').mkdir(parents=True)
            (root / 'trader/universe.txt').write_text('RELIANCE.NS\nTCS.NS\n')
            (root / 'trader/settings/overnight_automation.json').write_text(
                json.dumps({**DEFAULT, 'universe_enabled': True}))
            provider = Provider()
            original = provider.fetch_daily
            def flaky(ticker, end_day=None):
                if ticker == 'RELIANCE.NS':
                    provider.calls.append(ticker)
                    raise OSError('temporary feed failure')
                return original(ticker, end_day=end_day)
            provider.fetch_daily = flaky
            row = [{'date': '2026-11-03', 'open': 100, 'high': 101,
                    'low': 99, 'close': 100, 'volume': 1000}]
            def unavailable_history(ticker, cutoff):
                if ticker == 'RELIANCE.NS':
                    raise OSError('all history sources unavailable')
                return row
            at = datetime(2026, 11, 4, 0, 5, tzinfo=IST)
            with patch('india_trader.overnight_universe.clock_time.sleep'):
                result = once(root, now=at, manager=provider,
                              history_fetcher=unavailable_history)
            self.assertEqual(result['status'], 'INCOMPLETE_UNIVERSE')
            self.assertEqual(result['completed'], 1)
            self.assertEqual(result['excluded'], 1)
            self.assertEqual(provider.calls, ['TCS.NS'])
            # Next bounded pass retries just the failed ticker and must not
            # refetch the successful TCS cache.
            repaired = once(root, now=at, manager=provider,
                            history_fetcher=lambda *_: row)
            self.assertEqual(repaired['status'], 'COMPLETE')
            self.assertEqual(repaired['completed'], 2)
            self.assertEqual(repaired['excluded'], 0)
            self.assertEqual(provider.calls, ['TCS.NS', 'RELIANCE.NS'])

    def test_incomplete_universe_never_stages_paper_buy_or_sell(self):
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as folder:
            root = Path(folder)
            (root / 'trader/settings').mkdir(parents=True)
            (root / 'trader/universe.txt').write_text('RELIANCE.NS\nTCS.NS\n')
            (root / 'trader/settings/overnight_automation.json').write_text(
                json.dumps({**DEFAULT, 'universe_enabled': True}))
            now = datetime(2026, 11, 4, 0, 30, tzinfo=IST)
            initialize(root, 'swing', 500000, now=now)
            row = [{'date': '2026-11-03', 'open': 100, 'high': 101,
                    'low': 99, 'close': 100, 'volume': 1000}]
            def unavailable(ticker, _day):
                if ticker == 'RELIANCE.NS':
                    raise OSError('unavailable history')
                return row
            with patch('india_trader.overnight_universe.clock_time.sleep'), \
                 patch('india_trader.overnight_universe.stage') as stage:
                result = once(root, now=now, manager=Provider(),
                              history_fetcher=unavailable, swing_only=True)
            self.assertEqual(result['status'], 'INCOMPLETE_UNIVERSE')
            self.assertEqual(result['completed'], 1)
            self.assertEqual(result['excluded'], 1)
            stage.assert_not_called()
            report = json.loads((root /
                'trader/state/overnight/research/swing.json').read_text())
            self.assertEqual(report['universe_coverage'], {
                'total': 2, 'valid': 1, 'excluded': 1,
                'complete': False, 'paper_staging_eligible': False,
                'universe_sha256': hashlib.sha256(
                    'RELIANCE.NS\nTCS.NS'.encode()).hexdigest()})
            self.assertFalse(report['orders_possible'])
            self.assertEqual(json.loads(ledger_path(root, 'swing').read_text())
                             ['overnight_batches'], [])

    def test_incomplete_universe_saves_swing_research_without_staging(self):
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as folder:
            root = Path(folder)
            (root / 'trader/settings').mkdir(parents=True)
            (root / 'trader/universe.txt').write_text('TEST.NS\nFAIL.NS\n')
            (root / 'trader/settings/overnight_automation.json').write_text(
                json.dumps({**DEFAULT, 'universe_enabled': True}))
            now = datetime(2026, 11, 4, 0, 30, tzinfo=IST)
            initialize(root, 'swing', 500000, now=now)
            valid_history = fetch_source()
            def history(ticker, cutoff):
                if ticker == 'FAIL.NS':
                    raise OSError('history unavailable')
                return valid_history(ticker, cutoff)
            with patch('india_trader.overnight_universe.clock_time.sleep'), \
                 patch('india_trader.overnight_universe.stage') as stage:
                result = once(root, now=now, manager=FakeManager(),
                              history_fetcher=history, swing_only=True)
            self.assertEqual(result['status'], 'INCOMPLETE_UNIVERSE')
            self.assertEqual(result['staging']['swing'],
                             'INCOMPLETE_UNIVERSE_NO_PAPER_STAGING')
            report = json.loads((root /
                'trader/state/overnight/research/swing.json').read_text())
            self.assertEqual(report['status'], 'INCOMPLETE_UNIVERSE_RESEARCH_ONLY')
            self.assertEqual(report['as_of'], '2026-11-03')
            self.assertEqual(report['universe_coverage'], {
                'total': 2, 'valid': 1, 'excluded': 1,
                'complete': False, 'paper_staging_eligible': False,
                'universe_sha256': hashlib.sha256(
                    'FAIL.NS\nTEST.NS'.encode()).hexdigest()})
            stage.assert_not_called()

    def test_high_coverage_swing_subset_can_stage_paper_proposals(self):
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as folder:
            root = Path(folder)
            (root / 'trader/settings').mkdir(parents=True)
            members = [f'TEST{index:02d}.NS' for index in range(19)] + ['FAIL.NS']
            (root / 'trader/universe.txt').write_text('\n'.join(members) + '\n')
            (root / 'trader/settings/overnight_automation.json').write_text(
                json.dumps({**DEFAULT, 'universe_enabled': True}))
            now = datetime(2026, 11, 4, 0, 30, tzinfo=IST)
            initialize(root, 'swing', 500000, now=now)
            valid_history = fetch_source()
            def history(ticker, cutoff):
                if ticker == 'FAIL.NS':
                    raise OSError('history unavailable')
                return valid_history('^NSEI' if ticker == '^NSEI' else 'TEST.NS', cutoff)
            with patch('india_trader.overnight_universe.clock_time.sleep'):
                result = once(root, now=now, manager=FakeManager(),
                              history_fetcher=history, swing_only=True)
            self.assertEqual(result['status'], 'COMPLETE_WITH_EXCLUSIONS')
            self.assertEqual(result['staging']['swing'], 'STAGED')
            report = json.loads((root /
                'trader/state/overnight/research/swing.json').read_text())
            self.assertEqual(report['status'], 'SCANNED')
            self.assertEqual(report['universe_coverage'], {
                'total': 20, 'valid': 19, 'excluded': 1,
                'complete': False, 'paper_staging_eligible': True,
                'universe_sha256': hashlib.sha256(
                    '\n'.join(sorted(members)).encode()).hexdigest()})
            ledger = json.loads(ledger_path(root, 'swing').read_text())
            self.assertTrue(ledger['overnight_batches'])
            self.assertTrue(all(action['ticker'] != 'FAIL.NS'
                for batch in ledger['overnight_batches'] for action in batch['actions']))
            below_floor = {**report, 'universe_coverage':
                {'total': 20, 'valid': 18, 'excluded': 2, 'complete': False,
                 'paper_staging_eligible': False}}
            with self.assertRaisesRegex(overnight_paper.OvernightError,
                                        'INSUFFICIENT_SWING_UNIVERSE_COVERAGE'):
                overnight_paper.stage(root, 'swing', below_floor, now=now)

    def test_missing_completed_cache_file_is_refetched_not_marked_complete(self):
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as folder:
            root = Path(folder)
            (root / 'trader/settings').mkdir(parents=True)
            (root / 'trader/universe.txt').write_text('TCS.NS\n')
            (root / 'trader/settings/overnight_automation.json').write_text(
                json.dumps({**DEFAULT, 'universe_enabled': True}))
            row = [{'date': '2026-11-03', 'open': 100, 'high': 101,
                    'low': 99, 'close': 100, 'volume': 1000}]
            now = datetime(2026, 11, 4, 0, 30, tzinfo=IST)
            provider = Provider()
            first = once(root, now=now, manager=provider,
                         history_fetcher=lambda *_: row)
            self.assertEqual(first['status'], 'COMPLETE')
            cache = root / 'trader/state/overnight/universe/2026-11-03/TCS_NS.json'
            self.assertTrue(cache.is_file())
            cache.unlink()
            repaired = once(root, now=now, manager=provider,
                            history_fetcher=lambda *_: row)
            self.assertEqual(repaired['status'], 'COMPLETE')
            self.assertTrue(cache.is_file())
            self.assertEqual(provider.calls, ['TCS.NS', 'TCS.NS'])

    def test_duplicate_completed_checkpoint_is_rejected(self):
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as folder:
            root = Path(folder)
            (root / 'trader/settings').mkdir(parents=True)
            (root / 'trader/universe.txt').write_text('TCS.NS\n')
            (root / 'trader/settings/overnight_automation.json').write_text(
                json.dumps({**DEFAULT, 'universe_enabled': True}))
            row = [{'date': '2026-11-03', 'open': 100, 'high': 101,
                    'low': 99, 'close': 100, 'volume': 1000}]
            now = datetime(2026, 11, 4, 0, 30, tzinfo=IST)
            first = once(root, now=now, manager=Provider(),
                         history_fetcher=lambda *_: row)
            self.assertEqual(first['status'], 'COMPLETE')
            manifest = root / 'trader/state/overnight/universe/2026-11-03/manifest.json'
            doc = json.loads(manifest.read_text())
            doc['completed'].append('TCS.NS')
            manifest.write_text(json.dumps(doc))
            with self.assertRaisesRegex(ValueError, 'INVALID_UNIVERSE_CHECKPOINT'):
                once(root, now=now, manager=Provider(),
                     history_fetcher=lambda *_: row)

    def test_one_by_one_resume_without_partial_stage(self):
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as folder:
            root = Path(folder)
            (root / 'trader/settings').mkdir(parents=True)
            (root / 'trader/universe.txt').write_text('RELIANCE.NS\nTCS.NS\n')
            settings = {**DEFAULT, 'universe_enabled': True}
            (root / 'trader/settings/overnight_automation.json').write_text(json.dumps(settings))
            provider = Provider()
            now = datetime(2026, 11, 4, 0, 5, tzinfo=IST)
            row = [{'date': '2026-11-03', 'open': 100, 'high': 101,
                    'low': 99, 'close': 100, 'volume': 1000}]
            with patch('india_trader.overnight_universe.stage') as stage:
                first = once(root, now=now, max_symbols=1, manager=provider,
                             history_fetcher=lambda *_: row)
                self.assertEqual(first['status'], 'SCANNING')
                self.assertEqual(first['completed'], 1)
                stage.assert_not_called()
                second = once(root, now=now, max_symbols=1, manager=provider,
                              history_fetcher=lambda *_: row)
                self.assertEqual(second['status'], 'COMPLETE')
                self.assertEqual(second['completed'], 2)
                self.assertEqual(provider.calls, ['RELIANCE.NS', 'TCS.NS'])
                once(root, now=now, max_symbols=1, manager=provider,
                     history_fetcher=lambda *_: row)
                self.assertEqual(len(provider.calls), 2)
