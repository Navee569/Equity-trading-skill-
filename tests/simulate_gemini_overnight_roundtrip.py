"""Offline SYNTHETIC fixtures through actual Gemini scans, broker and monitors.
No network, VM access, or production-state paths. Not market/performance evidence.
"""
from __future__ import annotations
import copy, gzip, hashlib, json, sys
from contextlib import ExitStack
from datetime import date, datetime, time, timedelta
from pathlib import Path
from unittest.mock import patch

REPO=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(REPO))
from india_trader.core import IST
from india_trader import overnight_paper as ov, swing_protection
from india_trader import swing_donchian_scan, positional_momentum_scan
from india_trader.paper_accounting import report as accounting, reconcile
from india_trader.protection_latency import report as latency_report
from india_trader.market_scanner import NSE_HOLIDAYS
from tests.test_swing_donchian_stage3 import bars as swing_fixture
from tests.test_positional_momentum_stage2 import bars as pos_fixture

OUT=REPO/'trader/simulations'/('gemini-roundtrip-'+datetime.now(IST).strftime('%Y%m%dT%H%M%S'))
SOURCE=date(2026,10,30)
MEMBERS={f'SIM{i:03}.NS':'IN'+str(i).zfill(10) for i in range(500)}
SYNTHETIC='SYNTHETIC_OFFLINE_FIXTURE_NOT_REAL_BROKER_OR_EXCHANGE_EVIDENCE'

def day_after(day):
 d=day+timedelta(days=1)
 while d.weekday()>=5 or d.isoformat() in NSE_HOLIDAYS:d+=timedelta(days=1)
 return d

def sessions(end,count=270):
 days=[];d=end
 while len(days)<count:
  if d.weekday()<5 and d.isoformat() not in NSE_HOLIDAYS:days.append(d)
  d-=timedelta(days=1)
 return sorted(days)

def date_rows(rows,end):
 ds=sessions(end,len(rows))
 return [{**r,'date':d.isoformat()} for r,d in zip(rows,ds)]

def save(path,value):
 path.parent.mkdir(parents=True,exist_ok=True)
 path.write_text(json.dumps(value,indent=2,allow_nan=False),encoding='utf-8')

def stamp(day,hour,minute=0,second=0):return datetime.combine(day,time(hour,minute,second),IST)

def event_fixture(root,as_of,members,*,entry_day,now,**kw):
 return {'schema':1,'as_of':str(as_of),'entry_day':str(entry_day),'captured_at':now.isoformat(),
  'horizon_sessions':[str(entry_day)],'members_sha256':hashlib.sha256('\n'.join(sorted(members)).encode()).hexdigest(),
  'sources':{k:{'source_url':'https://synthetic.invalid/'+k,'sha256':hashlib.sha256((k+str(as_of)).encode()).hexdigest(),'market_row_count':len(members)} for k in ('board','calendar','nse_actions')},
  'stocks':{t:{'clear':True,'blackout':[]} for t in members},'paper_only':True,'orders_possible':False,
  'point_in_time_historically_verified':False,'simulation_source':SYNTHETIC}

def runtime_fixture(day,*,now=None,**kw):
 return {'kind':'NORMAL','date':str(day),'start_at':stamp(day,9,15).isoformat(),'end_at':stamp(day,15,15).isoformat(),'simulation_source':SYNTHETIC}

