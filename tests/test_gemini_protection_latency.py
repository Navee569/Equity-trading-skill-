"""Gemini monitor outcomes survive bounded telemetry persistence and reporting."""
from datetime import datetime, timezone
from tempfile import TemporaryDirectory
import unittest
from india_trader import protection_latency as latency


class GeminiLatencyTests(unittest.TestCase):
    def row(self, strategy, outcome, filled=False):
        at = '2026-11-02T10:30:00+05:30'
        return dict(strategy=strategy, ticker='SIM000.NS', provider='UPSTOX',
                    clock_mode='REPLAY_CLOCK', outcome=outcome,
                    observation_at=at, modeled_fill_at=at if filled else None,
                    credential='MUST_NOT_PERSIST', price=123.45)

    def test_gemini_outcomes_persist_without_sensitive_fields(self):
        outcomes = {
            'swing': ('DAILY_CLOSE_ONLY_MONITORING', 'DONCHIAN_EXIT_PAPER_FILL',
                      'DONCHIAN_EXIT_LIQUIDITY_PENDING',
                      'DONCHIAN_EXIT_EVIDENCE_UNAVAILABLE',
                      'SWING_CATASTROPHE_THRESHOLD_MISSING',
                      'CROSS_VERSION_EXIT_REQUIRES_REVIEW',
                      'CATASTROPHE_ALREADY_RECORDED_REVIEW'),
            'positional': ('EOD_ONLY_MONITORING', 'EOD_ONLY_QUOTE_UNAVAILABLE',
                           'WAIT_VERIFIED_10_11_EXIT_WINDOW',
                           'SIMULATED_EOD_EXIT_FILL', 'EOD_EXIT_PENDING'),
        }
        with TemporaryDirectory() as root:
            for strategy, names in outcomes.items():
                rows = [self.row(strategy, name) for name in names]
                self.assertEqual(latency.append_rows(root, strategy, rows), len(rows))
                stored = latency._base(root, strategy).read_text()
                self.assertNotIn('MUST_NOT_PERSIST', stored)
                self.assertNotIn('price', stored)
            report = latency.report(root, now=datetime(2026, 11, 2, 12, tzinfo=timezone.utc))
            self.assertEqual(report['samples'], 12)
            self.assertEqual(report['invalid_rows'], 0)
            self.assertEqual(report['live_measurements'], 0)
            self.assertEqual(report['synthetic_replay_measurements'], 12)

    def test_gemini_fill_timestamps_contribute_to_rollup(self):
        rows = [self.row('swing', 'DONCHIAN_EXIT_PAPER_FILL', True),
                self.row('positional', 'SIMULATED_EOD_EXIT_FILL', True)]
        all_rows = next(g for g in latency.summarize(rows) if g['dimension'] == 'all')
        self.assertEqual(all_rows['with_modeled_fill'], 2)

    def test_unknown_outcome_still_rejected(self):
        with TemporaryDirectory() as root:
            with self.assertRaises(ValueError):
                latency.append_rows(root, 'swing', [self.row('swing', 'MADE_UP_STATE')])
            self.assertFalse(latency._base(root, 'swing').exists())
