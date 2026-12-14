"""Verified paper integration of Four-Stock Participation Swing; no live connector."""
from __future__ import annotations
from datetime import date, datetime, time
from decimal import Decimal
from pathlib import Path
import hashlib,json,math
from .core import IST
from .auto_paper_broker import dec,money
from .strategy_contracts import PARTICIPATION,stamp
from .participation_swing import features,screen_frames,normal_sessions,weekly_entry_day
from .stage5_paper_fee_bridge import anticipated_fees



def _documented_adjustment_exclusion(meta, isin, as_of):
 """An audited capital event is an ineligible security, not a source outage."""
 import re
 return (meta.get('as_of') == as_of.isoformat()
         and meta.get('adjusted_prices_verified') is False
         and meta.get('corporate_action_evidence_missing') is False
         and meta.get('unadjusted_price_history_has_actions') is True
         and meta.get('source_instrument_isin') == isin
         and all(isinstance(meta.get(key),str) and re.fullmatch('[0-9a-f]{64}',meta[key])
                 for key in ('corporate_action_evidence_sha256','nse_corporate_action_evidence_sha256')))


def collect(symbols,*,root,now,as_of,paper_snapshot,manager=None,history_fetcher=None,history_refresher=None,history_cache_writer=None,**unused):
 from .market_data_manager import MarketDataManager
 from .positional_eligibility import load as eligibility_load
 from .swing_scan import _validated_rows
 from .nifty500_universe import current_nifty500_master
 if now<datetime.combine(as_of,time(18),IST):raise ValueError('PARTICIPATION_REQUIRES_COMPLETED_EOD')
 members=current_nifty500_master(root,now=now)
 if set(symbols)!=set(members):raise ValueError('PARTICIPATION_FULL_NIFTY500_COHORT_REQUIRED')
 if paper_snapshot.get('active_strategy_version')!=PARTICIPATION:raise ValueError('PARTICIPATION_NOT_ACTIVE')
 feed=manager or MarketDataManager(now=now,root=root);fetch=history_fetcher or feed.fetch_daily_history
 audit=eligibility_load(root,as_of,symbols,now=now);frames={};sectors={};quality={};missing={};histories={};rank_exclusions={}
 for ticker in symbols:
  try:
   doc=fetch(ticker,as_of)
   if not isinstance(doc,dict) or doc.get('provider') not in ('UPSTOX','FYERS','NSE'):raise ValueError('VERIFIED_HISTORY_REQUIRED')
   rows=doc['bars'];frame=features(rows,as_of);meta=audit.get(ticker,{})
   if meta.get('adjusted_prices_verified') is not True:
    if _documented_adjustment_exclusion(meta,members[ticker],as_of):
     rank_exclusions[ticker]='CORPORATE_ACTION_ADJUSTMENT_REVIEW';histories[ticker]=rows;continue
    raise ValueError('ADJUSTED_PRICES_UNVERIFIED')
   from .positional_evidence_recovery import EvidenceRecoveryError,normalized_history
   try:
    rows=normalized_history(ticker,rows,as_of,meta)
   except EvidenceRecoveryError as exc:
    if str(exc)!='PRICE_RECOVERY_LATEST_MARK_DISAGREES':
     raise
    refresh=history_refresher or MarketDataManager(now=now,root=root).fetch_daily_history
    refreshed=refresh(ticker,as_of)
    if (not isinstance(refreshed,dict) or
        refreshed.get('provider') not in ('UPSTOX','FYERS','NSE') or
        refreshed.get('orders_possible') is not False):
     raise ValueError('VERIFIED_HISTORY_REFRESH_REQUIRED')
    refreshed_rows=refreshed['bars']
    features(refreshed_rows,as_of)
    rows=normalized_history(ticker,refreshed_rows,as_of,meta)
    if history_cache_writer is not None:
     history_cache_writer(ticker,as_of,doc,refreshed,str(exc))
    doc=refreshed
   frame=features(rows,as_of)
   sector=meta.get('sector')
   if not isinstance(sector,str) or len(sector.strip())<2:
    rank_exclusions[ticker]='SECTOR_UNVERIFIED';histories[ticker]=rows;continue
   frames[ticker]=frame;sectors[ticker]=sector;histories[ticker]=rows
   quality[ticker]={'provider':meta.get('price_history_provider',doc['provider']) if '_verified_adjusted_history' in meta else doc['provider'],'original_provider':doc['provider'],'latest_date':as_of.isoformat(),'adjusted_prices_verified':True,'sector':sector,'sha256':hashlib.sha256(json.dumps(rows,sort_keys=True,allow_nan=False).encode()).hexdigest()}
  except (ValueError,KeyError,TypeError,OSError) as exc:missing[ticker]=str(exc) if isinstance(exc,ValueError) and len(str(exc))<=100 and str(exc).replace('_','').isupper() else 'PROVIDER_OR_SOURCE_UNAVAILABLE'
 benchmark=fetch('^NIFTY500',as_of)
 if not isinstance(benchmark,dict) or benchmark.get('provider') not in ('UPSTOX','FYERS','NSE'):raise ValueError('PARTICIPATION_VERIFIED_NIFTY500_REQUIRED')
 index=_validated_rows(benchmark['bars'],as_of,max_bars=10000)
 if index.index[-1].date()!=as_of:raise ValueError('PARTICIPATION_INDEX_SESSION_MISMATCH')
 report={'mode':'PAPER_RESEARCH_ONLY','strategy':'FOUR_STOCK_PARTICIPATION_SWING','status':'SCANNED','as_of':as_of.isoformat(),'generated_at':now.isoformat(),'orders_possible':False,'entry_ready':False,'paper_only':True,'backtest_ready':False,'signals':[],'source_quality':quality,'skipped':[{'ticker':t,'reason':r} for t,r in missing.items()],'universe_coverage':{'total':len(symbols),'valid':len(histories),'excluded':len(missing),'complete':not missing,'paper_staging_eligible':not missing}}
 report['rank_universe_exclusions']=rank_exclusions
 report['rank_exclusion_evidence']={t:{key:audit[t][key] for key in ('as_of','source_instrument_isin','corporate_action_evidence_sha256','nse_corporate_action_evidence_sha256')} for t,reason in rank_exclusions.items() if reason=='CORPORATE_ACTION_ADJUSTMENT_REVIEW'}
 report['source_eligibility_policy']='PARTICIPATION_DOCUMENTED_CORPORATE_EXCLUSIONS_V1'
 report['universe_coverage'].update(source_records_checked=len(histories),rank_input_histories=len(frames),rank_excluded=len(rank_exclusions),corporate_action_excluded=sum(r=='CORPORATE_ACTION_ADJUSTMENT_REVIEW' for r in rank_exclusions.values()))
 report['skipped'] += [{'ticker':t,'reason':r} for t,r in rank_exclusions.items()]
 stamp(report,'swing',source={'strategy_version':PARTICIPATION})
 if missing:report.update(status='INCOMPLETE_UNIVERSE_RESEARCH_ONLY',reason='PARTICIPATION_VERIFIED_PEER_INPUTS_MISSING');return report
 held_names=set(paper_snapshot.get('positions',{}))|{p['ticker'] for p in paper_snapshot.get('position_records',[])}
 held_review=sorted(t for t in held_names if rank_exclusions.get(t)=='CORPORATE_ACTION_ADJUSTMENT_REVIEW')
 if held_review:
  report.update(status='BLOCKED_PARTICIPATION_HELD_ADJUSTMENT_REVIEW',reason='PARTICIPATION_HELD_ADJUSTMENT_REVIEW_REQUIRED',held_adjustment_review=held_review)
  report['universe_coverage']['paper_staging_eligible']=False
  return report
 calculations=screen_frames(frames,index,as_of);target=weekly_entry_day(as_of,root=root,now=now);held=set(paper_snapshot.get('positions',{}));equity=dec(paper_snapshot['cash'])
 for p in paper_snapshot.get('position_records',[]):
  f=frames.get(p['ticker'])
  if f is None:
   doc=fetch(p['ticker'],as_of)
   if doc.get('provider') not in ('UPSTOX','FYERS','NSE'):raise ValueError('HELD_MARK_UNVERIFIED')
   f=features(doc['bars'],as_of)
  equity+=dec(f['close'].iloc[-1])*p['quantity']
 report.update(regime={'state':'RISK_ON' if calculations['risk_on'] else 'RISK_OFF'},participation=calculations,ranked=len(calculations['ranked']),ranked_top25=[{'ticker':t,'rank':i+1,'momentum_score':r['score']} for i,(t,r) in enumerate(sorted(calculations['ranked'].items(),key=lambda x:(-x[1]['score'],x[0]))[:25])],entry_session=target.isoformat() if target else None)
 if target:
  report['signals']=[{'ticker':r['ticker'],'setup':'FOUR_STOCK_PARTICIPATION','quantity':max(1,int(equity*dec('.225')/dec(r['close']))),'quantity_model':'RESIZE_AT_EXECUTABLE_OPEN','reference_close':r['close'],'stop':float(money(dec(r['close'])*dec('.9'))),'target':None,'sector':sectors[r['ticker']],'source_mean_volume20':r['mean_volume20'],'score':r['score'],'peer_rank':r['peer_rank'],'source_date':as_of.isoformat(),'entry_session':target.isoformat(),'orders_possible':False,'entry_ready':False} for r in calculations['signals'] if r['ticker'] not in held]
 return report