class Feed:
 def __init__(self,strategy):
  self.strategy=strategy;self.now=stamp(SOURCE,18,30);self.prices={};self.outage=False;self.stale=False;self.depth=100000
  self.history={};self.calls=[]
  for i,t in enumerate(MEMBERS):
   if strategy=='swing':rows=swing_fixture(sudden_breakout=(i==0))
   else:rows=pos_fixture(rate=.0006+.0002*i if i<4 else .0001,base=500 if i<4 else 10)
   self.history[t]=date_rows(rows,SOURCE)
  self.history['^NIFTY500']=date_rows(pos_fixture(rate=.0015,wiggle=.001,base=20000),SOURCE)
  self.history['^INDIAVIX']=date_rows(pos_fixture(rate=0,wiggle=.001,base=20),SOURCE)
 def fetch_daily_history(self,ticker,end_day,**kw):
  end_day=date.fromisoformat(end_day) if isinstance(end_day,str) else end_day
  assert end_day<=self.now.date(),'future source request'
  rows=[copy.deepcopy(x) for x in self.history[ticker] if x['date']<=str(end_day)]
  self.calls.append({'kind':'DAILY','ticker':ticker,'as_of':str(end_day),'latest':rows[-1]['date']})
  return {'provider':'UPSTOX','source':SYNTHETIC,'bars':rows,'orders_possible':False}
 def fetch_daily(self,ticker,end_day=None):return self.fetch_daily_history(ticker,end_day)
 def fetch_quote(self,ticker,require_fresh=True,max_age_seconds=30):
  if self.outage:raise ValueError('SYNTHETIC_QUOTE_OUTAGE')
  p=round(float(self.prices.get(ticker,self.history[ticker][-1]['close'])),2)
  at=self.now-timedelta(seconds=180 if self.stale else 1)
  return {'ticker':ticker,'provider':'UPSTOX','source':SYNTHETIC,'entry_ready':True,'price':p,
   'bid':round(p-.05,2),'ask':round(p+.05,2),'bid_quantity':self.depth,'ask_quantity':self.depth,'time':at.isoformat()}
 def fetch_candles(self,ticker,range_,interval=1,**kw):
  assert interval==1
  p=round(float(self.prices.get(ticker,self.history[ticker][-1]['close'])),2)
  at=self.now.replace(second=0,microsecond=0)-timedelta(minutes=1)
  assert at+timedelta(minutes=1)<=self.now-timedelta(seconds=1)
  return {'provider':'UPSTOX','source':SYNTHETIC,'entry_ready':True,
   'bars':[{'timestamp':at.isoformat(),'open':p,'high':p+2,'low':max(.01,p-2),'close':p,'volume':1000000}]}
 def close_day(self,day,prices):
  assert stamp(day,18,30)>=self.now
  self.now=stamp(day,18,30)
  for t in list(self.history):
   previous=self.history[t][-1]['close'];p=prices.get(t,previous*(1.001 if t=='^NIFTY500' else 1))
   self.history[t].append({'date':str(day),'open':previous,'high':max(previous,p)*1.005,'low':min(previous,p)*.995,'close':p,'volume':1000000})

def write_evidence(root,day,members=None):
 members=MEMBERS if members is None else members
 items={t:{'as_of':str(day),'sector':'SECTOR_'+str(i%10),'adjusted_prices_verified':True,
  'surveillance_verified':True,'circuit_history_verified':True,'asm_stage':0,'gsm_stage':0,'t2t':False,
  'circuit_hits_126':0,'circuit_hits_120':0,'circuit_hits_5':0,'future_price_actions':[],
  'source_instrument_isin':isin,'simulation_source':SYNTHETIC} for i,(t,isin) in enumerate(members.items())}
 audit={'schema':1,'as_of':str(day),'benchmark':'NIFTY500','source_kind':'DATED_EXCHANGE_AND_ADJUSTMENT_AUDIT',
 'captured_at':stamp(day,18).isoformat(),'universe_sha256':hashlib.sha256('\n'.join(sorted(members)).encode()).hexdigest(),
 'source':{k:'https://synthetic.invalid/'+k for k in ('sector','surveillance','circuit','adjustments')},
 'stocks':items,'paper_only':True,'orders_possible':False,'simulation_source':SYNTHETIC}
 save(root/'trader/state/overnight/eligibility'/f'{day}.json',audit)

def state(root,strategy):return ov._load(ov._path(root,strategy),strategy)

def fills_of(ledger):
 orders={o['id']:o for o in ledger['orders']}
 return [{**e,'side':orders[e['order_id']]['side']} for e in ledger['events'] if e['kind']=='SIMULATED_FILL']

