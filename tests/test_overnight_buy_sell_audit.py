"""Overnight BUY/SELL audit: isolated synthetic evidence; no broker/network orders."""
from copy import deepcopy
from datetime import datetime,date,time,timedelta
import json,tempfile
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch
from india_trader.core import IST
from india_trader import overnight_paper as ov,swing_protection
# Bind real calendar functions before any per-fixture weekday mocks start.
from india_trader import swing_entry_session, positional_entry_session
from india_trader import participation_swing_runtime as participation
from india_trader import overnight_universe as universe,strategy_controls as controls
from india_trader.auto_paper_broker import LocalPaperBroker
from india_trader.paper_accounting import reconcile
from india_trader.web_settings import save_settings
from india_trader.strategy_contracts import PARTICIPATION
from tests import test_participation_and_strategy_controls as fixtures
from tests import test_swing_market_hours as legacy
from tests.nifty500_fixture import allow_synthetic_nifty500

class ParticipationLifecycleAudit(TestCase):
 def fixture(self):
  t=fixtures.ControlsTests('test_stage_and_next_session_entry_roundtrip_reconciles');t.setUp();self.addCleanup(t.doCleanups);return t
 def test_premarket_stages_completed_friday_signal_for_monday(self):
  t=self.fixture();t.config();report=t.report();report['generated_at']='2026-11-23T08:00:00+05:30'
  at=datetime(2026,11,23,8,5,tzinfo=IST);r=ov.stage(t.root,'swing',report,now=at)
  self.assertEqual(r['status'],'STAGED');self.assertFalse(t.state()['orders']);self.assertEqual(reconcile(t.state())['status'],'BALANCED')
 def test_premarket_can_stage_saved_friday_report_without_rewriting_time(self):
  t=self.fixture();t.config();r=ov.stage(t.root,'swing',t.report(),now=datetime(2026,11,23,0,30,tzinfo=IST));self.assertEqual(r['status'],'STAGED')
 def test_first_entry_session_open_rejects_new_late_staging(self):
  t=self.fixture();t.config()
  with self.assertRaises(ValueError):ov.stage(t.root,'swing',t.report(),now=datetime(2026,11,23,9,15,tzinfo=IST))
 def test_expired_week_cannot_be_staged_as_a_new_buy(self):
  t=self.fixture();t.config()
  with self.assertRaises(ValueError):ov.stage(t.root,'swing',t.report(),now=datetime(2026,11,30,8,tzinfo=IST))
 def held_eod(self,*,low,close,peer_status='outage',elapsed=0):
  t=self.fixture();t.staged();s,b,_=t.execute();chart=fixtures.rows(end=fixtures.OPEN.date());chart[-1].update(open=100,high=max(125,close),low=low,close=close)
  feed=type('Feed',(),{'fetch_daily_history':lambda _,ticker,day:{'provider':'UPSTOX','bars':chart}})();clock=fixtures.OPEN.replace(hour=18,minute=30)
  effect=ValueError('UNRELATED_PEER_HISTORY_UNAVAILABLE') if peer_status=='outage' else None
  report={'status':'SCANNED','participation':{'ranked':{},'market_exit':False}}
  with patch.object(participation,'collect',side_effect=effect,return_value=report),patch.object(participation,'normal_sessions',return_value=elapsed):
   result=participation.inspect_eod(t.root,s,b,feed,clock.date(),clock)
  return t,s,b,result
 def test_unrelated_peer_outage_does_not_suppress_confirmed_held_stop(self):
  t,s,b,r=self.held_eod(low=85,close=95);self.assertEqual(b.pending(side='SELL')[0]['reason'],'STOP_OR_TRAIL',r)
 def test_unrelated_peer_outage_does_not_suppress_35_session_exit(self):
  t,s,b,r=self.held_eod(low=95,close=120,elapsed=34);self.assertEqual(b.pending(side='SELL')[0]['reason'],'PARTICIPATION_TIME_35_EXIT',r)
 def test_held_close_trail_advances_even_when_unrelated_peer_is_missing(self):
  t,s,b,r=self.held_eod(low=95,close=120);self.assertEqual(s['positions'][0]['trailing_stop_inr'],108,r);self.assertFalse(b.pending(side='SELL'))
 def test_peer_outage_never_invents_market_breadth_exit(self):
  t,s,b,r=self.held_eod(low=95,close=100);self.assertFalse(b.pending(side='SELL'))

 def test_actual_sell_journal_enforces_five_session_cooldown(self):
  t=self.fixture();t.staged();s,b,_=t.execute()
  at=fixtures.OPEN.replace(minute=22);tape=fixtures.Tape(at=at,price=85)
  sold=swing_protection.once(t.root,now=at,manager=tape)
  self.assertFalse(t.state()['positions'],sold)
  self.assertTrue(any(e['kind']=='SIMULATED_FILL' for e in t.state()['events']))
  report=t.report();report.update(as_of='2026-11-27',generated_at='2026-11-27T18:30:00+05:30',entry_session='2026-11-30')
  report['source_quality'][fixtures.NAME]['latest_date']='2026-11-27'
  report['signals'][0].update(source_date='2026-11-27',entry_session='2026-11-30')
  ov.stage(t.root,'swing',report,now=datetime(2026,11,27,18,30,tzinfo=IST))
  s,b,out=t.execute(fixtures.Tape(at=datetime(2026,11,30,9,17,30,tzinfo=IST)))
  self.assertFalse(s['positions'],out);self.assertEqual(reconcile(s)['status'],'BALANCED')

 def test_time_exit_can_queue_without_held_daily_price(self):
  t=self.fixture();t.staged();s,b,_=t.execute();clock=fixtures.OPEN.replace(hour=18,minute=30)
  class Missing:
   def fetch_daily_history(self,*args):raise ValueError('HELD_PRICE_UNAVAILABLE')
  with patch.object(participation,'collect',side_effect=ValueError('PEER_UNAVAILABLE')),patch.object(participation,'normal_sessions',return_value=34):
   out=participation.inspect_eod(t.root,s,b,Missing(),clock.date(),clock)
  self.assertEqual(b.pending(side='SELL')[0]['reason'],'PARTICIPATION_TIME_35_EXIT');self.assertTrue(out['missing_held_sources']);self.assertEqual(reconcile(s)['status'],'BALANCED')
 def test_missing_calendar_cannot_suppress_independent_price_stop(self):
  t=self.fixture();t.staged();s,b,_=t.execute();clock=fixtures.OPEN.replace(hour=18,minute=30);chart=fixtures.rows(end=clock.date());chart[-1].update(open=100,high=110,low=85,close=95)
  feed=type('Feed',(),{'fetch_daily_history':lambda *args:{'provider':'UPSTOX','bars':chart}})()
  with patch.object(participation,'collect',side_effect=ValueError('PEER_UNAVAILABLE')),patch.object(participation,'normal_sessions',side_effect=ValueError('CALENDAR_UNAVAILABLE')):
   out=participation.inspect_eod(t.root,s,b,feed,clock.date(),clock)
  self.assertEqual(b.pending(side='SELL')[0]['reason'],'STOP_OR_TRAIL',out)