def admit(report,state,clock,*,root):
 from .overnight_paper import _date,_stamp
 if state.get('active_strategy_version')!=PARTICIPATION or report.get('strategy_version')!=PARTICIPATION or report.get('status')!='SCANNED' or report.get('orders_possible') is not False:raise ValueError('INVALID_PARTICIPATION_REPORT')
 source=_date(report['as_of']);created=_stamp(report['generated_at']);target=weekly_entry_day(source,root=root,now=clock);cover=report.get('universe_coverage',{})
 if created>clock or created<datetime.combine(source,time(18),IST):raise ValueError('STALE_PARTICIPATION_SIGNAL')
 if target is not None and clock>=datetime.combine(target,time(9,15),IST):raise ValueError('PARTICIPATION_RESEARCH_AFTER_ENTRY_SESSION_OPEN')
 if not cover.get('complete') or not cover.get('paper_staging_eligible') or cover.get('valid')!=cover.get('total'):raise ValueError('PARTICIPATION_COMPLETE_PEER_SOURCE_REQUIRED')
 if target is None:return source,created,[]
 if report.get('entry_session')!=target.isoformat():raise ValueError('PARTICIPATION_ENTRY_SESSION_MISMATCH')
 seen=set();actions=[]
 for item in report['signals']:
  t=item['ticker'];meta=report['source_quality'][t];ref=dec(item['reference_close']);stop=money(ref*dec('.9'))
  if (t in seen or item.get('source_date')!=source.isoformat() or item.get('entry_session')!=target.isoformat() or item.get('setup')!='FOUR_STOCK_PARTICIPATION' or item.get('target') is not None or dec(item['stop'])!=stop or meta.get('provider') not in ('UPSTOX','FYERS','NSE') or meta.get('latest_date')!=source.isoformat() or meta.get('adjusted_prices_verified') is not True or meta.get('sector')!=item.get('sector') or not math.isfinite(float(item['score'])) or not .8<=float(item['peer_rank'])<=1 or dec(item['source_mean_volume20'])<=0):raise ValueError('INVALID_PARTICIPATION_PLAN')
  seen.add(t);actions.append({**item,'side':'BUY','source_action':'FOUR_STOCK_PARTICIPATION','expected_held_shares':0})
 return source,created,actions


