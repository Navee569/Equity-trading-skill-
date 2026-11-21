"""Monthly entry must request the latest completed NSE day across closures."""
from datetime import date,datetime,timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock,patch
from india_trader.core import IST
from india_trader.positional_entry_session import process
from india_trader.strategy_contracts import CANDIDATES
from tests.test_positional_momentum_stage2 import bars

class ProofRequested(BaseException):
 pass

class PositionalPreviousCompletedDayTests(TestCase):
 def check_day(self,source,entry,expected):
  now=datetime.combine(entry,datetime.min.time(),IST).replace(hour=10,minute=5)
  batch={'id':'test-monthly','source_date':str(source),'source_generated_at':datetime.combine(source,datetime.min.time(),IST).replace(hour=18,minute=30).isoformat(),'strategy_version':CANDIDATES['positional'],'actions':[]}
  ledger={'portfolio_id':'overnight-positional','overnight_strategy':'positional','mode':'PAPER_ONLY','orders_possible':False,'active_strategy_version':CANDIDATES['positional']}
  chart=bars();days=[expected-timedelta(days=len(chart)-1-i) for i in range(len(chart))]
  chart=[{**row,'date':str(day)} for row,day in zip(chart,days)]
  feed=Mock();feed.fetch_daily_history.return_value={'provider':'UPSTOX','bars':chart}
  calls=[]
  def audit(root,day,members,*,now):
   calls.append(day);raise ProofRequested()
  with TemporaryDirectory() as folder,patch('india_trader.positional_entry_session._pending_batch',return_value=batch),patch('india_trader.positional_entry_session.expire_if_due',return_value=None),patch('india_trader.nifty500_universe.current_nifty500_master',return_value={'TEST.NS':'INE002A01018'}),patch('india_trader.positional_eligibility.load',side_effect=audit):
   path=Path(folder)/'trader/state/overnight/positional/ledger.json'
   with self.assertRaises(ProofRequested):process(path,ledger,Mock(),feed,now,lambda:now,Mock(),Mock())
  self.assertEqual(calls,[expected]);feed.fetch_daily_history.assert_called_once_with('^NIFTY500',expected)
 def test_first_monday_after_month_end_uses_friday(self):
  self.check_day(date(2026,10,30),date(2026,11,2),date(2026,10,30))
 def test_exchange_holiday_and_weekend_are_skipped(self):
  self.check_day(date(2026,4,30),date(2026,5,4),date(2026,4,30))
 def test_second_retry_uses_new_previous_session_not_month_end(self):
  self.check_day(date(2026,10,30),date(2026,11,3),date(2026,11,2))