def cycle(root,strategy,feed,at,name):
 feed.now=at
 result=swing_protection.once(root,strategy=strategy,manager=feed,now=at)
 save(root/'steps'/f'{name}.json',result)
 assert reconcile(state(root,strategy))['status']=='BALANCED'
 assert result.get('latency_telemetry_status') != 'UNAVAILABLE',result
 return result

def scenario(strategy,exit_kind):
 root=OUT/(strategy+'-'+exit_kind);root.mkdir(parents=True)
 feed=Feed(strategy);now=stamp(SOURCE,18,30);case_members=dict(MEMBERS)
 ov.initialize(root,strategy,200000,now=now)
 (ov.activate_swing_donchian if strategy=='swing' else ov.activate_positional_momentum)(root,now=now)
 write_evidence(root,SOURCE)
 with ExitStack() as stack:
  stack.enter_context(patch('india_trader.nifty500_universe.current_nifty500_master',return_value=case_members))
  stack.enter_context(patch('india_trader.swing_nse_events.collect',side_effect=event_fixture))
  stack.enter_context(patch('india_trader.market_session_runtime.current_window',side_effect=runtime_fixture))
  scan=(swing_donchian_scan.screen if strategy=='swing' else positional_momentum_scan.screen)(list(MEMBERS),root=root,now=now,as_of=SOURCE,paper_snapshot=ov.snapshot(root,strategy),manager=feed)
  save(root/'steps/01-scan.json',scan)
  payload=json.dumps({'source':SYNTHETIC,'members':MEMBERS,'daily_histories':feed.history},allow_nan=False).encode()
  (root/'sources').mkdir(exist_ok=True)
  (root/'sources/daily-inputs.json.gz').write_bytes(gzip.compress(payload))
  rows=scan['signals'] if strategy=='swing' else [p for p in scan['proposals'] if p['change_shares']>0]
  assert rows,(strategy,'NO_SYNTHETIC_SIGNAL',scan.get('excluded'))
  if strategy=='swing':
   audit=ov.monitor_eod(root,strategy,manager=feed,now=now);save(root/'steps/02-initial-eod-risk.json',audit)
  staged=ov.stage(root,strategy,scan,now=now);save(root/'steps/03-stage.json',staged)
  repeat=ov.stage(root,strategy,scan,now=now);assert repeat['batch_id']==staged['batch_id']
  assert not state(root,strategy)['orders']
  entry_day=day_after(SOURCE);entry=stamp(entry_day,9,21,50) if strategy=='swing' else stamp(entry_day,10,5,50)
  # Valid scan day cannot itself produce a BUY.
  same=cycle(root,strategy,feed,stamp(SOURCE,18,45),'04-no-same-day-buy')
  assert not state(root,strategy)['positions']
  early=stamp(entry_day,9,19,50) if strategy=='swing' else stamp(entry_day,9,59,50)
  cycle(root,strategy,feed,early,'04b-entry-window-not-open')
  assert not state(root,strategy)['positions']
  feed.depth=10
  bought=cycle(root,strategy,feed,entry,'05-entry-first-partial')
  first=state(root,strategy)
  assert first['positions'] and any(o['status']=='PARTIAL' for o in first['orders'] if o['side']=='BUY')
  feed.depth=100000
  # Drive worker cycles, as in the real runner. Later symbols require fresh
  # marks for newly held names; never waive the exposure gate to fill a batch.
  for attempt in range(1,10):
   entry_tick=entry+timedelta(minutes=attempt)
   bought=cycle(root,strategy,feed,entry_tick,f'05-entry-cycle-{attempt:02}')
   orders=state(root,strategy)['orders']
   if len([o for o in orders if o['side']=='BUY' and o['status']=='FILLED'])==len(rows):
    entry=entry_tick;break
  ledger=state(root,strategy)
  assert len([o for o in ledger['orders'] if o['side']=='BUY' and o['status']=='FILLED'])==len(rows),(strategy,'BATCH_NOT_FINISHED',bought)
  assert ledger['positions'],(strategy,'BUY_DID_NOT_FILL',bought)
  quantities={p['ticker']:p['quantity'] for p in ledger['positions']}
  prices={p['ticker']:p['initial_fill_inr'] for p in ledger['positions']}
  buy_events=[x for x in fills_of(ledger) if x['side']=='BUY']
  # Read persisted state and run another worker pass: no duplicate BUY.
  cycle(root,strategy,feed,entry,'06-restart-same-observation')
  after=state(root,strategy)
  assert len([e for e in fills_of(after) if e['side']=='BUY'])==len(buy_events)
  if exit_kind=='profit':
   raised={t:p*1.25 for t,p in prices.items()}
   feed.close_day(entry_day,raised)
   if strategy=='positional':
    # A synthetic index removal exercises a real structural SELL after a
    # favorable price move. It is not a fixed profit target or a real event.
    for i,t in enumerate(prices):
     case_members.pop(t);case_members[f'SIM{800+i:03}.NS']='IN'+str(800+i).zfill(10)
   write_evidence(root,entry_day,case_members)
   eod=ov.monitor_eod(root,strategy,manager=feed,now=feed.now);save(root/'steps/07-profitable-eod-observation.json',eod)
   if strategy=='swing':
    assert not any(o['side']=='SELL' and o['status'] in ('PENDING','PARTIAL') for o in state(root,strategy)['orders'])
    next_day=day_after(entry_day)
    retrace={p['ticker']:p['trailing_stop_inr']*.995 for p in state(root,strategy)['positions']}
    assert all(retrace[t]>prices[t] for t in prices),'synthetic profitable trail was not established'
    feed.close_day(next_day,retrace);write_evidence(root,next_day)
    eod=ov.monitor_eod(root,strategy,manager=feed,now=feed.now);save(root/'steps/07b-profitable-trailing-exit-decision.json',eod)
    feed.prices={t:p*.995 for t,p in retrace.items()};sell_day=day_after(next_day)
   else:
    feed.prices={t:p*.995 for t,p in raised.items()};sell_day=day_after(entry_day)
   assert any(o['side']=='SELL' and o['status'] in ('PENDING','PARTIAL') for o in state(root,strategy)['orders'])
   sold=cycle(root,strategy,feed,stamp(sell_day,10,6,50),'08-profitable-sell')
  elif exit_kind=='emergency':
   feed.prices={p['ticker']:p.get('catastrophe_stop_inr',p['stop_inr'])*.98 for p in after['positions']}
   # Missing/stale executable evidence cannot produce a fake SELL.
   feed.stale=True;no_fill=cycle(root,strategy,feed,entry+timedelta(minutes=1),'07-stale-quote-block')
   assert not no_fill['fills'];assert state(root,strategy)['positions']
   feed.stale=False
   sold=cycle(root,strategy,feed,entry+timedelta(minutes=2),'08-emergency-or-dip-observation')
   if strategy=='positional':
    # POS_MOMENTUM deliberately has completed-close structural exits, not
    # an intraday emergency stop. Verify the dip alone does not sell.
    assert not sold['fills'] and state(root,strategy)['positions']
    close_prices={p['ticker']:p['initial_fill_inr']*.79 for p in state(root,strategy)['positions']}
    feed.close_day(entry_day,close_prices);write_evidence(root,entry_day)
    eod=ov.monitor_eod(root,strategy,manager=feed,now=feed.now);save(root/'steps/08b-dip-confirmed-at-eod.json',eod)
    feed.prices={t:p*.995 for t,p in close_prices.items()}
    sold=cycle(root,strategy,feed,stamp(day_after(entry_day),10,6,50),'08c-positional-eod-authorized-sell')
  else:
   close_prices={p['ticker']:(p['initial_fill_inr']*.79 if strategy=='positional' else p['initial_fill_inr']*.92) for p in after['positions']}
   feed.close_day(entry_day,close_prices);write_evidence(root,entry_day)
   eod=ov.monitor_eod(root,strategy,manager=feed,now=feed.now);save(root/'steps/07-eod-exit-decision.json',eod)
   queued=state(root,strategy);assert any(o['side']=='SELL' and o['status'] in ('PENDING','PARTIAL') for o in queued['orders']),(strategy,'EOD_EXIT_NOT_QUEUED',eod)
   assert not any(e['side']=='SELL' for e in fills_of(queued))
   feed.prices={t:p*.995 for t,p in close_prices.items()}
   sell_day=day_after(entry_day);sold=cycle(root,strategy,feed,stamp(sell_day,10,6,50),'08-next-session-sell')
  ledger=state(root,strategy);assert not ledger['positions'],(strategy,'POSITIONS_REMAIN',sold)
  before=len([e for e in ledger['events'] if e['kind']=='SIMULATED_FILL'])
  cycle(root,strategy,feed,feed.now,'09-restart-after-sell')
  ledger=state(root,strategy);assert len([e for e in ledger['events'] if e['kind']=='SIMULATED_FILL'])==before
  result=accounting(ledger);assert result['balance']['status']=='BALANCED'
  save(root/'accounting.json',result)
  telemetry=latency_report(root,strategy=strategy,now=feed.now)
  assert telemetry['samples']>0 and telemetry['invalid_rows']==0
  assert telemetry['live_measurements']==0
  save(root/'latency-report.json',telemetry)
  if exit_kind=='profit':assert result['realized_pnl_inr']>0
  fills=fills_of(ledger)
  assert sum(e['quantity'] for e in fills if e['side']=='BUY')==sum(e['quantity'] for e in fills if e['side']=='SELL')
  assert all(o.get('strategy_version')==ledger['active_strategy_version'] for o in ledger['orders'])
  summary={'strategy':strategy,'scenario':('intraday_dip_then_eod' if strategy=='positional' and exit_kind=='emergency' else exit_kind),'profile':ledger['active_strategy_version'],'universe_scanned':scan['universe_coverage']['total'],
   'signal_count':len(rows),'positions_bought':len(quantities),'shares_bought':sum(quantities.values()),'buy_fill_events':len(buy_events),
   'sell_fill_events':sum(e['side']=='SELL' for e in fills),'ending_open_positions':len(ledger['positions']),
   'starting_cash_inr':200000,'ending_cash_inr':ledger['cash_inr'],'net_pnl_inr':result['realized_pnl_inr'],
   'fees_inr':round(sum(float(e['charges']['total_inr']) for e in fills),2),
   'sell_reasons':[o.get('reason') for o in ledger['orders'] if o['side']=='SELL'],'reconciled':True,
   'source':SYNTHETIC,'root':str(root),'status':'PASS','partial_entry_verified':True,'entry_window_verified':True,'restart_verified':True}
  save(root/'summary.json',summary);print(json.dumps(summary),flush=True)
  return summary