def _fees(state,side,ticker,q,px,now,order=None):
 from .overnight_paper import DELIVERY_SCHEDULE
 return dec(anticipated_fees(state,'swing',PARTICIPATION,side,ticker,q,px,now,DELIVERY_SCHEDULE,existing_order=order)['total_inr'])


def fill_room(state,broker,order,now,quote,px,quantity,fee):
 """All holdings and unfilled reservations count; invoked again inside fill()."""
 from .strategy_controls import allows_buy
 root=broker.settings.get('session_root','.')
 if not isinstance(now,datetime) or now.tzinfo is None or now.utcoffset() is None:return 0,'PARTICIPATION_CLOCK_UNVERIFIED'
 now=now.astimezone(IST)
 if not allows_buy(root,'swing',PARTICIPATION) or state.get('active_strategy_version')!=PARTICIPATION:return 0,'PARTICIPATION_DISABLED_OR_CHANGED'
 if quote.get('provider') not in ('UPSTOX','FYERS') or quote.get('entry_ready') is not True or quote.get('ticker')!=order.get('ticker'):return 0,'PARTICIPATION_VERIFIED_QUOTE_REQUIRED'
 try:
  source_time=datetime.fromisoformat(quote['time'])
  if now.tzinfo is None or source_time.tzinfo is None or source_time.astimezone(IST).date()!=now.astimezone(IST).date() or not 0<=(now-source_time).total_seconds()<=30:raise ValueError('QUOTE_CLOCK')
 except (ValueError,TypeError,KeyError):return 0,'PARTICIPATION_FRESH_QUOTE_REQUIRED'

 if any(p.get('strategy_version')==PARTICIPATION and p['opened_at'][:10]<now.date().isoformat() for p in state['positions']) and state.get('participation_last_eod')!=order['source_date']:return 0,'PARTICIPATION_LATEST_EOD_AUDIT_REQUIRED'
 if order.get('entry_session')!=now.date().isoformat() or not time(9,16)<=now.time()<time(9,20):return 0,'PARTICIPATION_OPEN_WINDOW_EXPIRED'
 from .market_scanner import session
 bounds=session(now.date(),now=now,root=root)
 if not bounds or bounds[0]!=time(9,15) or bounds[1] not in (time(15,15),time(15,30)):return 0,'PARTICIPATION_NORMAL_SESSION_REQUIRED'
 reference=dec(order['reference_close']);stop=dec(order['stop_inr']);bid=dec(quote['bid']);ask=dec(quote['ask']);fee=dec(fee);px=dec(px)
 if min(reference,stop,bid,ask,px)<=0 or ask<bid or (ask-bid)/((ask+bid)/2)>dec('.005'):return 0,'PARTICIPATION_QUOTE_OR_SPREAD'
 if not dec('.97')<=ask/reference<=dec('1.03') or not dec('.07')<=(px-stop)/px<=dec('.13'):return 0,'PARTICIPATION_GAP_OR_STOP_DISTANCE'
 if order['filled_quantity']+quantity>int(dec(order['source_mean_volume20'])*dec('.01')):return 0,'PARTICIPATION_DAILY_VOLUME_CAP'
 sector=order.get('sector');positions={p['ticker']:p for p in state['positions']};notionals={};risks={};sectors={};exit_quantity={};exit_notional={};cash=dec(state['cash_inr'])
 for ticker,p in positions.items():
  mark=state['last_marks'].get(ticker,{})
  try:
   at=datetime.fromisoformat(mark['at']);value=dec(mark['price_inr'])
   if at.tzinfo is None or not 0<=(now-at).total_seconds()<=30 or value<=0:raise ValueError('STALE')
  except (ValueError,KeyError,TypeError):return 0,'PARTICIPATION_HELD_MARK_UNVERIFIED'
  sec=p.get('sector')
  if not isinstance(sec,str) or not sec:return 0,'PARTICIPATION_HELD_SECTOR_UNVERIFIED'
  notionals[ticker]=value*p['quantity'];sectors[ticker]=sec;exitpx=money(dec(p.get('trailing_stop_inr',p['stop_inr']))*dec('.999'));risks[ticker]=max(dec(0),value-exitpx)*p['quantity'];exit_quantity[ticker]=p['quantity'];exit_notional[ticker]=exitpx*p['quantity']
 equity=cash+sum(notionals.values(),dec(0));after=equity-fee-quantity*max(dec(0),px-bid)
 if after<=0:return 0,'PARTICIPATION_EQUITY_UNAVAILABLE'
 for other in broker.pending(side='BUY'):
  if other['id']==order['id']:continue
  t=other['ticker'];left=other['quantity']-other['filled_quantity'];maxpx=dec(other['max_fill_price_inr']);sec=other.get('sector')
  if not sec:return 0,'PARTICIPATION_PENDING_SECTOR_UNVERIFIED'
  sectors[t]=sec;notionals[t]=notionals.get(t,dec(0))+left*maxpx;other_exit=money(dec(other['stop_inr'])*dec('.999'));risks[t]=risks.get(t,dec(0))+left*max(dec(0),maxpx-other_exit)+_fees(state,'BUY',t,left,maxpx,now,other);exit_quantity[t]=exit_quantity.get(t,0)+left;exit_notional[t]=exit_notional.get(t,dec(0))+left*other_exit
 t=order['ticker'];remaining=order['quantity']-order['filled_quantity']-quantity;maxpx=dec(order['max_fill_price_inr']);exitpx=money(stop*dec('.999'));sectors[t]=sector;notionals[t]=notionals.get(t,dec(0))+quantity*px+remaining*maxpx;risks[t]=risks.get(t,dec(0))+quantity*(px-exitpx)+fee
 if remaining:
  existing=order if order.get('status') in ('PENDING','PARTIAL') else None
  total_buy_fees=_fees(state,'BUY',t,quantity+remaining,maxpx,now,existing)
  risks[t]+=remaining*(maxpx-exitpx)+max(dec(0),total_buy_fees-fee)
 exit_quantity[t]=exit_quantity.get(t,0)+quantity+remaining;exit_notional[t]=exit_notional.get(t,dec(0))+(quantity+remaining)*exitpx
 for name,n in exit_quantity.items():risks[name]+=_fees(state,'SELL',name,n,money(exit_notional[name]/n),now)
 if len(notionals)>4 or sum(v for name,v in notionals.items() if sectors[name]==sector)>dec('.4')*after or len([name for name in notionals if sectors[name]==sector])>2:return 0,'PARTICIPATION_SLOTS_OR_SECTOR_CAP'
 if notionals[t]>dec('.25')*after or sum(notionals.values(),dec(0))>dec('.9')*after:return 0,'PARTICIPATION_NAME_OR_GROSS_CAP'
 reserved=sum((dec(o['reserved_inr']) for o in broker.pending(side='BUY') if o['id']!=order['id']),dec(0));own_remaining=remaining*dec(order['reserve_per_share_inr'])
 if cash-quantity*px-fee-reserved-own_remaining<dec('.1')*after:return 0,'PARTICIPATION_CASH_BUFFER'
 if risks[t]>dec('.025')*after or sum(risks.values(),dec(0))>dec('.1')*after:return 0,'PARTICIPATION_KNOWN_STOP_RISK_CAP'
 return quantity,'PASS'


