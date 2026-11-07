"""Deferred Codex tests for F-06 scan-off versus explicit BUY revocation.

Written against existing stable Stage8/opt-in fixtures; NOT run as part of
this handoff. No network or real-money order path should be executed.
"""
from datetime import timedelta
import copy
import json
from unittest import TestCase

from india_trader import overnight_paper as ov, swing_protection, positional_protection
from india_trader.auto_paper_broker import LocalPaperBroker
from india_trader.entry_control import control_path, set_control
from india_trader.overnight_entry_controls import (
    CONFIRMATION, EntryCancellationError, cancel_pending_buys,
    revoke_all_for_global_halt,
)
from india_trader.paper_accounting import reconcile
from tests.test_step8_overnight import NAME
from tests.test_swing_intraday_entry import SwingEntryModelTests, NEXT as SWING_NEXT
from tests.test_positional_intraday_entry import PositionalEntryTests, NEXT as POSITIONAL_NEXT


class F06AutomationOffTests(TestCase):
    def swing_fixture(self):
        test = SwingEntryModelTests(
            'test_opted_in_buy_uses_broker_quote_depth_and_delivery_costs')
        test.setUp()
        self.addCleanup(test.doCleanups)
        return test

    def positional_fixture(self):
        test = PositionalEntryTests(
            'test_next_session_buy_uses_real_book_depth_and_delivery_fees')
        test.setUp()
        self.addCleanup(test.doCleanups)
        self.assertEqual(test.stage()['status'], 'STAGED')
        return test

    def test_scan_automation_off_does_not_withdraw_staged_buy(self):
        t = self.swing_fixture()
        settings = json.loads(t.config_path.read_text(encoding='utf-8'))
        settings['automation_enabled'] = False
        settings['swing']['enabled'] = False
        t.config_path.write_text(json.dumps(settings), encoding='utf-8')
        batch = t.state()['overnight_batches'][0]
        self.assertEqual(batch['status'], 'STAGED')
        result = swing_protection.once(t.root, now=SWING_NEXT,
                                       manager=t.tape())
        self.assertIn('BUY_FILLED',
                      [row['status'] for row in result['entry_events']])

    def test_explicit_cancel_swing_staged_buy_before_any_fill(self):
        t = self.swing_fixture()
        state = t.state()
        batch = next(b for b in state['overnight_batches'] if b['status']=='STAGED')
        identifier = 'SWINGE|' + batch['id'] + '|' + NAME
        output = cancel_pending_buys(t.root, 'swing', confirmation=CONFIRMATION,
                                     now=SWING_NEXT)
        self.assertEqual(output['status'], 'BUY_INTENTS_REVOKED')
        saved = t.state()
        self.assertIn(identifier, saved['blocked_signal_ids'])
        self.assertEqual(saved['overnight_batches'][0]['status'], 'STAGED')
        self.assertEqual(saved['entry_cancel_audit'][-1]['reason'],
                         'USER_WITHDREW_PENDING_BUYS')
        result = swing_protection.once(t.root, now=SWING_NEXT,
                                       manager=t.tape())
        self.assertEqual(result['fills'], [])
        self.assertEqual(t.state()['positions'], [])
        self.assertEqual(reconcile(t.state())['status'], 'BALANCED')

    def test_cancel_swing_partial_buy_keeps_existing_holdings_and_sells(self):
        t = self.swing_fixture()
        swing_protection.once(t.root, now=SWING_NEXT,
                              manager=t.tape(depth=1))
        previous = t.state()
        shares = previous['positions'][0]['quantity']
        order = next(o for o in previous['orders'] if o['side']=='BUY')
        self.assertEqual(order['status'], 'PARTIAL')
        result = cancel_pending_buys(t.root, 'swing', confirmation=CONFIRMATION,
                                     now=SWING_NEXT + timedelta(seconds=1))
        self.assertEqual(result['cancelled_pending_buys'], 1)
        self.assertEqual(t.state()['positions'][0]['quantity'], shares)
        saved = t.state()
        self.assertEqual(next(o for o in saved['orders'] if o['id']==order['id'])['status'],
                         'CANCELLED')
        self.assertEqual(reconcile(saved)['status'], 'BALANCED')
        self.assertEqual(result['protective_sell_orders_cancelled'], 0)

    def test_positional_revoke_does_not_cancel_staged_weekly_sells(self):
        t = self.positional_fixture()
        state = t.state()
        batch = state['overnight_batches'][0]
        batch['actions'].append({'side':'SELL', 'ticker':NAME, 'quantity':1})
        from india_trader.paper_lifecycle import _save
        _save(t.path, state)
        result = cancel_pending_buys(t.root, 'positional',
                                     confirmation=CONFIRMATION,
                                     now=POSITIONAL_NEXT)
        self.assertEqual(result['status'], 'BUY_INTENTS_REVOKED')
        saved = t.state()
        self.assertEqual(saved['overnight_batches'][0]['status'], 'STAGED')
        self.assertTrue(any(a['side']=='SELL' for a in
                            saved['overnight_batches'][0]['actions']))
        self.assertEqual(result['protective_sell_orders_cancelled'], 0)

    def test_cancel_one_portfolio_never_alters_other_ledger(self):
        t = self.swing_fixture()
        ov.initialize(t.root, 'positional', 500000, now=SWING_NEXT)
        other = ov._path(t.root,'positional')
        before = other.read_bytes()
        cancel_pending_buys(t.root, 'swing', confirmation=CONFIRMATION,
                            now=SWING_NEXT)
        self.assertEqual(other.read_bytes(), before)

    def test_repeated_request_does_not_duplicate_audit(self):
        t = self.swing_fixture()
        once = cancel_pending_buys(t.root,'swing', confirmation=CONFIRMATION,
                                   now=SWING_NEXT)
        twice = cancel_pending_buys(t.root,'swing', confirmation=CONFIRMATION,
                                    now=SWING_NEXT+timedelta(seconds=1))
        self.assertEqual(once['status'],'BUY_INTENTS_REVOKED')
        self.assertEqual(twice['status'],'ALREADY_NO_ELIGIBLE_BUYS')
        self.assertEqual(len(t.state()['entry_cancel_audit']),1)

    def test_wrong_confirmation_does_not_change_ledger(self):
        t = self.swing_fixture()
        before = t.ledger.read_bytes()
        with self.assertRaises(EntryCancellationError):
            cancel_pending_buys(t.root,'swing', confirmation='YES', now=SWING_NEXT)
        self.assertEqual(t.ledger.read_bytes(), before)

    def test_cancel_staged_batch_also_revokes_existing_pending_buy(self):
        t = self.swing_fixture()
        swing_protection.once(t.root, now=SWING_NEXT, manager=t.tape(depth=1))
        state=t.state()
        batch=state['overnight_batches'][0]
        buy=next(o for o in state['orders'] if o['side']=='BUY')
        result=ov.cancel_staged(t.root,'swing',batch['id'],'USER_WITHDREW',
                                now=SWING_NEXT+timedelta(seconds=1))
        self.assertEqual(result['status'],'CANCELLED')
        state=t.state()
        self.assertEqual(next(o for o in state['orders'] if o['id']==buy['id'])['status'],
                         'CANCELLED')
        self.assertIn(buy['id'],state['blocked_signal_ids'])
        self.assertEqual(reconcile(state)['status'],'BALANCED')

    def test_protective_eod_sell_batch_cannot_be_withdrawn(self):
        t=self.swing_fixture()
        state=t.state()
        batch=state['overnight_batches'][0]
        batch['source_kind']='EOD_PROTECTIVE_OR_TARGET_MONITOR'
        from india_trader.paper_lifecycle import _save
        _save(t.ledger,state)
        with self.assertRaisesRegex(ov.OvernightError,'PROTECTIVE'):
            ov.cancel_staged(t.root,'swing',batch['id'],'USER_WITHDREW',now=SWING_NEXT)
        self.assertEqual(t.state()['overnight_batches'][0]['status'],'STAGED')

    def test_global_halt_revokes_all_current_buys_in_both_overight_ledgers(self):
        t=self.swing_fixture()
        ov.initialize(t.root,'positional',500000,now=SWING_NEXT)
        swing_protection.once(t.root,now=SWING_NEXT,manager=t.tape(depth=1))
        set_control(control_path(t.root/'trader/state/paper-lifecycle.json'),
                    True,'Emergency paper BUY halt',now=SWING_NEXT)
        response=revoke_all_for_global_halt(t.root,now=SWING_NEXT+timedelta(seconds=1))
        self.assertEqual(response['status'],'BUY_REVOCATION_COMPLETE')
        self.assertEqual(response['ledgers']['swing']['cancelled_pending_buys'],1)
        self.assertFalse(any(o['side']=='BUY' and o['status'] in ('PENDING','PARTIAL')
                             for o in t.state()['orders']))
        self.assertTrue(response['global_halt_persisted'])

    def test_resuming_does_not_reactivate_previous_cancelled_entry(self):
        t=self.swing_fixture()
        batch=t.state()['overnight_batches'][0]
        cancel_pending_buys(t.root,'swing',confirmation=CONFIRMATION,now=SWING_NEXT)
        set_control(control_path(t.root/'trader/state/paper-lifecycle.json'),
                    False,'Resume future entries',now=SWING_NEXT)
        self.assertIn('SWINGE|'+batch['id']+'|'+NAME,
                      t.state()['blocked_signal_ids'])
        self.assertEqual(t.state()['orders'],[])

    def test_cancellation_audit_tampering_fails_closed(self):
        t=self.swing_fixture()
        cancel_pending_buys(t.root,'swing',confirmation=CONFIRMATION,now=SWING_NEXT)
        doc=json.loads(t.ledger.read_text(encoding='utf-8'))
        doc['entry_cancel_audit'][-1]['paper_only']=False
        t.ledger.write_text(json.dumps(doc),encoding='utf-8')
        with self.assertRaises(ov.OvernightError):
            ov._load(t.ledger,'swing')


if __name__=='__main__':
    from unittest import main
    main()