def main():
 OUT.mkdir(parents=True)
 tracked=[REPO/'trader/state/paper-lifecycle.json',REPO/'trader/state/overnight/swing/ledger.json',REPO/'trader/state/overnight/positional/ledger.json']
 before={str(p):hashlib.sha256(p.read_bytes()).hexdigest() for p in tracked if p.is_file()}
 save(OUT/'simulation-disclosure.json',{'source':SYNTHETIC,'production_accounts_modified':False,'vm_accessed':False,'network_disabled':True,'scenarios':['swing-eod','swing-emergency','swing-profit','positional-eod','positional-emergency','positional-profit'],'as_of':str(SOURCE),'requested_scope':'scan-stage-buy-monitor-sell-accounting'})
 results=[]
 with patch('urllib.request.urlopen',side_effect=AssertionError('NETWORK_FORBIDDEN_IN_SIMULATION')),patch('socket.create_connection',side_effect=AssertionError('NETWORK_FORBIDDEN_IN_SIMULATION')):
  for strategy in ('swing','positional'):
   for exit_kind in ('eod','emergency','profit'):results.append(scenario(strategy,exit_kind))
 for path,digest in before.items():assert hashlib.sha256(Path(path).read_bytes()).hexdigest()==digest
 report={'source':SYNTHETIC,'status':'PASS','results':results,'existing_local_ledgers_unchanged':True,'vm_accessed':False,'source_completion_or_profitability_certified':False}
 save(OUT/'results.json',report);print('RESULTS '+str(OUT/'results.json'),flush=True)

if __name__=='__main__':main()