def process(path,state,broker,manager,now,real_clock,quote_loader,bar_loader,*,real_time=False):
 from .swing_entry_session import _pending_batch,_finish,first_session
 from .paper_lifecycle import _save
 from .strategy_controls import apply as apply_control,allows_buy
 from .entry_control import read_control,control_path
 root=Path(path).parents[4]
 if apply_control(state,'swing',root,now):_save(path,state)
 batch=_pending_batch(state)
 if not batch or batch.get('strategy_version')!=PARTICIPATION:return []
 target=date.fromisoformat(batch['actions'][0]['entry_session'])
 if now.date()>target or now.date()==target and now.time()>=time(9,20):
  _finish(state,broker,batch,now);_save(path,state);return [{'status':batch['status'],'batch_id':batch['id']}]
 if now.date()!=target or now.time()<time(9,16):return [{'status':'WAIT_PARTICIPATION_WEEKLY_OPEN'}]
 if not allows_buy(root,'swing',PARTICIPATION) or read_control(control_path(root/'trader/state/paper-lifecycle.json'))['halted']:return [{'status':'PARTICIPATION_ENTRIES_DISABLED'}]
 from .nifty500_universe import current_nifty500_master
 members=current_nifty500_master(root,now=now);outcomes=[]
 for plan in batch['actions']:
  ticker=plan['ticker'];identifier='SWINGE|'+batch['id']+'|'+ticker
  if ticker not in members or broker.entry_invalidated(identifier,identifier):continue
  if broker.pending(ticker,'SELL'):continue
  order=next((o for o in state['orders'] if o['id']==identifier),None)
  if order and order['status'] not in ('PENDING','PARTIAL'):continue
  if order is None and (broker.position(ticker) is not None or len(state['positions'])>=4):continue
  # All exits, including a same-session stop, establish a real five-session cooldown.
  orders_by_id={o['id']:o for o in state['orders']}
  exited=[e for e in state['events'] if e.get('kind')=='SIMULATED_FILL' and orders_by_id.get(e.get('order_id'),{}).get('side')=='SELL' and e.get('ticker')==ticker]
  if order is None and exited and normal_sessions(date.fromisoformat(max(e['at'] for e in exited)[:10]),target,root=root,now=now)<=5:continue
  checked=real_clock().astimezone(IST)
  if checked.date()!=target or not time(9,16)<=checked.time()<time(9,20):break
  try:
   doc,at=quote_loader(manager,ticker,checked,real_time=real_time)
   if order is None:
    px=money(dec(doc['ask'])*dec('1.001'));equity=dec(state['cash_inr'])+sum((dec(state['last_marks'][p['ticker']]['price_inr'])*p['quantity'] for p in state['positions']),dec(0));q=min(int(min(dec(state['cash_inr']),equity*dec('.25'))/px),int(dec(plan['source_mean_volume20'])*dec('.01')))
    proposal={'id':identifier,'ticker':ticker,'instrument_id':'NSE:'+ticker[:-3]+'-EQ','signal_id':identifier,'side':'BUY','source_strategy':'swing','execution_model':'NEXT_SESSION_INTRADAY_PAPER','strategy_version':PARTICIPATION,'reason':'PARTICIPATION_WEEKLY_OPEN','risk_fingerprint':identifier,'source_date':batch['source_date'],'entry_session':target.isoformat(),'reference_close':plan['reference_close'],'source_mean_volume20':plan['source_mean_volume20'],'sector':plan['sector'],'stop_inr':plan['stop'],'target_inr':None,'max_fill_price_inr':float(px),'filled_quantity':0}
    reason='NO_WHOLE_SHARE_OR_CASH_CAPACITY'
    while q>0:
     fee=_fees(state,'BUY',ticker,q,px,checked);proposal.update(quantity=q,reserved_inr=float(money(q*px+fee)),reserve_per_share_inr=float((q*px+fee)/q));allowed,reason=fill_room(state,broker,proposal,checked,doc,px,q,fee)
     if allowed==q:break
     q-=1
    if not q:outcomes.append({'ticker':ticker,'status':'PARTICIPATION_RISK_OR_CASH_BLOCKED','reason':reason});continue
    proposal['risk_cap_inr']=float(money(q*(px-dec(proposal['stop_inr']))+fee))
    order=broker.submit(proposal,checked);_save(path,state)
   volume,start=bar_loader(manager,ticker,checked,at,real_time=real_time);fill_at=real_clock().astimezone(IST);fill=broker.fill(order,fill_at,doc,volume,start)
   if fill:state['last_marks'][ticker]={'price_inr':doc['price'],'at':doc['time'],'provider':doc['provider'],'mark_kind':'LIVE_INTRADAY_BROKER'}
   _save(path,state)
   outcomes.append({'ticker':ticker,'status':'SIMULATED_FILL' if fill else order.get('pending_reason','WAIT_EXECUTABLE_DEPTH'),'quantity':fill['quantity'] if fill else 0})
  except (ValueError,KeyError,TypeError,OSError) as exc:outcomes.append({'ticker':ticker,'status':'PARTICIPATION_SOURCE_OR_EXECUTION_BLOCKED','error_category':type(exc).__name__})
 return outcomes


