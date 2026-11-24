"""New controls and Participation use synthetic paper fixtures, never real orders."""
from copy import deepcopy
from datetime import date,datetime,time,timedelta
from pathlib import Path
import json,tempfile,unittest
from unittest.mock import patch
import numpy as np,pandas as pd
from india_trader.core import IST
from india_trader import overnight_paper as ov,strategy_controls as controls
from india_trader.strategy_contracts import PARTICIPATION,LEGACY,CANDIDATES,stamp,contract
from india_trader.web_settings import save_settings,load_settings
from india_trader.paper_lifecycle import _save
from india_trader.paper_accounting import reconcile
from india_trader.auto_paper_broker import LocalPaperBroker,dec
from india_trader.participation_swing import features,screen_frames,weekly_entry_day
from india_trader.participation_swing_runtime import process,fill_room,inspect_eod
from india_trader.swing_protection import _quote,_bar
from tests.nifty500_fixture import allow_synthetic_nifty500

SOURCE=datetime(2026,11,20,18,15,tzinfo=IST)
OPEN=datetime(2026,11,23,9,17,30,tzinfo=IST)
NAME='DEMO.NS'

def rows(end=date(2026,11,20),n=320):
 days=pd.bdate_range(end=end,periods=n)
 return [{'date':str(d.date()),'open':100+i*.2,'high':102+i*.2,'low':99+i*.2,'close':101+i*.2,'volume':500000} for i,d in enumerate(days)]

class Tape:
 def __init__(self,at=OPEN,price=100,depth=1000000):self.at,self.price,self.depth=at,price,depth
 def fetch_quote(self,ticker,**kw):return {'ticker':ticker,'instrument_id':'NSE:'+ticker,'provider':'UPSTOX','entry_ready':True,'price':self.price,'bid':self.price-.01,'ask':self.price,'time':(self.at-timedelta(seconds=1)).isoformat(),'bid_quantity':self.depth,'ask_quantity':self.depth}
 def fetch_candles(self,ticker,*a,**kw):return {'provider':'UPSTOX','entry_ready':True,'bars':[{'timestamp':(self.at.replace(second=0)-timedelta(minutes=1)).isoformat(),'volume':1000000,'high':self.price+.1,'low':self.price-.1,'close':self.price}]}

class ControlsTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name);allow_synthetic_nifty500(self)
  ov.initialize(self.root,'swing',400000,now=SOURCE);self.path=ov._path(self.root,'swing')
  patcher=patch('india_trader.market_scanner.session',return_value=(time(9,15),time(15,30)));patcher.start();self.addCleanup(patcher.stop)
  calendar=patch('india_trader.market_scanner.trading_day',side_effect=lambda day,**kw:(day.weekday()<5,'SYNTHETIC_WEEKDAY_CALENDAR'));calendar.start();self.addCleanup(calendar.stop)
 def config(self,version=PARTICIPATION,enabled=True):
  cfg=controls.load(self.root);cfg['swing']={'enabled':enabled,'strategy_version':version};save_settings(self.root,'strategies',cfg);controls.synchronize(self.root,'swing',SOURCE);return cfg
 def state(self):return ov._load(self.path,'swing')
 def report(self):
  r={'status':'SCANNED','as_of':'2026-11-20','generated_at':SOURCE.isoformat(),'entry_session':'2026-11-23','orders_possible':False,'source_quality':{NAME:{'provider':'UPSTOX','latest_date':'2026-11-20','sector':'TECH','adjusted_prices_verified':True}},'universe_coverage':{'total':495,'valid':495,'complete':True,'paper_staging_eligible':True},'signals':[{'ticker':NAME,'quantity':900,'setup':'FOUR_STOCK_PARTICIPATION','reference_close':100,'stop':90,'target':None,'sector':'TECH','source_mean_volume20':500000,'source_date':'2026-11-20','entry_session':'2026-11-23','score':.95,'peer_rank':.95}]};stamp(r,'swing',source={'strategy_version':PARTICIPATION});return r
 def staged(self):self.config();return ov.stage(self.root,'swing',self.report(),now=SOURCE)
 def execute(self,tape=None):
  tape=tape or Tape();s=self.state();b=LocalPaperBroker(s,{**ov._broker_settings(s),'session_root':str(self.root),'intraday_book_required':True,'max_quote_age_seconds':30});out=process(self.path,s,b,tape,tape.at,lambda:tape.at,_quote,_bar);return s,b,out
 def test_catalog_contains_exactly_seven_valid_horizon_profiles(self):
  self.assertEqual(sum(map(len,controls.CATALOG.values())),7)
  for h,options in controls.CATALOG.items():
   for version,_ in options:self.assertEqual(contract(h,version)['strategy_version'],version)
 def test_cross_horizon_and_non_boolean_rejected(self):
  cfg=controls.load(self.root);cfg['intraday']['strategy_version']=PARTICIPATION
  with self.assertRaises(ValueError):controls.validate(cfg)
  cfg=controls.load(self.root);cfg['swing']['enabled']=1
  with self.assertRaises(ValueError):controls.validate(cfg)
 def test_absent_file_preserves_existing_profile_and_does_not_write(self):
  ov.activate_swing_donchian(self.root,now=SOURCE);before=self.path.read_bytes();cfg=controls.load(self.root);self.assertEqual(cfg['swing']['strategy_version'],CANDIDATES['swing']);self.assertEqual(before,self.path.read_bytes());self.assertFalse((self.root/controls.PATH).exists())
 def test_preferences_save_does_not_change_ledger_or_capital(self):
  before=self.path.read_bytes();cfg=controls.load(self.root);cfg['swing']['strategy_version']=PARTICIPATION;result=save_settings(self.root,'strategies',cfg);self.assertFalse(result['restart_workers']);self.assertEqual(before,self.path.read_bytes());self.assertEqual(load_settings(self.root,'strategies'),cfg)
 def test_invalid_save_retains_previous_settings(self):
  cfg=self.config();before=(self.root/controls.PATH).read_bytes();cfg['mode']='LIVE'
  with self.assertRaises(ValueError):save_settings(self.root,'strategies',cfg)
  self.assertEqual(before,(self.root/controls.PATH).read_bytes())
 def test_stage_and_next_session_entry_roundtrip_reconciles(self):
  self.staged();s,b,out=self.execute();self.assertTrue(s['positions'],out);p=s['positions'][0];self.assertEqual(p['strategy_version'],PARTICIPATION);self.assertIsNone(p['target_inr']);self.assertEqual(p['stop_inr'],90);self.assertEqual(p['participation_entry_session'],'2026-11-23');self.assertEqual(reconcile(s)['status'],'BALANCED');self.assertLessEqual(p['quantity']*p['average_cost_inr'],.25*400000);self.assertEqual(self.state()['positions'],s['positions'])
 def test_verified_quote_without_instrument_id_can_enter(self):
  class NormalProviderQuote(Tape):
   def fetch_quote(self,ticker,**kw):
    quote=super().fetch_quote(ticker,**kw);quote.pop('instrument_id');return quote
  self.staged();s,b,out=self.execute(NormalProviderQuote())
  self.assertTrue(s['positions'],out)
  self.assertEqual(s['orders'][0]['instrument_id'],'NSE:DEMO-EQ')
  self.assertEqual(reconcile(s)['status'],'BALANCED')

 def test_disabled_staged_buys_cancel_without_fill(self):
  self.staged();before=self.state()['cash_inr'];self.config(enabled=False);s=self.state();self.assertEqual(s['overnight_batches'][0]['status'],'CANCELLED');self.assertEqual(s['cash_inr'],before);self.assertFalse(s['positions']);self.assertFalse(self.execute()[0]['positions'])
 def test_partial_fill_then_profile_change_keeps_holding_and_releases_buy(self):
  self.staged();s,b,out=self.execute(Tape(depth=7));self.assertEqual(s['positions'][0]['quantity'],7,out);before=deepcopy(s['positions']);cash=s['cash_inr'];self.config(LEGACY['swing']);after=self.state();self.assertEqual(after['positions'],before);self.assertEqual(after['cash_inr'],cash);self.assertEqual(after['orders'][0]['status'],'CANCELLED');self.assertEqual(after['orders'][0]['reserved_inr'],0);self.assertEqual(reconcile(after)['status'],'BALANCED')
 def test_disabled_existing_protective_sell_can_fill_with_original_contract(self):
  self.staged();s,b,_=self.execute();p=s['positions'][0];self.config(enabled=False);s=self.state();b=LocalPaperBroker(s,{**ov._broker_settings(s),'session_root':str(self.root),'intraday_book_required':True,'max_quote_age_seconds':30});q=Tape(price=85).fetch_quote(NAME);order=b.submit({'id':'SWINGM|test-stop','ticker':NAME,'instrument_id':p['instrument_id'],'signal_id':p['signal_id'],'side':'SELL','quantity':p['quantity'],'reserved_inr':0,'reason':'STOP_OR_TRAIL','source_strategy':'swing','risk_fingerprint':'stop'},OPEN);fill=b.fill(order,OPEN,q,1000000,'2026-11-23T09:16:00+05:30');self.assertIsNotNone(fill);self.assertEqual(order['strategy_version'],PARTICIPATION);self.assertEqual(reconcile(s)['status'],'BALANCED')
 def test_entry_window_expiry_never_creates_fill(self):
  self.staged();s,b,out=self.execute(Tape(at=OPEN.replace(hour=9,minute=20)));self.assertFalse(s['positions']);self.assertEqual(s['overnight_batches'][0]['status'],'EXPIRED');self.assertEqual(s['cash_inr'],400000)
 def test_large_open_gap_cannot_enter(self):
  self.staged();s,b,out=self.execute(Tape(price=105));self.assertFalse(s['positions']);self.assertFalse(s['orders'])
 def test_future_depth_cannot_change_staged_order_identifiers(self):
  self.staged();before=self.state()['overnight_batches'];self.execute(Tape(at=OPEN.replace(minute=15),depth=0));self.assertEqual(self.state()['overnight_batches'],before)
 def test_missing_held_mark_blocks_new_risk(self):
  self.staged();s,b,out=self.execute(Tape(depth=7));order=s['orders'][0];s['last_marks']={};s['participation_last_eod']='2026-11-20';allowed,reason=fill_room(s,b,order,OPEN,Tape().fetch_quote(NAME),dec('100.10'),1,dec(1));self.assertEqual(allowed,0);self.assertIn('HELD_MARK',reason)
 def test_journal_uses_frozen_completed_close_trail_not_live_eight_percent(self):
  from india_trader.overnight_trigger_journal import _event_for
  self.staged();s,b,_=self.execute();p=s['positions'][0];q=Tape(price=105).fetch_quote(NAME)
  self.assertIsNone(_event_for(p,'swing',q,OPEN,120.))
 def test_eod_trail_changes_only_custom_holding_and_queues_market_exit(self):
  self.staged();s,b,_=self.execute();p=s['positions'][0];chart=rows(end=OPEN.date());chart[-1].update(open=110,high=125,low=100,close=120);report={'status':'SCANNED','participation':{'ranked':{},'market_exit':True}};manager=type('M',(),{'fetch_daily_history':lambda _,t,d:{'provider':'UPSTOX','bars':chart}})()
  with patch('india_trader.participation_swing_runtime.collect',return_value=report),patch('india_trader.nifty500_universe.current_nifty500_master',return_value={NAME:'X'}):
   r=inspect_eod(self.root,s,b,manager,OPEN.date(),OPEN.replace(hour=18));self.assertEqual(r['status'],'PARTICIPATION_EXITS_QUEUED');self.assertEqual(p['trailing_stop_inr'],108);self.assertEqual(b.pending(side='SELL')[0]['strategy_version'],PARTICIPATION);self.assertEqual(s['cash_inr'],self.state()['cash_inr'])

 def test_unstamped_buy_cannot_bypass_selected_profile(self):
  self.config();s=self.state();b=LocalPaperBroker(s,{'session_root':str(self.root)})
  with self.assertRaisesRegex(ValueError,'STRATEGY_DISABLED_OR_CHANGED'):b.submit({'side':'BUY','ticker':NAME},OPEN)
 def test_partial_fill_restart_does_not_reuse_consumed_quote_depth(self):
  self.staged();s,b,out=self.execute(Tape(depth=7));cash=s['cash_inr'];s,b,out=self.execute(Tape(depth=7));self.assertEqual(s['positions'][0]['quantity'],7);self.assertEqual(s['cash_inr'],cash);self.assertEqual(reconcile(s)['status'],'BALANCED')
 def test_market_monitor_resumes_partial_fill_with_fresh_evidence(self):
  from india_trader.swing_protection import once
  self.staged();s,b,out=self.execute(Tape(depth=7));tape=Tape(at=OPEN.replace(minute=18));result=once(self.root,now=tape.at,manager=tape);s=self.state();self.assertGreater(s['positions'][0]['quantity'],7,result);self.assertEqual(len(s['orders']),1);self.assertEqual(reconcile(s)['status'],'BALANCED')
 def test_existing_pending_sell_is_unchanged_by_switch(self):
  self.staged();s,b,out=self.execute();p=s['positions'][0];sell=b.submit({'id':'SWINGM|preserved','ticker':NAME,'instrument_id':p['instrument_id'],'signal_id':p['signal_id'],'side':'SELL','quantity':p['quantity'],'reserved_inr':0,'reason':'STOP_OR_TRAIL','source_strategy':'swing','risk_fingerprint':'preserved'},OPEN);_save(self.path,s);old=deepcopy(sell);self.config(LEGACY['swing']);after=self.state();self.assertEqual(next(o for o in after['orders'] if o['id']==sell['id']),old)
 def test_all_account_preferences_are_isolated(self):
  with tempfile.TemporaryDirectory() as tmp:
   other=Path(tmp);cfg=controls.load(other);cfg['intraday']['enabled']=False;save_settings(other,'strategies',cfg);self.assertTrue(controls.load(self.root)['intraday']['enabled']);self.assertFalse(controls.load(other)['intraday']['enabled'])
 def test_overnight_settings_display_effective_enable_switch(self):
  self.config(enabled=False);self.assertFalse(load_settings(self.root,'overnight')['swing']['enabled'])
 def test_authenticated_strategy_api_and_reload(self):
  from fastapi.testclient import TestClient
  from india_trader.web_api import create_app
  import secrets
  token=secrets.token_urlsafe(36);client=TestClient(create_app(self.root,token=token));cfg=controls.load(self.root);cfg['intraday']['enabled']=False
  self.assertEqual(client.put('/api/settings/strategies',json=cfg).status_code,401)
  response=client.put('/api/settings/strategies',json=cfg,headers={'Authorization':'Bearer '+token});self.assertEqual(response.status_code,200);self.assertFalse(response.json()['restart_workers']);self.assertEqual(controls.load(self.root),cfg)
 def test_original_capital_action_evidence_supports_participation(self):
  from tests.test_swing_corporate_adjust_stage3 import paper,AT
  from india_trader.swing_corporate_adjust import apply
  from fractions import Fraction
  with patch('tests.test_swing_corporate_adjust_stage3.PROFILE',PARTICIPATION):s=paper()
  p=s['positions'][0];p['participation_close_high_inr']=1100;cash=s['cash_inr'];history=deepcopy(s['events']);apply(s,p,when=AT,official={'sha256':'a'*64,'ex_date':AT.date().isoformat(),'purpose':'Bonus1:1'},provider_sha256='b'*64,factor=Fraction(2,1));self.assertEqual(p['quantity'],20);self.assertEqual(p['participation_close_high_inr'],550);self.assertEqual(s['cash_inr'],cash);self.assertEqual(s['events'][:len(history)],history);self.assertEqual(reconcile(s)['status'],'BALANCED')
 def test_verified_collect_excludes_unknown_sector_without_changing_prices(self):
  from india_trader.participation_swing_runtime import collect
  symbols=[f'N{i}.NS' for i in range(10)];chart=rows();audit={t:{'adjusted_prices_verified':True,'sector':'TECH'} for t in symbols};audit[symbols[0]]['sector']=None;fetch=lambda t,d:{'provider':'UPSTOX','bars':chart}
  with patch('india_trader.nifty500_universe.current_nifty500_master',return_value=dict.fromkeys(symbols,'TEST')),patch('india_trader.positional_eligibility.load',return_value=audit):
   r=collect(symbols,root=self.root,now=SOURCE,as_of=SOURCE.date(),paper_snapshot={'active_strategy_version':PARTICIPATION,'cash':400000,'positions':{},'position_records':[]},history_fetcher=fetch);self.assertEqual(r['status'],'SCANNED');self.assertEqual(r['universe_coverage']['valid'],10);self.assertEqual(r['rank_universe_exclusions'],{symbols[0]:'SECTOR_UNVERIFIED'})
 def test_missing_price_adjustment_evidence_blocks_the_peer_scan(self):
  from india_trader.participation_swing_runtime import collect
  symbols=[f'N{i}.NS' for i in range(10)];chart=rows();fetch=lambda t,d:{'provider':'UPSTOX','bars':chart}
  with patch('india_trader.nifty500_universe.current_nifty500_master',return_value=dict.fromkeys(symbols,'TEST')),patch('india_trader.positional_eligibility.load',return_value={}):
   r=collect(symbols,root=self.root,now=SOURCE,as_of=SOURCE.date(),paper_snapshot={'active_strategy_version':PARTICIPATION,'cash':400000,'positions':{},'position_records':[]},history_fetcher=fetch);self.assertEqual(r['status'],'INCOMPLETE_UNIVERSE_RESEARCH_ONLY');self.assertFalse(r['signals'])

 def _corporate_scan(self,change=None,held=False,failed=False):
  from india_trader.participation_swing_runtime import collect
  symbols=[f'N{i}.NS' for i in range(10)];chart=rows();audit={t:{'adjusted_prices_verified':True,'sector':'TECH'} for t in symbols}
  audit[symbols[0]].update(as_of='2026-11-20',adjusted_prices_verified=False,corporate_action_evidence_missing=False,unadjusted_price_history_has_actions=True,source_instrument_isin='TEST',corporate_action_evidence_sha256='a'*64,nse_corporate_action_evidence_sha256='b'*64)
  if change:change(audit[symbols[0]])
  def fetch(t,d):
   if failed and t==symbols[0]:raise ValueError('PROVIDER_OUTAGE')
   return {'provider':'UPSTOX','bars':chart}
  with patch('india_trader.nifty500_universe.current_nifty500_master',return_value=dict.fromkeys(symbols,'TEST')),patch('india_trader.positional_eligibility.load',return_value=audit):
   r=collect(symbols,root=self.root,now=SOURCE,as_of=SOURCE.date(),paper_snapshot={'active_strategy_version':PARTICIPATION,'cash':400000,'positions':{symbols[0]:1} if held is True else {},'position_records':[{'ticker':symbols[0]}] if held=='records' else []},history_fetcher=fetch)
  return r
 def test_documented_unadjusted_capital_action_excludes_only_affected_security(self):
  r=self._corporate_scan();self.assertEqual(r['status'],'SCANNED');self.assertTrue(r['universe_coverage']['complete']);self.assertEqual(r['universe_coverage']['valid'],10);self.assertEqual(r['universe_coverage']['rank_input_histories'],9);self.assertEqual(r['universe_coverage']['corporate_action_excluded'],1);self.assertEqual(r['rank_universe_exclusions'],{'N0.NS':'CORPORATE_ACTION_ADJUSTMENT_REVIEW'});self.assertNotIn('N0.NS',r['source_quality']);self.assertFalse(any(x['ticker']=='N0.NS' for x in r['signals']))
 def test_missing_or_unmatched_action_proof_cannot_be_treated_as_exclusion(self):
  for key,value in [('as_of','2026-11-19'),('corporate_action_evidence_missing',True),('unadjusted_price_history_has_actions',False),('source_instrument_isin','OTHER'),('corporate_action_evidence_sha256','bad'),('nse_corporate_action_evidence_sha256',None)]:
   with self.subTest(key=key):
    r=self._corporate_scan(lambda row:row.update({key:value}));self.assertEqual(r['status'],'INCOMPLETE_UNIVERSE_RESEARCH_ONLY');self.assertFalse(r['universe_coverage']['paper_staging_eligible']);self.assertFalse(r['signals'])
 def test_provider_outage_still_blocks_even_for_known_corporate_action(self):
  r=self._corporate_scan(failed=True);self.assertEqual(r['status'],'INCOMPLETE_UNIVERSE_RESEARCH_ONLY');self.assertFalse(r['signals']);self.assertFalse(r['universe_coverage']['complete'])
 def test_existing_affected_holding_keeps_account_review_gate(self):
  r=self._corporate_scan(held=True);self.assertEqual(r['status'],'BLOCKED_PARTICIPATION_HELD_ADJUSTMENT_REVIEW');self.assertFalse(r['universe_coverage']['paper_staging_eligible']);self.assertFalse(r['signals']);self.assertEqual(r['held_adjustment_review'],['N0.NS']);self.assertEqual(self._corporate_scan(held='records')['status'],'BLOCKED_PARTICIPATION_HELD_ADJUSTMENT_REVIEW')
 def test_verified_adjustment_restores_security_to_rank_inputs(self):
  r=self._corporate_scan(lambda row:row.update(adjusted_prices_verified=True));self.assertEqual(r['status'],'SCANNED');self.assertFalse(r['rank_universe_exclusions']);self.assertEqual(r['universe_coverage']['rank_input_histories'],10)
 def test_recovered_exchange_prices_are_used_instead_of_raw_provider_history(self):
  import hashlib
  from india_trader.positional_evidence_recovery import _digest
  corrected=rows(n=260)
  def adjusted(meta):meta.update(adjusted_prices_verified=True,as_of='2026-11-20',_verified_adjusted_ticker='N0.NS',_verified_adjusted_history=corrected,price_history_provider='NSE',price_history_sha256=_digest(corrected))
  # Match the latest mark while retaining a different verified historical window.
  corrected[-1].update({k:rows()[-1][k] for k in ('open','high','low','close')})
  r=self._corporate_scan(adjusted);self.assertEqual(r['status'],'SCANNED');self.assertEqual(r['source_quality']['N0.NS']['provider'],'NSE');self.assertEqual(r['source_quality']['N0.NS']['sha256'],hashlib.sha256(json.dumps(corrected,sort_keys=True,allow_nan=False).encode()).hexdigest())

 def test_disabled_market_monitor_still_executes_participation_stop(self):
  from india_trader.swing_protection import once
  self.staged();s,b,out=self.execute();self.config(enabled=False);tape=Tape(at=OPEN.replace(minute=18),price=85);result=once(self.root,now=tape.at,manager=tape);after=self.state();self.assertFalse(after['positions'],result);self.assertEqual(after['orders'][-1]['side'],'SELL');self.assertEqual(after['orders'][-1]['strategy_version'],PARTICIPATION);self.assertEqual(reconcile(after)['status'],'BALANCED')
 def test_corrupt_entry_preferences_do_not_prevent_protective_sell(self):
  from india_trader.swing_protection import once
  self.staged();s,b,out=self.execute();(self.root/controls.PATH).write_text('{broken',encoding='utf-8');tape=Tape(at=OPEN.replace(minute=18),price=85);result=once(self.root,now=tape.at,manager=tape);self.assertFalse(self.state()['positions'],result);self.assertEqual(result['entry_events'][0]['status'],'STRATEGY_CONTROLS_UNAVAILABLE_NO_BUYS')
 def test_all_desks_off_skips_automated_universe_fetch(self):
  from india_trader.overnight_universe import once
  cfg=self.config(enabled=False);cfg['positional']['enabled']=False;save_settings(self.root,'strategies',cfg)
  with patch('india_trader.overnight_universe._members',side_effect=AssertionError('No scan allowed')):self.assertEqual(once(self.root,now=SOURCE)['status'],'DISABLED')

 def test_four_stock_batch_sizes_each_entry_from_equity_not_remaining_cash(self):
  self.config();report=self.report();source=deepcopy(report['signals'][0]);report['signals']=[];report['source_quality']={}
  for i in range(4):
   t=f'PEER{i}.NS';sector=f'SECTOR{i}';report['signals'].append({**source,'ticker':t,'sector':sector,'score':.95-i*.01});report['source_quality'][t]={'provider':'UPSTOX','latest_date':'2026-11-20','sector':sector,'adjusted_prices_verified':True}
  ov.stage(self.root,'swing',report,now=SOURCE);s,b,out=self.execute();self.assertEqual(len(s['positions']),4,out);quantities=[p['quantity'] for p in s['positions']];self.assertGreaterEqual(quantities[1],.9*quantities[0]);self.assertLessEqual(sum(p['quantity']*p['average_cost_inr'] for p in s['positions']),.9*400000);self.assertGreaterEqual(s['cash_inr'],.1*(s['cash_inr']+sum(p['quantity']*100 for p in s['positions'])));self.assertEqual(reconcile(s)['status'],'BALANCED')

 def test_gemini_intraday_selection_disables_committee_without_rewriting_ai_preference(self):
  from india_trader.ai_committee import AICommittee,load_config
  cfg=load_settings(self.root,'paper');cfg['ai_debate_enabled']=True;save_settings(self.root,'paper',cfg);choices=controls.load(self.root);choices['intraday']['strategy_version']=CANDIDATES['intraday'];save_settings(self.root,'strategies',choices);self.assertFalse(load_settings(self.root,'paper')['ai_debate_enabled']);self.assertTrue(json.loads((self.root/'trader/settings/paper_lifecycle.json').read_text())['ai_debate_enabled']);worker=AICommittee(load_config(),state_path=self.root/'trader/state/ai-committee.json',adapter=object());self.assertEqual(worker.review(engine_path=self.root/'missing-engine.json',now=OPEN)['status'],'DISABLED')

 def test_legacy_broker_settings_cannot_bypass_participation_provider_check(self):
  self.staged();s,b,out=self.execute(Tape(depth=7));order=s['orders'][0];b=LocalPaperBroker(s,{**ov._broker_settings(s),'session_root':str(self.root)});quote=Tape().fetch_quote(NAME);quote['provider']='YAHOO';quote['entry_ready']=False;fill=b.fill(order,OPEN,quote,1000000,'2026-11-23T09:16:00+05:30');self.assertIsNone(fill);self.assertEqual(s['positions'][0]['quantity'],7);self.assertEqual(order['pending_reason'],'PARTICIPATION_VERIFIED_QUOTE_REQUIRED')
 def test_legacy_broker_settings_cannot_bypass_participation_quote_freshness(self):
  self.staged();s,b,out=self.execute(Tape(depth=7));order=s['orders'][0];b=LocalPaperBroker(s,{**ov._broker_settings(s),'session_root':str(self.root)});quote=Tape().fetch_quote(NAME);quote['time']=(OPEN+timedelta(seconds=1)).isoformat();fill=b.fill(order,OPEN,quote,1000000,'2026-11-23T09:16:00+05:30');self.assertIsNone(fill);self.assertEqual(s['positions'][0]['quantity'],7);self.assertEqual(order['pending_reason'],'PARTICIPATION_FRESH_QUOTE_REQUIRED')

 def test_quote_entry_window_uses_ist_even_if_caller_clock_is_utc(self):
  from datetime import timezone
  self.staged();s,b,out=self.execute(Tape(depth=7));order=s['orders'][0];b=LocalPaperBroker(s,{**ov._broker_settings(s),'session_root':str(self.root)});utc=datetime(2026,11,23,9,17,tzinfo=timezone.utc);quote=Tape().fetch_quote(NAME);quote['time']=utc.isoformat();fill=b.fill(order,utc,quote,1000000,'2026-11-23T09:16:00+05:30');self.assertIsNone(fill);self.assertEqual(order['pending_reason'],'PARTICIPATION_OPEN_WINDOW_EXPIRED');self.assertEqual(s['positions'][0]['quantity'],7)