class ParticipationCacheAudit(TestCase):
 def setUp(self):allow_synthetic_nifty500(self,overnight_members=True)
 def setup_root(self,root):
  from india_trader.overnight_settings import DEFAULT
  (root/'trader/settings').mkdir(parents=True);(root/'trader/universe.txt').write_text('TEST.NS\n')
  save_settings(root,'overnight',{**DEFAULT,'universe_enabled':True,'automation_enabled':True,'ai_veto_enabled':False,'swing':{**DEFAULT['swing'],'enabled':True}})
  at=datetime(2026,11,4,0,30,tzinfo=IST);ov.initialize(root,'swing',500000,now=at)
  cfg=controls.load(root);cfg['swing']['strategy_version']=PARTICIPATION;save_settings(root,'strategies',cfg);controls.synchronize(root,'swing',at);return at
 def test_participation_refetches_fallback_cache_when_upstox_recovers(self):
  with tempfile.TemporaryDirectory() as folder:
   root=Path(folder);at=self.setup_root(root);providers=iter(('NSE+YAHOO','UPSTOX'));fetched=[]
   row={'date':'2026-11-03','open':100,'high':102,'low':99,'close':101,'volume':100000}
   def history(t,d):p=next(providers);fetched.append(p);return {'provider':p,'bars':[row]}
   def screen(*args,**kw):
    valid=kw['history_fetcher']('TEST.NS',date(2026,11,3))['provider']=='UPSTOX'
    return {'status':'SCANNED' if valid else 'INCOMPLETE_UNIVERSE_RESEARCH_ONLY','as_of':'2026-11-03','signals':[],'universe_coverage':{'total':1,'valid':int(valid),'excluded':int(not valid),'complete':valid,'paper_staging_eligible':valid}}
   with patch.object(universe.swing_scan,'screen_swing',side_effect=screen):
    for expected in (False,True,True):
     universe.once(root,now=at,manager=object(),history_fetcher=history,research_only=True,swing_only=True)
     r=json.loads((root/'trader/state/overnight/research/swing.json').read_text());self.assertEqual(r['universe_coverage']['complete'],expected)
   self.assertEqual(fetched,['NSE+YAHOO','UPSTOX'])
 def test_completed_participation_scan_refreshes_after_evidence_recovery(self):
  with tempfile.TemporaryDirectory() as folder:
   root=Path(folder);at=self.setup_root(root);row={'date':'2026-11-03','open':100,'high':102,'low':99,'close':101,'volume':100000};revision=['first']
   report={'status':'SCANNED','as_of':'2026-11-03','signals':[],'universe_coverage':{'total':1,'valid':1,'excluded':0,'complete':True,'paper_staging_eligible':True}}
   with patch.object(universe.swing_scan,'screen_swing',return_value=report) as screen,patch.object(universe,'stage',return_value={'status':'STAGED'}),patch('india_trader.positional_sector_recovery.revision',side_effect=lambda *args:revision[0]):
    universe.once(root,now=at,manager=object(),history_fetcher=lambda *args:{'provider':'UPSTOX','bars':[row]},swing_only=True)
    revision[0]='recovered';universe.once(root,now=at,manager=object(),history_fetcher=lambda *args:(_ for _ in ()).throw(AssertionError('must reuse genuine history')),swing_only=True)
    self.assertEqual(screen.call_count,2)