def inspect_eod(root,state,broker,manager,cutoff,clock):
 """Never run another profile's exit rules on Participation positions."""
 from .paper_portfolios import _atomic_bytes
 positions=[p for p in state['positions'] if p.get('strategy_version')==PARTICIPATION]
 if not positions:return {'status':'NO_PARTICIPATION_POSITIONS'}
 if state.get('participation_last_eod')==cutoff.isoformat():return {'status':'ALREADY_MONITORED_PARTICIPATION_EOD'}
 from .nifty500_universe import current_nifty500_master
 from .overnight_paper import snapshot
 # Do not reenter the ledger lock via snapshot(). Construct the read-only view.
 snap={'active_strategy_version':PARTICIPATION,'cash':state['cash_inr'],'positions':{p['ticker']:p['quantity'] for p in state['positions']},'position_records':state['positions']}
 # Peer/index failures must not suppress an independently proven held stop,
 # completed-close trail, or calendar time exit. Breadth/rank exits still
 # require the entire verified peer scan and are never inferred on outage.
 report=None;peer_status='UNAVAILABLE';peer_reason=None
 try:
  candidate=collect(sorted(current_nifty500_master(root,now=clock)),root=root,now=clock,as_of=cutoff,paper_snapshot=snap,manager=manager)
  peer_status=candidate.get('status','UNAVAILABLE');peer_reason=candidate.get('reason')
  if candidate['status']=='SCANNED':report=candidate
 except (ValueError,OSError,KeyError,TypeError) as exc:
  import re
  peer_reason=str(exc) if re.fullmatch('[A-Z][A-Z0-9_]{2,120}',str(exc)) else type(exc).__name__
 if report is not None:
  _atomic_bytes(Path(root)/'trader/state/overnight/research/participation-eod.json',json.dumps(report,sort_keys=True,allow_nan=False).encode())
 ranked=report['participation']['ranked'] if report is not None else {};queued=[];missing=[]
 for p in positions:
  if broker.pending(p['ticker'],'SELL'):continue
  ticker=p['ticker'];reason=None;elapsed=None
  try:
   elapsed=normal_sessions(date.fromisoformat(p['opened_at'][:10]),cutoff,root=root,now=clock)
   if elapsed>=34:reason='PARTICIPATION_TIME_35_EXIT'
  except (ValueError,OSError,KeyError,TypeError):
   missing.append(ticker)
  try:
   doc=manager.fetch_daily_history(ticker,cutoff)
   if doc.get('provider') not in ('UPSTOX','FYERS','NSE'):raise ValueError('HELD_SOURCE_UNVERIFIED')
   from .swing_corporate_adjust import adjusted_daily_history
   rows=adjusted_daily_history(doc['bars'],p);f=features(rows,cutoff)
   close=dec(f['close'].iloc[-1]);priorstop=max(dec(p['stop_inr']),dec(p.get('trailing_stop_inr',p['stop_inr'])));lastbar=rows[-1];weak=ranked.get(ticker,{})
   if dec(lastbar['low'])<=priorstop:reason='STOP_OR_TRAIL'
   elif report is not None and report['participation']['market_exit']:reason='PARTICIPATION_MARKET_EXIT'
   elif reason is None and report is not None and date.fromisoformat(rows[-2]['date']).isocalendar()[:2]!=cutoff.isocalendar()[:2] and elapsed is not None and elapsed>=10 and weak.get('peer_rank',1)<.5 and weak.get('previous_peer_rank',1) is not None and weak['previous_peer_rank']<.5:reason='PARTICIPATION_WEAK_WEEKLY_RANK_EXIT'
   high=max(dec(p.get('participation_close_high_inr',p['average_cost_inr'])),close);p['participation_close_high_inr']=float(high);p['trailing_stop_inr']=float(max(priorstop,money(high*dec('.9'))));state['last_marks'][ticker]={'price_inr':float(close),'at':clock.isoformat(),'provider':doc['provider'],'mark_kind':'COMPLETED_EOD'}
  except (ValueError,OSError,KeyError,TypeError,IndexError):
   missing.append(ticker) # A verified time exit remains valid without a price.
  if reason:
   identifier='SWINGM|'+p['signal_id']+'|'+reason+'|'+p['opened_at']
   if not any(o['id']==identifier for o in state['orders']):
    broker.submit({'id':identifier,'ticker':ticker,'instrument_id':p['instrument_id'],'signal_id':p['signal_id'],'side':'SELL','quantity':p['quantity'],'reserved_inr':0.,'source_strategy':'swing','reason':reason,'risk_fingerprint':identifier,'execution_model':'MARKET_HOURS_PAPER_DEPTH'},clock);queued.append(ticker)
 if missing or report is None:
  # Do not mark partial monitoring complete: retry missing held/peer evidence
  # on the next EOD pass while existing durable SELLs remain idempotent.
  return {'status':'PARTICIPATION_EXITS_QUEUED' if queued else 'BLOCKED_PARTICIPATION_EOD_SOURCE','queued':queued,'peer_source_complete':report is not None,'peer_status':peer_status,'peer_reason':peer_reason,'missing_held_sources':sorted(set(missing)),'independent_held_checks':True}
 state['participation_last_eod']=cutoff.isoformat();return {'status':'PARTICIPATION_EXITS_QUEUED' if queued else 'PARTICIPATION_EOD_MONITORED','queued':queued}

