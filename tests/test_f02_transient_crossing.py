"""F02 regression acceptance, to be executed later by Codex on patched repo."""
from datetime import timedelta
from unittest import TestCase
from india_trader import swing_protection, overnight_paper as ov
from india_trader.stream_cache import StreamQuoteCache
from india_trader.overnight_trigger_journal import pending_crossings
from tests.test_swing_intraday_entry import SwingEntryModelTests, NEXT, IntradayTape
from tests.test_step8_overnight import NAME


class CrossingJournalAcceptance(TestCase):
    def setUp(self):
        fixture = SwingEntryModelTests(
            'test_opted_in_buy_uses_broker_quote_depth_and_delivery_costs')
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.fixture = fixture
        first = swing_protection.once(fixture.root, now=NEXT,
                                      manager=fixture.tape(depth=50_000))
        self.assertTrue(first['entry_events'])
        self.position = fixture.state()['positions'][0]
        self.now = NEXT
        self.cache = StreamQuoteCache(
            fixture.root/'trader/state/market-stream-quotes.json', now=lambda: self.now)
        self.cache.reset([NAME], 'CONNECTING')
        self.cache.on_status({'provider': 'UPSTOX', 'status': 'CONNECTED'})

    def send(self, stamp, bid):
        self.now = stamp
        self.cache.on_quote({'ticker': NAME, 'provider': 'UPSTOX',
                             'price': bid+.05, 'bid': bid, 'ask': bid+.10,
                             'time': stamp.isoformat(),
                             'bid_quantity': 5000, 'ask_quantity': 5000})

    def test_t2_stop_recovery_t7_t15_intent_replays_without_stale_fill(self):
        base = NEXT + timedelta(minutes=1)
        stop = float(self.position['stop_inr'])
        self.send(base + timedelta(seconds=2), stop-1)
        self.send(base + timedelta(seconds=7), stop+4)
        events = pending_crossings(self.fixture.root/'trader/state', 'swing',
                                   self.position, base+timedelta(seconds=15))
        self.assertTrue(any(e['reason']=='STOP_OR_TRAIL' for e in events))
        poll = base + timedelta(seconds=15)
        result = swing_protection.once(self.fixture.root, now=poll,
             manager=IntradayTape(poll, stop+4))
        self.assertTrue(any(e['reason']=='STOP_OR_TRAIL'
                            for e in result.get('trigger_events', [])))
        self.assertTrue(any(o['reason']=='STOP_OR_TRAIL'
                            for o in self.fixture.state()['orders']
                            if o['side']=='SELL'))
        # The observed fill, if supported by fresh book/candle, is at the
        # poll-time executable bid, not the old t+2 stop price.
        for fill in result['fills']:
            self.assertGreater(fill['price_inr'], stop)

    def test_recorded_stop_survives_next_poll_quote_outage(self):
        base = NEXT + timedelta(minutes=1)
        stop = float(self.position['stop_inr'])
        self.send(base + timedelta(seconds=2), stop - 1)

        class OfflineQuote:
            now = None
            def fetch_quote(self, ticker, **kwargs):
                raise ValueError('broker quote unavailable')

        poll = base + timedelta(seconds=15)
        result = swing_protection.once(self.fixture.root, now=poll,
                                        manager=OfflineQuote())
        self.assertEqual(result['fills'], [])
        self.assertTrue(any(x.get('latched_without_current_quote')
                            for x in result.get('trigger_events', [])))
        orders = [o for o in self.fixture.state()['orders']
                  if o['side'] == 'SELL' and o['reason'] == 'STOP_OR_TRAIL']
        self.assertEqual(len(orders), 1)
        self.assertEqual(orders[0]['status'], 'PENDING')
        self.assertTrue(self.fixture.state()['positions'])
        self.assertTrue(result['pending_exits'])
        # Replaying the same journal does not create a second SELL.
        swing_protection.once(self.fixture.root, now=poll,
                              manager=OfflineQuote())
        self.assertEqual(len([o for o in self.fixture.state()['orders']
                              if o['side'] == 'SELL' and
                              o['reason'] == 'STOP_OR_TRAIL']), 1)

    def test_target_cross_then_recovery_does_not_fabricate_target_fill(self):
        base = NEXT + timedelta(minutes=1)
        t2 = float(self.position['target_inr'])
        self.send(base + timedelta(seconds=2), t2+1)
        self.send(base + timedelta(seconds=7), t2-3)
        poll = base + timedelta(seconds=15)
        result = swing_protection.once(self.fixture.root, now=poll,
                  manager=IntradayTape(poll, t2-3))
        self.assertEqual(result['fills'], [])
        self.assertTrue(result['pending_exits'])
        self.assertEqual(result['pending_exits'][0]['status'],
                         'TARGET_QUOTE_NO_LONGER_VALID')
        self.assertTrue(self.fixture.state()['positions'])

    def test_same_crossing_is_replay_idempotent(self):
        base = NEXT + timedelta(minutes=1)
        stop = float(self.position['stop_inr'])
        self.send(base + timedelta(seconds=2), stop-1)
        repeated = pending_crossings(self.fixture.root/'trader/state',
            'swing', self.position, base+timedelta(seconds=15))
        self.assertEqual(len({row['id'] for row in repeated}), len(repeated))