class ObservationTape(legacy.TapeFeed):
 def fetch_quote(self,ticker,require_fresh,max_age_seconds):
  doc=super().fetch_quote(ticker,True,max_age_seconds);doc['entry_ready']=False;return doc

class SessionObservationAudit(TestCase):
 def fixture(self):
  t=legacy.SwingProtectionTests('test_stop_breach_executes_without_ai_and_uses_bid_below_stop');t.setUp();self.addCleanup(t.doCleanups);return t
 def window(self,t,clock):
  record={'version':1,'date':str(clock.date()),'at':clock.isoformat(),'paper_only':True,'orders_possible':False,'status':'NOT_AUTHORIZED','continuous_window':{'date':str(clock.date()),'kind':'NORMAL','start_at':clock.replace(hour=9,minute=15,second=0).isoformat(),'end_at':clock.replace(hour=15,minute=15,second=0).isoformat(),'published_end_at':clock.replace(hour=15,minute=30,second=0).isoformat(),'source':'SYNTHETIC_PUBLISHED_SCHEDULE'},'reason':'OUTSIDE_CONTINUOUS_NSE_CASH_WINDOW'}
  (t.root/'trader/state/nse-execution-session.json').write_text(json.dumps(record))
 def test_1520_observes_held_stop_and_latches_intent_without_auction_fill(self):
  t=self.fixture();at=legacy.NOW.replace(hour=15,minute=20);self.window(t,at);p=t._state()['positions'][0];feed=ObservationTape(at,p['stop_inr']-2)
  with patch('india_trader.swing_protection.nse_session',return_value=(time(9,15),time(15,15))):r=swing_protection.once(t.root,now=at,manager=feed)
  self.assertTrue(feed.calls,'15:20 must still observe holdings');self.assertFalse(r['fills']);self.assertEqual(len(t._state()['positions']),1);self.assertEqual(t._state()['orders'][-1]['side'],'SELL');self.assertEqual(t._state()['orders'][-1]['status'],'PENDING');self.assertEqual(r['status'],'MONITOR_DEGRADED');self.assertEqual(len(r['pending_exits']),1);self.assertEqual(swing_protection.health(t.root,now=at)['readiness'],'DEGRADED');self.assertEqual(reconcile(t._state())['status'],'BALANCED')
 def test_1520_clean_observation_is_ready_without_execution_authority(self):
  t=self.fixture();at=legacy.NOW.replace(hour=15,minute=20);self.window(t,at);p=t._state()["positions"][0]
  price=(float(p["stop_inr"])+float(p["target_inr"]))/2;feed=ObservationTape(at,price)
  with patch("india_trader.swing_protection.nse_session",return_value=(time(9,15),time(15,15))):r=swing_protection.once(t.root,now=at,manager=feed)
  self.assertTrue(feed.calls);self.assertFalse(r["fills"]);self.assertFalse(r["alerts"])
  self.assertEqual(r["status"],"MONITOR_OBSERVING");self.assertTrue(r["observation_only"])
  self.assertFalse(r["execution_authorized"]);self.assertEqual(r["observed_without_execution"],[legacy.NAME])
  ready=swing_protection.readiness(t.root,now=at)
  self.assertEqual(ready["readiness"],"READY_OBSERVATION_ONLY")
  self.assertFalse(ready["orders_possible"]);self.assertEqual(reconcile(t._state())["status"],"BALANCED")
 def test_1520_stale_session_cutoff_proof_is_not_ready(self):
  t=self.fixture();at=legacy.NOW.replace(hour=15,minute=20);self.window(t,at);path=t.root/"trader/state/nse-execution-session.json"
  record=json.loads(path.read_text());record["at"]=(at-timedelta(seconds=41)).isoformat();path.write_text(json.dumps(record))
  p=t._state()["positions"][0];price=(float(p["stop_inr"])+float(p["target_inr"]))/2;feed=ObservationTape(at,price)
  with patch("india_trader.swing_protection.nse_session",return_value=(time(9,15),time(15,15))):r=swing_protection.once(t.root,now=at,manager=feed)
  self.assertTrue(feed.calls);self.assertFalse(r["fills"]);self.assertEqual(r["status"],"MARKET_CLOSED")
  self.assertEqual(swing_protection.health(t.root,now=at)["readiness"],"DEGRADED")
 def test_0915_stop_intent_waits_for_first_completed_continuous_minute(self):
  t=self.fixture();at=legacy.NOW.replace(hour=9,minute=15);p=t._state()['positions'][0]
  r=swing_protection.once(t.root,now=at,manager=legacy.TapeFeed(at,p['stop_inr']-2))
  self.assertFalse(r['fills']);self.assertTrue(t._state()['positions']);self.assertEqual(t._state()['orders'][-1]['side'],'SELL')
 def test_0916_first_completed_minute_can_fill_confirmed_stop(self):
  t=self.fixture();at=legacy.NOW.replace(hour=9,minute=16);p=t._state()['positions'][0]
  r=swing_protection.once(t.root,now=at,manager=legacy.TapeFeed(at,p['stop_inr']-2));self.assertTrue(r['fills']);self.assertFalse(t._state()['positions'])
 def test_1514_continuous_session_still_executes_protective_stop(self):
  t=self.fixture();at=legacy.NOW.replace(hour=15,minute=14);p=t._state()['positions'][0]
  r=swing_protection.once(t.root,now=at,manager=legacy.TapeFeed(at,p['stop_inr']-2));self.assertTrue(r['fills']);self.assertFalse(t._state()['positions'])
 def test_1515_published_observation_continues_but_cannot_fill(self):
  t=self.fixture();at=legacy.NOW.replace(hour=15,minute=15);self.window(t,at);p=t._state()['positions'][0];feed=ObservationTape(at,p['stop_inr']-2)
  with patch('india_trader.swing_protection.nse_session',return_value=(time(9,15),time(15,15))):r=swing_protection.once(t.root,now=at,manager=feed)
  self.assertTrue(feed.calls);self.assertFalse(r['fills']);self.assertTrue(t._state()['positions'])
 def test_entry_expiry_failure_cannot_suppress_observation_of_existing_holdings(self):
  t=self.fixture();at=legacy.NOW.replace(hour=15,minute=20);self.window(t,at);p=t._state()['positions'][0];feed=ObservationTape(at,p['stop_inr']-2)
  with patch('india_trader.swing_entry_session.expire_if_due',side_effect=ValueError('ENTRY_CALENDAR_UNAVAILABLE')):
   out=swing_protection.once(t.root,now=at,manager=feed)
  self.assertTrue(feed.calls);self.assertFalse(out['fills']);self.assertTrue(any(o['side']=='SELL' and o['status']=='PENDING' for o in t._state()['orders']))
 def test_late_stop_intent_survives_restart_and_fills_on_next_supported_session(self):
  t=self.fixture();at=legacy.NOW.replace(hour=15,minute=20);self.window(t,at);p=t._state()['positions'][0]
  out=swing_protection.once(t.root,now=at,manager=ObservationTape(at,p['stop_inr']-2));self.assertFalse(out['fills'])
  next_day=(at+timedelta(days=1)).replace(hour=9,minute=16)
  out=swing_protection.once(t.root,now=next_day,manager=legacy.TapeFeed(next_day,p['stop_inr']+5));self.assertTrue(out['fills']);self.assertFalse(t._state()['positions'])
  count=len(t._state()['events']);swing_protection.once(t.root,now=next_day,manager=legacy.TapeFeed(next_day,p['stop_inr']+5));self.assertEqual(len(t._state()['events']),count)
 def test_late_observation_rejects_stale_unofficial_future_quotes(self):
  for source,offset in [('UPSTOX',90),('UPSTOX',-5),('YAHOO',1)]:
   with self.subTest(source=source,offset=offset):
    t=self.fixture();at=legacy.NOW.replace(hour=15,minute=20);self.window(t,at);p=t._state()['positions'][0];feed=ObservationTape(at,p['stop_inr']-2,source=source,quote_offset=offset)
    out=swing_protection.once(t.root,now=at,manager=feed);self.assertFalse(out['fills']);self.assertFalse(any(o['side']=='SELL' for o in t._state()['orders']));self.assertTrue(out['alerts'])
 def test_before_0915_does_not_fetch_or_fill(self):
  t=self.fixture();at=legacy.NOW.replace(hour=9,minute=14);self.window(t,at);feed=ObservationTape(at,1)
  out=swing_protection.once(t.root,now=at,manager=feed);self.assertFalse(feed.calls);self.assertFalse(out['fills'])
 def test_live_observation_validates_quote_against_clock_after_rest_request(self):
  t=self.fixture();at=legacy.NOW.replace(hour=15,minute=20);self.window(t,at)
  class Clock(datetime):
   @classmethod
   def now(cls,tz=None):return at+timedelta(seconds=5)
  class Feed:
   def fetch_quote(self,ticker,**kwargs):
    assert self.now is None
    return {'ticker':ticker,'provider':'UPSTOX','entry_ready':False,'price':1000.,'bid':999.95,'ask':1000.05,'time':(at+timedelta(seconds=3)).isoformat()}
  with patch('india_trader.swing_protection._clock',return_value=at),patch('india_trader.swing_protection.datetime',Clock):
   out=swing_protection.once(t.root,manager=Feed())
  self.assertFalse(any(a['status']=='OBSERVATION_DATA_UNAVAILABLE' for a in out['alerts']),out)
  self.assertEqual(t._state()['last_marks'][legacy.NAME]['at'],(at+timedelta(seconds=3)).isoformat());self.assertFalse(out['fills'])
 def test_1530_is_closed_and_does_not_fetch_or_fill(self):
  t=self.fixture();at=legacy.NOW.replace(hour=15,minute=30);self.window(t,at);feed=legacy.TapeFeed(at,1)
  r=swing_protection.once(t.root,now=at,manager=feed);self.assertFalse(feed.calls);self.assertFalse(r['fills']);self.assertEqual(r['status'],'MARKET_CLOSED')
 def test_1529_missing_quotes_is_not_reported_as_safe_market_closure(self):
  t=self.fixture();at=legacy.NOW.replace(hour=15,minute=29);self.window(t,at)
  class Missing:
   def fetch_quote(self,*args,**kwargs):raise ValueError('SOURCE_UNAVAILABLE')
  r=swing_protection.once(t.root,now=at,manager=Missing());self.assertEqual(r['status'],'MONITOR_DEGRADED');self.assertTrue(r['alerts']);self.assertFalse(r['fills'])

