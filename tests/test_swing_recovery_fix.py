"""Regression tests for the fail-closed swing-recovery and overnight-health patch.

from tests.nifty500_fixture import allow_synthetic_nifty500
Copy into your repo's tests/test_swing_recovery_fix.py and run:
python -m unittest tests.test_swing_recovery_fix -v

These tests use fake screening results: they make NO network requests or paper orders.
"""
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from india_trader.core import IST
from india_trader.deployment import DeploymentError, worker_health
from india_trader.overnight_paper import initialize, _path as ledger_path
from india_trader.overnight_settings import DEFAULT
from india_trader.overnight_universe import once, _members


class SwingRecoveryRegressionTests(unittest.TestCase):
    def setUp(self):
        allow_synthetic_nifty500(self, overnight_members=True)

    def _fixture(self, day='2026-11-05'):
        td = tempfile.TemporaryDirectory(dir=Path.cwd())
        self.addCleanup(td.cleanup)
        root = Path(td.name)
        (root / 'trader/settings').mkdir(parents=True)
        (root / 'trader/universe.txt').write_text('TEST.NS\n')
        config = {**DEFAULT, 'universe_enabled': True, 'automation_enabled': True,
                  'swing': {**DEFAULT['swing'], 'enabled': True}}
        (root / 'trader/settings/overnight_automation.json').write_text(json.dumps(config))
        at = datetime(2026, 11, 6, 7, 0, tzinfo=IST)
        initialize(root, 'swing', 100_000, now=at)
        members = _members(root)
        assert members == ['TEST.NS'], members
        manifest_path = root / 'trader/state/overnight/universe' / day / 'manifest.json'
        manifest_path.parent.mkdir(parents=True)
        manifest = {'date': day, 'universe_sha256': hashlib.sha256('\n'.join(members).encode()).hexdigest(),
                    'total': len(members), 'completed': ['TEST.NS'], 'excluded': {},
                    'status': 'COMPLETE', 'staging': {'swing': 'SCREEN_STALE_BENCHMARK_NO_NEW_BUYS'},
                    'orders_possible': False}
        manifest_path.write_text(json.dumps(manifest))
        # A completed ticker checkpoint must have a saved history artifact.
        # The benchmark itself is mocked independently in these recovery tests.
        bar = {'date': day, 'open': 100, 'high': 101, 'low': 99,
               'close': 100, 'volume': 100000}
        saved = {'ticker': 'TEST.NS', 'date': day, 'primary': {
                 'provider': 'UPSTOX', 'entry_ready': False,
                 'orders_possible': False, 'bars': [bar]}, 'history': [bar]}
        (manifest_path.parent / 'TEST_NS.json').write_text(json.dumps(saved))
        return root, at, manifest_path

    def _screen(self, as_of, status='SCANNED'):
        return {'status': status, 'as_of': as_of if status != 'BLOCKED' else None,
                'signals': [], 'reason': 'BENCHMARK_UNAVAILABLE_OR_INVALID' if status == 'BLOCKED' else None,
                'regime': None, 'orders_possible': False}

    def test_recovered_benchmark_rescreens_legacy_complete_manifest_without_orders(self):
        root, at, manifest_path = self._fixture()
        ledger = ledger_path(root, 'swing').read_bytes()
        with patch('india_trader.overnight_universe.swing_scan.screen_swing',
                   return_value=self._screen('2026-11-05')) as screen, \
             patch('india_trader.overnight_universe.stage') as stage:
            result = once(root, now=at, manager=object(),
                          history_fetcher=lambda *_: [], research_only=True, swing_only=True)
        self.assertEqual(result['status'], 'COMPLETE')
        self.assertEqual(result['staging']['swing'], 'RESEARCH_ONLY_NO_PAPER_ORDERS')
        self.assertEqual(screen.call_count, 1)
        stage.assert_not_called()
        self.assertEqual(ledger_path(root, 'swing').read_bytes(), ledger)

    def test_benchmark_failure_remains_retryable_and_recovery_keeps_cache(self):
        root, at, manifest_path = self._fixture()
        with patch('india_trader.overnight_universe.swing_scan.screen_swing',
                   side_effect=[self._screen(None, status='BLOCKED'),
                                self._screen('2026-11-05')]) as screen, \
             patch('india_trader.overnight_universe.stage') as stage:
            first = once(root, now=at, manager=object(),
                         history_fetcher=lambda *_: [], research_only=True, swing_only=True)
            self.assertEqual(first['status'], 'SCREEN_BLOCKED')
            self.assertEqual(json.loads(manifest_path.read_text())['completed'], ['TEST.NS'])
            second = once(root, now=at + timedelta(minutes=15), manager=object(),
                          history_fetcher=lambda *_: [], research_only=True, swing_only=True)
        self.assertEqual(second['status'], 'COMPLETE')
        self.assertEqual(screen.call_count, 2)
        stage.assert_not_called()

    def test_historical_research_cannot_stage_backdated_paper_buy(self):
        root, at, manifest_path = self._fixture('2026-11-04')
        ledger = ledger_path(root, 'swing').read_bytes()
        with patch('india_trader.overnight_universe.swing_scan.screen_swing',
                   return_value=self._screen('2026-11-04')), \
             patch('india_trader.overnight_universe.stage') as stage:
            result = once(root, now=at, manager=object(),
                          history_fetcher=lambda *_: [], research_only=False,
                          swing_only=True, as_of='2026-11-04')
        self.assertEqual(result['status'], 'COMPLETE')
        self.assertEqual(result['staging']['swing'], 'HISTORICAL_RESEARCH_ONLY_NO_PAPER_ORDERS')
        stage.assert_not_called()
        self.assertEqual(ledger_path(root, 'swing').read_bytes(), ledger)

    def test_overnight_heartbeat_allows_15_minute_schedule_but_not_41_minute_stall(self):
        last = datetime(2026, 11, 6, 1, 0, tzinfo=timezone.utc)
        statuses = {'overnight': {'at': last.isoformat(),
                                  'status': 'OVERNIGHT_CYCLE_OK',
                                  'consecutive_failures': 0}}
        with patch('india_trader.deployment.status', return_value=statuses):
            self.assertEqual(worker_health(Path('.'), 'overnight',
                             now=last + timedelta(minutes=16))['status'], 'OVERNIGHT_CYCLE_OK')
            with self.assertRaises(DeploymentError):
                worker_health(Path('.'), 'overnight', now=last + timedelta(minutes=41))


if __name__ == '__main__':
    unittest.main()
