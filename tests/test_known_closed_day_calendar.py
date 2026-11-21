"""Known closed days must not masquerade as a missing live session feed."""
from datetime import date, datetime
from unittest import TestCase
from unittest.mock import patch
from india_trader.core import IST
from india_trader.market_scanner import trading_day
from india_trader.positional_momentum_scan import is_month_end

class ClosedDayCalendarTests(TestCase):
 def check(self, now, callback, proof=None):
  with patch('india_trader.market_session_runtime.current_window',return_value=proof),patch('india_trader.market_session_runtime.observed_session_day',return_value=False),patch('india_trader.market_scanner._system_clock',return_value=now),patch('india_trader.market_scanner.calendar_source.status',return_value={'state':'NORMAL','reason':''}):
   return callback()
 def test_actual_saturday_during_weekday_hours_is_known_closed(self):
  now=datetime(2026,11,21,11,tzinfo=IST)
  self.assertEqual(self.check(now,lambda:trading_day(now.date(),now=now)),(False,'weekend'))
 def test_friday_month_end_check_can_skip_actual_saturday_during_daytime(self):
  now=datetime(2026,11,21,11,tzinfo=IST)
  self.assertFalse(self.check(now,lambda:is_month_end(date(2026,11,20),now=now)))
 def test_missing_real_weekday_live_proof_still_blocks(self):
  now=datetime(2026,11,20,11,tzinfo=IST)
  valid,reason=self.check(now,lambda:trading_day(now.date(),now=now))
  self.assertFalse(valid);self.assertIn('not verified',reason)
 def test_verified_special_weekend_session_still_has_priority(self):
  now=datetime(2026,11,21,11,tzinfo=IST)
  proof=(now.replace(hour=9,minute=15),now.replace(hour=15,minute=15))
  self.assertEqual(self.check(now,lambda:trading_day(now.date(),now=now),proof=proof),(True,''))

 def test_published_special_session_without_live_proof_remains_unverified(self):
  now=datetime(2026,11,21,11,tzinfo=IST)
  with patch('india_trader.market_session_runtime.current_window',return_value=None),patch('india_trader.market_session_runtime.observed_session_day',return_value=False),patch('india_trader.market_scanner._system_clock',return_value=now),patch('india_trader.market_scanner.calendar_source.status',return_value={'state':'SPECIAL','reason':'synthetic published session'}):
   valid,reason=trading_day(now.date(),now=now)
  self.assertFalse(valid);self.assertIn('not verified',reason)
