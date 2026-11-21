"""Positional fill-price and limit comparisons use the same INR precision."""
from datetime import datetime
from decimal import Decimal
from tempfile import TemporaryDirectory
from unittest import TestCase
from india_trader.core import IST
from india_trader import overnight_paper as ov
from india_trader.auto_paper_broker import LocalPaperBroker,money
from india_trader.positional_momentum_entry import sizing,MorningEntryError
from india_trader.strategy_contracts import CANDIDATES

AT=datetime(2026,11,2,10,5,tzinfo=IST)
class PositionalCurrencyLimitTests(TestCase):
 def evaluate(self,ask,slippage=None,ltp=None):
  with TemporaryDirectory() as root:
   ov.initialize(root,'positional',200000,now=AT);ov.activate_positional_momentum(root,now=AT)
   state=ov._load(ov._path(root,'positional'),'positional')
   if slippage is not None:state['overnight_risk_policy']['slippage_bps_per_side']=slippage
   broker=LocalPaperBroker(state,ov._broker_settings(state))
   plan={'ticker':'TEST.NS','strategy_version':CANDIDATES['positional'],'sector':'TEST_SECTOR','source_date':'2026-10-30','reference_close':ask,'quantity':10}
   quote={'ticker':'TEST.NS','provider':'UPSTOX','time':AT.isoformat(),'price':ask-.05 if ltp is None else ltp,'bid':ask-.10,'ask':ask}
   return sizing(state,broker,plan,quote)
 def test_sub_paisa_round_up_does_not_falsely_reject_valid_limit(self):
  qty,details,reason=self.evaluate(638.55)
  self.assertEqual(reason,'READY');self.assertEqual(qty,10)
  self.assertEqual(details[3],money(Decimal('638.55')*Decimal('1.001')))
 def test_round_down_boundary_still_uses_same_limit(self):
  qty,details,reason=self.evaluate(100.01)
  self.assertEqual(reason,'READY');self.assertEqual(details[3],Decimal('100.11'))
 def test_higher_assumed_slippage_does_not_bypass_ceiling(self):
  with self.assertRaisesRegex(ValueError,'OVERNIGHT_ASSUMPTIONS_CHANGED'):
   self.evaluate(638.55,slippage=20)

 def test_ltp_ceiling_still_blocks_unmarketable_ask(self):
  with self.assertRaisesRegex(MorningEntryError,'NO_MARKETABLE_LIMIT'):
   self.evaluate(100,ltp=99.85)