class PositionalPolicyAudit(TestCase):
 def fixture(self):
  from india_trader.paper_lifecycle import _save
  tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup);root=Path(tmp.name);allow_synthetic_nifty500(self)
  at=datetime(2026,11,4,10,5,20,tzinfo=IST);ov.initialize(root,'positional',200000,now=at);ov.activate_positional_momentum(root,now=at)
  s=ov._load(ov._path(root,'positional'),'positional');b=LocalPaperBroker(s,{**ov._broker_settings(s),'session_root':str(root),'intraday_book_required':True,'max_quote_age_seconds':30})
  from india_trader.strategy_contracts import CANDIDATES
  plan={'id':'POSITIONALE|audit|BUY|TEST.NS','signal_id':'POSITIONALE|audit|BUY|TEST.NS','ticker':legacy.NAME,'instrument_id':'NSE:TEST-EQ','side':'BUY','quantity':10,'reserved_inr':10030.,'reserve_per_share_inr':1003.,'max_fill_price_inr':1002.,'stop_inr':800.,'target_inr':None,'risk_cap_inr':3000.,'filled_risk_inr':0.,'source_strategy':'positional','strategy_version':CANDIDATES['positional'],'execution_model':'NEXT_SESSION_INTRADAY_PAPER','source_date':'2026-11-03','sector':'TECH'}
  with patch('india_trader.market_session_runtime.current_window',return_value={'kind':'NORMAL'}),patch('india_trader.market_scanner.session',return_value=(time(9,15),time(15,15))):
   o=b.submit(plan,at);q=legacy.TapeFeed(at,1000).fetch_quote(legacy.NAME,True,30);fill=b.fill(o,at,q,1000000,'2026-11-04T10:04:00+05:30')
  self.assertIsNotNone(fill);self.assertEqual(fill['quantity'],10);_save(ov._path(root,'positional'),s);self.assertEqual(reconcile(s)['status'],'BALANCED');return root
 def test_gemini_positional_intraday_dip_does_not_change_eod_exit_contract(self):
  root=self.fixture();at=legacy.NOW;out=swing_protection.once(root,strategy='positional',now=at,manager=legacy.TapeFeed(at,600));s=ov._load(ov._path(root,'positional'),'positional')
  self.assertFalse(out['fills']);self.assertEqual(s['positions'][0]['quantity'],10);self.assertIsNone(s['positions'][0]['target_inr']);self.assertFalse(any(o['side']=='SELL' for o in s['orders']))
 def test_gemini_positional_price_rally_has_no_invented_profit_target(self):
  root=self.fixture();at=legacy.NOW;out=swing_protection.once(root,strategy='positional',now=at,manager=legacy.TapeFeed(at,5000));self.assertFalse(out['fills']);self.assertTrue(ov._load(ov._path(root,'positional'),'positional')['positions'])
 def test_gemini_positional_observation_after_1515_does_not_turn_dip_into_sell(self):
  root=self.fixture();at=legacy.NOW.replace(hour=15,minute=20)
  holder=type('Root',(),{'root':root})();SessionObservationAudit.window(self,holder,at)
  out=swing_protection.once(root,strategy='positional',now=at,manager=ObservationTape(at,600));s=ov._load(ov._path(root,'positional'),'positional')
  self.assertEqual(out['positions_seen'],1);self.assertFalse(out['fills']);self.assertTrue(out['observation_only']);self.assertFalse(any(o['side']=='SELL' for o in s['orders']));self.assertEqual(reconcile(s)['status'],'BALANCED')
 def test_previously_authorized_positional_eod_exit_survives_monthly_buy_schedule(self):
  from india_trader.positional_momentum_entry import terminal_exit
  from india_trader.paper_lifecycle import _save
  root=self.fixture();s=ov._load(ov._path(root,'positional'),'positional');p=s['positions'][0]
  at=datetime(2026,11,4,18,30,tzinfo=IST);b=LocalPaperBroker(s,ov._broker_settings(s));terminal_exit(s,p,at,b,'EOD_STRUCTURAL_STOP',evidence_date='2026-11-04');_save(ov._path(root,'positional'),s)
  early=legacy.NOW.replace(hour=9,minute=15);out=swing_protection.once(root,strategy='positional',now=early,manager=legacy.TapeFeed(early,600));self.assertFalse(out['fills'])
  at=legacy.NOW.replace(hour=10,minute=5);out=swing_protection.once(root,strategy='positional',now=at,manager=legacy.TapeFeed(at,600));self.assertTrue(out['fills']);self.assertFalse(ov._load(ov._path(root,'positional'),'positional')['positions'])