def catchup_eod(root, *, now, manager=None):
 """Finish the latest completed held-position audit before any entry wait.

 Uses actual capture/order timestamps. It never settles orders or fabricates
 historical fills. Incomplete source checks remain retryable and block BUYs.
 """
 from .overnight_paper import _path, _load, _save, _broker_settings
 from .paper_lifecycle import _state_lock
 from .auto_paper_broker import LocalPaperBroker
 from .overnight_universe import _source_day, _refresh_credentials, _usable_history_cache
 from .market_data_manager import MarketDataManager
 clock=now.astimezone(IST);path=_path(root,'swing')
 with _state_lock(path):
  state=_load(path,'swing')
  original=hashlib.sha256(path.read_bytes()).hexdigest()
 held=[p for p in state['positions'] if p.get('strategy_version')==PARTICIPATION]
 if not held:return {'status':'NO_PARTICIPATION_POSITIONS'}
 cutoff=_source_day(clock)
 if state.get('participation_last_eod')==cutoff.isoformat():
  return {'status':'ALREADY_MONITORED_PARTICIPATION_EOD','source_date':cutoff.isoformat()}
 if any(date.fromisoformat(p['opened_at'][:10])>cutoff for p in held):
  return {'status':'WAIT_COMPLETED_HELD_SESSION','source_date':cutoff.isoformat()}
 if manager is None:
  _refresh_credentials(root,clock)
  live=MarketDataManager(now=clock,root=root)
  class EodFeed:
   def fetch_daily_history(self,ticker,day):
    cached=Path(root)/'trader/state/overnight/universe'/day.isoformat()/(ticker.replace('.','_')+'.json')
    if (not any(p.is_symlink() for p in cached.parents)
        and _usable_history_cache(cached,ticker,day,verified_only=True)):
     doc=json.loads(cached.read_bytes())['history']
     if isinstance(doc,dict):return doc
    return live.fetch_daily_history(ticker,day)
  manager=EodFeed()
 result=inspect_eod(root,state,LocalPaperBroker(state,{**_broker_settings(state),'session_root':str(root)}),manager,cutoff,clock)
 state['participation_eod_audit']={**result,'source_date':cutoff.isoformat(),
     'at':datetime.now(IST).isoformat(),'paper_only':True,'orders_possible':False}
 with _state_lock(path):
  if hashlib.sha256(path.read_bytes()).hexdigest()!=original:
   return {'status':'BLOCKED_PARTICIPATION_EOD_LEDGER_CHANGED',
           'source_date':cutoff.isoformat(),'retryable':True}
  _save(path,state)
 return state['participation_eod_audit']
