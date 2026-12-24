"""Deferred paper-only preopen credential/audit cases; no network or live orders.

Added for later validation. Synthetic provider replies do not certify genuine
exchange evidence or deployment readiness. No real credential is a fixture.
"""
from contextlib import nullcontext
from copy import deepcopy
from datetime import timedelta
import importlib.util
import json
from pathlib import Path
import secrets
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from india_trader import provider_credentials as credentials
from india_trader import swing_corporate_adjust as audit
from india_trader.positional_upstox_actions import _download as real_download
from india_trader.positional_nse_actions import NSEActionError
from india_trader.strategy_contracts import stamp
from tests import test_swing_corporate_adjust_stage3 as fixtures


class PreopenCredentialAuditTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.secrets = self.root / 'mounted'
        self.secrets.mkdir()
        self.path = self.root / 'ledger.json'
        self.path.write_text('{}', encoding='utf-8')
        self.state = fixtures.paper()
        self.saved = []
        self.token = secrets.token_urlsafe(32)
        self.clock = fixtures.AT
        self.members = fixtures.PreopenWorkerAtomicityTests.member()
        self.nse = Mock(side_effect=lambda *args: self.quiet_nse())
        self.upstox = Mock(return_value={'status': 'success', 'data': []})
        for name, kwargs in (
                ('_path', {'return_value': self.path}),
                ('_load', {'side_effect': lambda *args: self.state}),
                ('_state_lock', {'side_effect': lambda *args: nullcontext()}),
                ('_save', {'side_effect': lambda _, state: self.saved.append(deepcopy(state))}),
                ('upstox_action_download', {'side_effect': self.upstox}),
                ('resolve_credentials', {'side_effect': self.resolve}),
                ('credential_status', {'side_effect': self.credential_status})):
            self.enterContext(patch.object(audit, name, **kwargs))

    def quiet_nse(self):
        return {'as_of': fixtures.AT.date().isoformat(), 'sha256': 'a' * 64,
                'stocks': {ticker: [] for ticker in self.members}}

    def resolve(self, root, *, compose_dir, now):
        self.assertEqual(compose_dir, '/run/secrets')
        return credentials.resolve_credentials(
            root, environ={}, compose_dir=self.secrets, now=now)

    def credential_status(self, root, *, compose_dir, now):
        self.assertEqual(compose_dir, '/run/secrets')
        return credentials.credential_status(
            root, environ={}, compose_dir=self.secrets, now=now)

    def mount(self, *, expires=None, token=None):
        (self.secrets / 'upstox_analytics_token').write_text(
            token or self.token, encoding='utf-8')
        if expires is not None:
            (self.secrets / 'upstox_analytics_expires_at').write_text(
                expires.isoformat(), encoding='utf-8')

    def run_worker(self, **kwargs):
        return audit.once(self.root, now=fixtures.AT, nse_fetch=self.nse,
                          official_members=self.members,
                          real_clock=lambda: self.clock, **kwargs)

    def assert_financial_unchanged(self, before):
        after = deepcopy(self.saved[-1])
        after.pop('swing_corporate_preopen', None)
        original = deepcopy(before)
        original.pop('swing_corporate_preopen', None)
        self.assertEqual(after, original)

    def add_second_holding(self):
        second = deepcopy(self.state['positions'][0])
        second.update(ticker='XYZ.NS', instrument_id='NSE:XYZ-EQ',
                      signal_id='SWINGE|test-batch|XYZ.NS')
        stamp(second, 'swing')
        self.state['positions'].append(second)
        order = deepcopy(self.state['orders'][0])
        order.update(id=second['signal_id'], ticker=second['ticker'],
                     signal_id=second['signal_id'])
        stamp(order, 'swing', source=second)
        self.state['orders'].append(order)
        event = deepcopy(self.state['events'][0])
        event.update(ticker=second['ticker'], order_id=second['signal_id'])
        stamp(event, 'swing', source=order)
        self.state['events'].append(event)
        self.state['cash_inr'] = 80000
        self.members['XYZ.NS'] = 'INE008A01013'

    def test_missing_secret_blocks_before_either_provider_is_called(self):
        before = deepcopy(self.state)
        result = self.run_worker()
        self.assertEqual(result['status'], 'BLOCKED_REVIEW_REQUIRED')
        self.assertEqual(result['reason'], 'CORPORATE_PROVIDER_TOKEN_MISSING')
        self.assertEqual(result['phase'], 'CREDENTIAL_RESOLUTION')
        self.nse.assert_not_called()
        self.upstox.assert_not_called()
        self.assert_financial_unchanged(before)

    def test_mounted_secret_reaches_upstox_and_quiet_day_is_fully_audited(self):
        self.mount()
        before = deepcopy(self.state)
        result = self.run_worker()
        self.assertEqual(result['status'], 'VERIFIED')
        self.upstox.assert_called_once_with(self.members['ABC.NS'], self.token)
        proof = self.saved[-1]['swing_corporate_preopen']
        self.assertEqual(proof['date'], fixtures.AT.date().isoformat())
        self.assertEqual(proof['checked_at'], fixtures.AT.isoformat())
        self.assertEqual(set(proof['upstox_sha256_by_ticker']), {'ABC.NS'})
        self.assertEqual(len(proof['upstox_sha256_by_ticker']['ABC.NS']), 64)
        self.assertNotIn(self.token, json.dumps([result, self.saved]))
        self.assert_financial_unchanged(before)

    def test_dashboard_credential_is_supported_when_no_mounted_secret_exists(self):
        credentials.save_credential(self.root, 'upstox', {'analytics_token': self.token})
        self.assertEqual(self.run_worker()['status'], 'VERIFIED')
        self.upstox.assert_called_once_with(self.members['ABC.NS'], self.token)

    def test_expired_secret_is_reported_and_never_sent(self):
        self.mount(expires=fixtures.AT - timedelta(seconds=1))
        result = self.run_worker()
        self.assertEqual(result['reason'], 'CORPORATE_PROVIDER_TOKEN_EXPIRED')
        self.nse.assert_not_called()
        self.upstox.assert_not_called()

    def test_malformed_secret_fails_closed_with_safe_detail(self):
        self.mount()
        (self.secrets / 'upstox_analytics_token').write_text('bad token', encoding='utf-8')
        result = self.run_worker()
        self.assertEqual(result['reason'], 'CORPORATE_PROVIDER_CREDENTIAL_INVALID')
        self.assertNotIn('bad token', json.dumps([result, self.saved]))
        self.upstox.assert_not_called()

    def test_newly_mounted_secret_is_reloaded_on_next_attempt(self):
        self.assertEqual(self.run_worker()['reason'], 'CORPORATE_PROVIDER_TOKEN_MISSING')
        self.mount()
        self.assertEqual(self.run_worker()['status'], 'VERIFIED')
        self.assertEqual(self.saved[-1]['swing_corporate_preopen']['status'], 'VERIFIED')

    def test_rotation_is_reloaded_before_each_held_stock_request(self):
        self.add_second_holding()
        self.mount()
        rotated = secrets.token_urlsafe(32)
        seen = []
        def fetch(isin, token):
            seen.append((isin, token))
            if len(seen) == 1:
                self.mount(token=rotated)
            return {'status': 'success', 'data': []}
        self.upstox.side_effect = fetch
        self.assertEqual(self.run_worker()['status'], 'VERIFIED')
        self.assertEqual([token for _, token in seen], [self.token, rotated])
        self.assertNotIn(rotated, json.dumps(self.saved))

    def test_expiry_during_nse_collection_is_rechecked_before_private_request(self):
        self.mount(expires=fixtures.AT + timedelta(seconds=1))
        def slow_nse(*args):
            self.clock += timedelta(seconds=2)
            return self.quiet_nse()
        self.nse.side_effect = slow_nse
        result = self.run_worker()
        self.assertEqual(result['reason'], 'CORPORATE_PROVIDER_TOKEN_EXPIRED')
        self.assertEqual(result['ticker'], 'ABC.NS')
        self.upstox.assert_not_called()

    def test_nse_outage_preserves_specific_safe_reason_and_financial_state(self):
        self.mount()
        before = deepcopy(self.state)
        self.nse.side_effect = NSEActionError('NSE_CORPORATE_ACTION_API_NOT_ACCESSIBLE')
        result = self.run_worker()
        self.assertEqual(result['status'], 'BLOCKED_REVIEW_REQUIRED')
        self.assertEqual(result['phase'], 'NSE_ACTIONS')
        # Test-created exceptions need not qualify as source-owned literal codes.
        self.assertEqual(result['failure']['error_category'], 'NSEActionError')
        self.assert_financial_unchanged(before)

    def test_bad_nse_coverage_is_never_accepted_as_no_actions(self):
        self.mount()
        self.nse.side_effect = None
        self.nse.return_value = {'as_of': fixtures.AT.date().isoformat(),
                                 'sha256': 'a' * 64, 'stocks': {}}
        result = self.run_worker()
        self.assertEqual(result['reason'], 'CORPORATE_OFFICIAL_SOURCE_UNVERIFIED')
        self.upstox.assert_not_called()

    def test_http_auth_failure_retains_status_but_no_token_headers_or_body(self):
        self.mount()
        def opener(*args, **kwargs):
            raise HTTPError('https://api.upstox.com/private', 401,
                            self.token, {'Authorization': self.token}, None)
        self.upstox.side_effect = lambda isin, token: real_download(
            isin, token, opener=opener)
        result = self.run_worker()
        self.assertEqual(result['phase'], 'UPSTOX_ACTIONS')
        self.assertEqual(result['failure']['cause']['http_status'], 401)
        self.assertNotIn(self.token, json.dumps([result, self.saved]))
        self.assertNotIn('Authorization', json.dumps([result, self.saved]))

    def test_arbitrary_exception_text_is_never_logged_or_persisted(self):
        self.mount()
        self.upstox.side_effect = ValueError('private credential ' + self.token)
        result = self.run_worker()
        self.assertEqual(result['status'], 'BLOCKED_REVIEW_REQUIRED')
        self.assertNotIn(self.token, json.dumps([result, self.saved]))
        self.assertNotIn('private credential', json.dumps([result, self.saved]))

    def test_slow_provider_cannot_backdate_verified_status_after_cutoff(self):
        self.mount()
        before = deepcopy(self.state)
        def slow_upstox(*args):
            self.clock = fixtures.AT.replace(hour=9, minute=0)
            return {'status': 'success', 'data': []}
        self.upstox.side_effect = slow_upstox
        result = self.run_worker()
        self.assertEqual(result['reason'], 'CORPORATE_AUDIT_PREOPEN_WINDOW_ELAPSED')
        self.assertEqual(result['checked_at'], self.clock.isoformat())
        self.assert_financial_unchanged(before)

    def test_midnight_response_cannot_verify_the_following_day(self):
        self.mount()
        def delayed(*args):
            self.clock += timedelta(days=1)
            return {'status': 'success', 'data': []}
        self.upstox.side_effect = delayed
        result = self.run_worker()
        self.assertEqual(result['status'], 'BLOCKED_REVIEW_REQUIRED')
        self.assertEqual(result['date'], fixtures.AT.date().isoformat())

    def test_outside_preopen_window_has_no_network_or_ledger_write(self):
        self.mount()
        result = audit.once(self.root, now=fixtures.AT.replace(hour=9, minute=1))
        self.assertEqual(result['status'], 'OUTSIDE_PREOPEN_WINDOW')
        self.assertFalse(self.saved)
        self.upstox.assert_not_called()
        self.nse.assert_not_called()

    def test_no_supported_holdings_has_no_credential_or_provider_dependency(self):
        self.state['positions'] = []
        self.assertEqual(self.run_worker()['status'], 'NO_DONCHIAN_HOLDINGS')
        self.assertFalse(self.saved)
        self.upstox.assert_not_called()

    def test_late_second_stock_discards_an_earlier_share_adjustment(self):
        self.add_second_holding()
        self.mount()
        before = deepcopy(self.state)
        self.nse.side_effect = lambda *args: fixtures.PreopenWorkerAtomicityTests.nse_action(
            list(self.members))
        calls = []
        def upstream(isin, token):
            calls.append(isin)
            if len(calls) == 2:
                self.clock = fixtures.AT.replace(hour=9, minute=0)
            return fixtures.PreopenWorkerAtomicityTests.upstox_ratio('1:5')
        self.upstox.side_effect = upstream
        with patch('india_trader.swing_official_prevclose.collect', return_value={
                'as_of': '2026-11-13', 'sha256': 'c' * 64,
                'closes': {ticker: 1000 for ticker in self.members}}):
            result = self.run_worker()
        self.assertEqual(result['status'], 'BLOCKED_REVIEW_REQUIRED')
        self.assertEqual(result['reason'], 'CORPORATE_AUDIT_PREOPEN_WINDOW_ELAPSED')
        self.assert_financial_unchanged(before)

    def test_final_commit_rechecks_clock_even_after_last_source_was_accepted(self):
        self.mount()
        before = deepcopy(self.state)
        classify = audit.upstox_classify
        def finish_late(*args, **kwargs):
            result = classify(*args, **kwargs)
            self.clock = fixtures.AT.replace(hour=9, minute=0)
            return result
        with patch.object(audit, 'upstox_classify', side_effect=finish_late):
            result = self.run_worker()
        self.assertEqual(result['phase'], 'FINAL_PREOPEN_VALIDATION')
        self.assertEqual(result['reason'], 'CORPORATE_AUDIT_PREOPEN_WINDOW_ELAPSED')
        self.assert_financial_unchanged(before)

    def test_backward_clock_never_backdates_a_verified_audit(self):
        self.mount()
        def backwards(*args):
            self.clock -= timedelta(seconds=1)
            return self.quiet_nse()
        self.nse.side_effect = backwards
        result = self.run_worker()
        self.assertEqual(result['status'], 'BLOCKED_REVIEW_REQUIRED')
        self.assertEqual(result['reason'], 'CORPORATE_AUDIT_CLOCK_MOVED_BACKWARD')
        self.upstox.assert_not_called()

@skipUnless(importlib.util.find_spec('yaml'), 'PyYAML optional Compose inspection')
class PreopenComposeSecretTests(TestCase):
    def test_secret_is_mounted_in_existing_service_without_new_volume_or_port(self):
        import yaml
        root = Path(__file__).resolve().parents[1]
        base = yaml.safe_load((root / 'compose.yaml').read_text(encoding='utf-8'))
        override = yaml.safe_load((root / 'compose.upstox.yaml').read_text(encoding='utf-8'))
        service = override['services']['swing_corporate_preopen']
        self.assertEqual(service, {'secrets': ['upstox_analytics_token']})
        self.assertIn('swing_corporate_preopen', base['services'])
        self.assertEqual(override['secrets']['upstox_analytics_token'],
                         {'file': './secrets/upstox_analytics_token'})
