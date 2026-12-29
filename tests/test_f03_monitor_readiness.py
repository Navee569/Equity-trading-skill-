"""F-03 readiness versus liveness regression suite; deferred to Codex."""
from datetime import datetime, timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from contextlib import redirect_stdout, redirect_stderr
from io import StringIO
from unittest.mock import patch

from india_trader.core import IST
from india_trader import swing_protection, positional_protection
from india_trader.overnight_paper import OvernightError, initialize
from india_trader.overnight_monitor_readiness import assess

DAY = datetime(2026, 11, 5, 11, 0, 20, tzinfo=IST)
WEEKEND = datetime(2026, 11, 7, 11, 0, 20, tzinfo=IST)


class MonitorReadinessF03(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / 'trader/state').mkdir(parents=True)

    def save_heartbeat(self, strategy='swing', now=DAY, status='MONITOR_OK',
                       alerts=None, pending=None, account=True):
        if account:
            initialize(self.root, strategy, 100_000, now=now)
        doc = {'status': status, 'strategy': strategy,
               'portfolio_id': 'overnight-' + strategy,
               'paper_only': True, 'orders_possible': False,
               'at': now.isoformat(), 'alerts': alerts or [],
               'pending_exits': pending or [], 'positions_seen': 1}
        path = swing_protection._status_path(self.root, strategy)
        path.write_text(json.dumps(doc), encoding='utf-8')
        return path

    def test_healthy_active_monitor_passes_both_checks(self):
        self.save_heartbeat()
        self.assertEqual(swing_protection.health(self.root, now=DAY)['liveness'], 'ALIVE')
        self.assertEqual(swing_protection.readiness(self.root, now=DAY)['readiness'], 'READY')

    def test_degraded_monitor_is_live_but_not_ready(self):
        self.save_heartbeat(status='MONITOR_DEGRADED', alerts=[{'ticker': 'A.NS'}])
        self.assertEqual(swing_protection.health(self.root, now=DAY)['readiness'],
                         'DEGRADED')
        with self.assertRaisesRegex(OvernightError, 'NOT_READY'):
            swing_protection.readiness(self.root, now=DAY)

    def test_observation_only_status_requires_fresh_published_window_proof(self):
        self.save_heartbeat(status='MONITOR_OBSERVING')
        self.assertEqual(swing_protection.health(self.root, now=DAY)['readiness'],
                         'DEGRADED')
        with self.assertRaises(OvernightError):
            swing_protection.readiness(self.root, now=DAY)

    def test_pending_sell_is_not_ready_even_if_status_says_ok(self):
        self.save_heartbeat(pending=[{'ticker': 'A.NS', 'remaining': 3}])
        with self.assertRaises(OvernightError):
            swing_protection.readiness(self.root, now=DAY)

    def test_status_market_closed_during_open_market_is_unready(self):
        self.save_heartbeat(status='MARKET_CLOSED')
        with self.assertRaises(OvernightError):
            swing_protection.readiness(self.root, now=DAY)

    def test_weekend_market_closed_is_ready_off_session(self):
        self.save_heartbeat(now=WEEKEND, status='MARKET_CLOSED')
        self.assertEqual(swing_protection.readiness(self.root, now=WEEKEND)['readiness'],
                         'READY_OFF_SESSION')

    def test_uninitialized_account_is_idle_not_falsely_active(self):
        self.save_heartbeat(status='ACCOUNT_NOT_INITIALIZED', account=False)
        self.assertEqual(swing_protection.readiness(self.root, now=DAY)['readiness'],
                         'IDLE_UNCONFIGURED')

    def test_uninitialized_status_when_ledger_exists_is_degraded(self):
        self.save_heartbeat(status='ACCOUNT_NOT_INITIALIZED')
        with self.assertRaises(OvernightError):
            swing_protection.readiness(self.root, now=DAY)

    def test_outdated_heartbeat_fails_liveness_and_readiness(self):
        self.save_heartbeat(now=DAY-timedelta(minutes=6))
        with self.assertRaises(OvernightError):
            swing_protection.health(self.root, now=DAY)
        with self.assertRaises(OvernightError):
            swing_protection.readiness(self.root, now=DAY)

    def test_portfolio_identity_mismatch_rejected(self):
        p = self.save_heartbeat()
        obj = json.loads(p.read_text())
        obj['portfolio_id'] = 'overnight-positional'
        p.write_text(json.dumps(obj))
        with self.assertRaises(OvernightError):
            swing_protection.health(self.root, now=DAY)

    def test_positional_status_isolated_from_swing(self):
        self.save_heartbeat(strategy='positional')
        self.assertEqual(positional_protection.health(self.root, now=DAY)['readiness'],
                         'READY')
        with self.assertRaises(OvernightError):
            swing_protection.health(self.root, now=DAY)

    def test_both_cli_modes_report_different_process_exit(self):
        self.save_heartbeat(status='MONITOR_DEGRADED')
        # The CLI uses the wall clock by default; freeze it to this fixture.
        with patch("india_trader.swing_protection._clock", return_value=DAY), \
             redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            healthy = swing_protection.main(['health', '--root', str(self.root)])
            not_ready = swing_protection.main(['ready', '--root', str(self.root)])
        self.assertEqual(healthy, 0)
        self.assertEqual(not_ready, 2)

    def test_invalid_ledger_still_reports_process_alive_but_not_ready(self):
        self.save_heartbeat()
        ledger = self.root / 'trader/state/overnight/swing/ledger.json'
        ledger.write_text('{"paper_only":true}', encoding='utf-8')
        status = swing_protection.health(self.root, now=DAY)
        self.assertEqual(status['liveness'], 'ALIVE')
        self.assertEqual(status['readiness'], 'DEGRADED')
        self.assertEqual(status['readiness_reason'],
                         'UNVERIFIABLE_OVERNIGHT_RISK_EVIDENCE')
        with self.assertRaisesRegex(OvernightError, 'NOT_READY'):
            swing_protection.readiness(self.root, now=DAY)

    def test_unknown_risk_status_does_not_report_ready(self):
        self.save_heartbeat(status='UNRECOGNIZED')
        self.assertEqual(swing_protection.health(self.root, now=DAY)['readiness'],
                         'DEGRADED')
        with self.assertRaises(OvernightError):
            swing_protection.readiness(self.root, now=DAY)

    def test_compose_uses_readiness_for_both_monitor_services(self):
        # Codex runs this from the repository root after application.
        content = Path('compose.yaml').read_text(encoding='utf-8')
        self.assertIn('"swing-protection", "ready"', content)
        self.assertIn('"positional-protection", "ready"', content)