class SignalTests(unittest.TestCase):
 def test_completed_feature_matches_manual_asof_definition(self):
  r=rows();f=features(r,date(2026,11,20));c=np.array([x['close'] for x in r]);self.assertAlmostEqual(f['r20'].iloc[-1],c[-1]/c[-21]-1);self.assertAlmostEqual(f['r126'].iloc[-1],c[-1]/c[-127]-1);self.assertEqual(f['mean_volume20'].iloc[-1],500000);self.assertEqual(f['pressure20'].iloc[-1],1);self.assertTrue(f['valid'].iloc[-1])
 def test_future_completed_bar_rejected(self):
  with self.assertRaisesRegex(ValueError,'NONCANONICAL'):features(rows(end=date(2026,11,23)),date(2026,11,20))
 def test_insufficient_history_does_not_enter_rank_universe(self):self.assertFalse(features(rows(n=259),date(2026,11,20))['valid'].iloc[-1])
 def test_zero_volume_in_required_history_disqualifies(self):
  r=rows();r[-20]['volume']=0;self.assertFalse(features(r,date(2026,11,20))['valid'].iloc[-1])
 def test_rank_and_two_close_market_exit_are_causal(self):
  chart=rows();frames={f'N{i}.NS':features([{**r,'close':r['close']+i*.01,'high':r['high']+i*.01} for r in chart],date(2026,11,20)) for i in range(10)};index=pd.DataFrame({'close':np.linspace(1000,1300,len(chart))},index=pd.to_datetime([r['date'] for r in chart]));out=screen_frames(frames,index,date(2026,11,20));self.assertTrue(out['risk_on']);self.assertFalse(out['market_exit']);index.iloc[-2:,0]=100;self.assertTrue(screen_frames(frames,index,date(2026,11,20))['market_exit'])
 def test_weekly_entry_skips_special_session_and_holiday(self):
  def trading(d,**kw):return (d.weekday()<5 and d!=date(2026,11,23)) or d==date(2026,11,21),'SYNTHETIC_TEST_CALENDAR'
  def session(d,**kw):return (time(18),time(19)) if d==date(2026,11,21) else None if d==date(2026,11,23) else (time(9,15),time(15,30)) if d.weekday()<5 else None
  with patch('india_trader.market_scanner.trading_day',side_effect=trading),patch('india_trader.market_scanner.session',side_effect=session):self.assertEqual(weekly_entry_day(date(2026,11,20),root='.',now=SOURCE),date(2026,11,24))
 def test_weekly_entry_skips_remainder_of_source_week(self):
  source=date(2026,11,23);clock=datetime(2026,11,23,18,15,tzinfo=IST)
  self.assertEqual(weekly_entry_day(source,root='.',now=clock),date(2026,11,30))

if __name__=='__main__':unittest.main()
