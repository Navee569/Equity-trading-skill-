"""Regression tests for Participation's one-shot verified stale-history recovery."""
from datetime import date, datetime
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import pandas as pd

from india_trader.core import IST
from india_trader.overnight_universe import (
    _publish_refreshed_history, _save_research_attempt,
)
from india_trader.participation_swing_runtime import collect
from india_trader.positional_evidence_recovery import EvidenceRecoveryError
from india_trader.strategy_contracts import PARTICIPATION


AS_OF = date(2026, 11, 25)
NOW = datetime(2026, 11, 26, 20, 0, tzinfo=IST)
TICKER = 'TEST.NS'


def provider_doc(close):
    return {
        'provider': 'UPSTOX',
        'orders_possible': False,
        'bars': [{
            'date': AS_OF.isoformat(), 'open': close, 'high': close + 1,
            'low': close - 1, 'close': close, 'volume': 100000,
        }],
    }


class ParticipationCacheRecoveryTests(unittest.TestCase):
    def _collect(self, normalizer_effect):
        stale = provider_doc(100)
        fresh = provider_doc(101)
        benchmark = provider_doc(200)
        members = {TICKER: 'INE123A01001'}
        audit = {TICKER: {'adjusted_prices_verified': True, 'sector': 'TECH'}}
        refresh = Mock(return_value=fresh)
        writer = Mock()

        def fetch(ticker, as_of):
            return benchmark if ticker == '^NIFTY500' else stale

        frame = pd.DataFrame(index=pd.DatetimeIndex([pd.Timestamp(AS_OF)]))
        with patch('india_trader.nifty500_universe.current_nifty500_master',
                   return_value=members), \
             patch('india_trader.positional_eligibility.load', return_value=audit), \
             patch('india_trader.participation_swing_runtime.features',
                   return_value=object()), \
             patch('india_trader.swing_scan._validated_rows', return_value=frame), \
             patch('india_trader.positional_evidence_recovery.normalized_history',
                   side_effect=normalizer_effect), \
             patch('india_trader.participation_swing_runtime.screen_frames',
                   return_value={'risk_on': True, 'ranked': {}, 'signals': []}), \
             patch('india_trader.participation_swing_runtime.weekly_entry_day',
                   return_value=None):
            report = collect(
                [TICKER], root=Path('.'), now=NOW, as_of=AS_OF,
                paper_snapshot={
                    'active_strategy_version': PARTICIPATION,
                    'positions': {}, 'position_records': [], 'cash': 100000,
                },
                manager=object(), history_fetcher=fetch,
                history_refresher=refresh, history_cache_writer=writer,
            )
        return report, refresh, writer, stale, fresh

    def test_cached_close_disagreement_refreshes_once_then_passes_strict_check(self):
        stale, fresh = provider_doc(100), provider_doc(101)
        normalizer = Mock(side_effect=[
            EvidenceRecoveryError('PRICE_RECOVERY_LATEST_MARK_DISAGREES'),
            fresh['bars'],
        ])
        report, refresh, writer, cached_doc, fresh_doc = self._collect(normalizer)
        self.assertEqual(report['status'], 'SCANNED')
        self.assertTrue(report['universe_coverage']['complete'])
        self.assertEqual(report['universe_coverage']['valid'], 1)
        refresh.assert_called_once_with(TICKER, AS_OF)
        writer.assert_called_once_with(
            TICKER, AS_OF, cached_doc, fresh_doc,
            'PRICE_RECOVERY_LATEST_MARK_DISAGREES')

    def test_refreshed_close_must_still_pass_or_ticker_remains_excluded(self):
        mismatch = EvidenceRecoveryError('PRICE_RECOVERY_LATEST_MARK_DISAGREES')
        normalizer = Mock(side_effect=[mismatch, mismatch])
        report, refresh, writer, _, _ = self._collect(normalizer)
        self.assertEqual(report['status'], 'INCOMPLETE_UNIVERSE_RESEARCH_ONLY')
        self.assertFalse(report['universe_coverage']['complete'])
        self.assertEqual(report['skipped'], [{
            'ticker': TICKER, 'reason': 'PRICE_RECOVERY_LATEST_MARK_DISAGREES',
        }])
        refresh.assert_called_once_with(TICKER, AS_OF)
        writer.assert_not_called()

    def test_other_evidence_errors_do_not_trigger_refresh(self):
        normalizer = Mock(side_effect=EvidenceRecoveryError(
            'PRICE_RECOVERY_PROVENANCE_INVALID'))
        report, refresh, writer, _, _ = self._collect(normalizer)
        self.assertEqual(report['status'], 'INCOMPLETE_UNIVERSE_RESEARCH_ONLY')
        self.assertEqual(report['skipped'][0]['reason'],
                         'PRICE_RECOVERY_PROVENANCE_INVALID')
        refresh.assert_not_called()
        writer.assert_not_called()

    def test_cache_refresh_is_atomic_audited_and_keeps_original_backup(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            old, new = provider_doc(100), provider_doc(101)
            cache = root / 'TEST_NS.json'
            initial = {'ticker': TICKER, 'date': AS_OF.isoformat(),
                       'primary': {'provider': 'UPSTOX'}, 'history': old}
            cache.write_text(json.dumps(initial))
            changed = _publish_refreshed_history(
                root, TICKER, AS_OF, old, new,
                'PRICE_RECOVERY_LATEST_MARK_DISAGREES', NOW)
            self.assertTrue(changed)
            current = json.loads(cache.read_text())
            self.assertEqual(current['history'], new)
            self.assertEqual(current['history_refresh_audit']['reason'],
                             'PRICE_RECOVERY_LATEST_MARK_DISAGREES')
            backups = list(root.glob('*.bak'))
            self.assertEqual(len(backups), 1)
            self.assertEqual(json.loads(backups[0].read_text()), initial)
            self.assertFalse(_publish_refreshed_history(
                root, TICKER, AS_OF, old, new,
                'PRICE_RECOVERY_LATEST_MARK_DISAGREES', NOW))

    def test_cache_refresh_refuses_to_overwrite_a_concurrent_change(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            old, new, other = provider_doc(100), provider_doc(101), provider_doc(102)
            cache = root / 'TEST_NS.json'
            cache.write_text(json.dumps({
                'ticker': TICKER, 'date': AS_OF.isoformat(),
                'history': other,
            }))
            with self.assertRaisesRegex(ValueError,
                                        'HISTORY_REFRESH_CACHE_CHANGED_DURING_RETRY'):
                _publish_refreshed_history(
                    root, TICKER, AS_OF, old, new,
                    'PRICE_RECOVERY_LATEST_MARK_DISAGREES', NOW)

    def test_latest_attempt_preserves_rejected_ticker_reason(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            report_path = root / 'research' / 'swing.json'
            report_path.parent.mkdir()
            report = {
                'status': 'INCOMPLETE_UNIVERSE_RESEARCH_ONLY',
                'as_of': AS_OF.isoformat(),
                'reason': 'PARTICIPATION_VERIFIED_PEER_INPUTS_MISSING',
                'skipped': [{'ticker': TICKER,
                             'reason': 'PRICE_RECOVERY_LATEST_MARK_DISAGREES'}],
                'source_quality': {},
                'orders_possible': False,
            }
            _save_research_attempt(report_path, report, AS_OF, NOW)
            attempt = json.loads(
                report_path.with_name('swing-latest-attempt.json').read_text())
            self.assertEqual(attempt['skipped'], report['skipped'])
            self.assertEqual(attempt['source_quality_count'], 0)


if __name__ == '__main__':
    unittest.main()
