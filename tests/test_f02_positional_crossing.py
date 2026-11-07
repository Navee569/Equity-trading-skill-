"""Codex acceptance scenarios for positional durable triggers (not run here)."""
from datetime import timedelta
from unittest import TestCase

from india_trader import positional_protection
from india_trader.overnight_trigger_journal import pending_crossings
from india_trader.stream_cache import StreamQuoteCache
from tests.test_positional_intraday_entry import PositionalEntryTests, NEXT
from tests.test_step8_overnight import NAME
from tests.test_swing_market_hours import TapeFeed


class PositionalCrossingAcceptance(TestCase):
    def setUp(self):
        fx = PositionalEntryTests(
            'test_next_session_buy_uses_real_book_depth_and_delivery_fees')
        fx.setUp()
        self.addCleanup(fx.doCleanups)
        self.fx = fx
        self.assertEqual(fx.stage()['status'], 'STAGED')
        filled = positional_protection.once(fx.root, now=NEXT,
                                           manager=fx.tape(qty=100000))
        self.assertTrue(filled['entry_events'])
        self.position = fx.state()['positions'][0]
        self.now = NEXT
        self.cache = StreamQuoteCache(
            fx.root / 'trader/state/market-stream-quotes.json',
            now=lambda: self.now)
        self.cache.reset([NAME], 'CONNECTING')
        self.cache.on_status({'provider': 'UPSTOX', 'status': 'CONNECTED'})

    def _tick(self, at, bid):
        self.now = at
        self.cache.on_quote({
            'ticker': NAME, 'provider': 'UPSTOX',
            'price': bid + 0.05, 'bid': bid, 'ask': bid + .1,
            'time': at.isoformat(), 'bid_quantity': 10000,
            'ask_quantity': 10000})

    def test_transient_stop_cross_survives_recovery_and_poll(self):
        start = NEXT + timedelta(minutes=1)
        stop = float(self.position['stop_inr'])
        self._tick(start + timedelta(seconds=2), stop - 1)
        self._tick(start + timedelta(seconds=7), stop + 3)
        journal = pending_crossings(self.fx.root / 'trader/state',
                                    'positional', self.position,
                                    start + timedelta(seconds=15))
        self.assertTrue(any(row['reason'] == 'STOP_OR_TRAIL' for row in journal))
        poll = start + timedelta(seconds=15)
        result = positional_protection.once(self.fx.root, now=poll,
                                            manager=TapeFeed(poll, stop + 3))
        self.assertTrue(result.get('trigger_events'))
        self.assertTrue(any(o['reason'] == 'STOP_OR_TRAIL'
                            for o in self.fx.state()['orders']
                            if o['side'] == 'SELL'))
        # A historical crossing is never used as executable price or depth.
        for fill in result['fills']:
            self.assertGreater(fill['price_inr'], stop)

    def test_positional_synthetic_target_is_not_a_trading_trigger(self):
        t = NEXT + timedelta(minutes=1)
        synthetic = float(self.position['target_inr'])
        self._tick(t, synthetic + 1)
        rows = pending_crossings(self.fx.root / 'trader/state', 'positional',
                                 self.position, t + timedelta(seconds=3))
        self.assertFalse(any(x['reason'] in ('TARGET', 'TARGET_T1') for x in rows))

    def test_journaled_stop_can_latch_with_no_quote_and_no_fill(self):
        t = NEXT + timedelta(minutes=1)
        stop = float(self.position['stop_inr'])
        self._tick(t + timedelta(seconds=2), stop - 1)

        class BadProvider:
            now = None
            def fetch_quote(self, *args, **kwargs):
                raise ValueError('data feed offline')

        result = positional_protection.once(
            self.fx.root, now=t + timedelta(seconds=15), manager=BadProvider())
        self.assertEqual(result['fills'], [])
        self.assertTrue(any(x.get('latched_without_current_quote')
                            for x in result.get('trigger_events', [])))
        self.assertTrue(any(o['side'] == 'SELL' and o['status'] == 'PENDING'
                            for o in self.fx.state()['orders']))
