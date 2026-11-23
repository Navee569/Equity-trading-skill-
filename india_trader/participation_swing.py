"""Four-Stock Participation Swing v1: causal, pure completed-session rules."""
from __future__ import annotations
from datetime import date
import math
import numpy as np
import pandas as pd
from .strategy_contracts import PARTICIPATION

MAX_POSITIONS=4
MAX_HOLD_SESSIONS=35

def features(rows,as_of):
 from .positional_momentum import _bars
 if not isinstance(rows,(list,tuple)) or len(rows)>10000:raise ValueError('PARTICIPATION_HISTORY_OVERSIZED')
 checked=_bars(rows,as_of,minimum=1,require_volume=False)
 frame=pd.DataFrame(checked).set_index('date')
 frame.index=pd.to_datetime(frame.index)
 if frame.index[-1].date()!=as_of:raise ValueError('PARTICIPATION_COMPLETED_SESSION_MISSING')
 c,v=frame['close'],frame['volume'];ret=c.pct_change(fill_method=None);ema=c.ewm(span=50,adjust=False).mean();meanv=v.shift().rolling(20).mean();turn=(c*v).shift().rolling(20).median();gaps=frame.index.to_series().diff().dt.days.fillna(0)>11
 valid=(c.rolling(260).count().eq(260)&v.gt(0).rolling(260).sum().eq(260)&c.ge(50)&turn.ge(50000000)&meanv.ge(100000)&gaps.astype(int).rolling(260).max().eq(0))
 return pd.DataFrame({'close':c,'ema50':ema,'r20':c/c.shift(20)-1,'r126':c/c.shift(126)-1,'pressure20':(np.sign(ret)*v).rolling(20).sum()/v.rolling(20).sum(),'mean_volume20':meanv,'valid':valid})

def screen_frames(frames,benchmark,as_of):
 """Rank only information known by completed as_of; return prior-day ranks too."""
 days=benchmark.index[-2:];result={};breadths=[]
 for day in days:
  rows={ticker:f.loc[day] for ticker,f in frames.items() if day in f.index and bool(f.loc[day,'valid'])};valid=pd.DataFrame(rows).T
  if valid.empty:raise ValueError('PARTICIPATION_NO_VALID_PEERS')
  breadth=float((valid['close']>valid['ema50']).mean());breadths.append(breadth);eligible=valid[(valid['close']>valid['ema50'])&(valid['close']<=1.25*valid['ema50'])].copy()
  eligible['score']=.5*eligible['r20'].rank(pct=True)+.5*eligible['r126'].rank(pct=True);eligible['peer_rank']=eligible['score'].rank(pct=True)
  if day==days[-1]:
   for ticker,row in eligible.iterrows():
    result[ticker]={key:float(row[key]) for key in ['close','score','peer_rank','r20','r126','pressure20','mean_volume20']}
  else:prior={ticker:float(r) for ticker,r in eligible['peer_rank'].items()}
 idx=benchmark['close'];sma=idx.rolling(200).mean()
 if len(idx)<201 or not np.isfinite(sma.iloc[-2:]).all():raise ValueError('PARTICIPATION_INDEX_HISTORY_REQUIRED')
 risk_on=bool(idx.iloc[-1]>sma.iloc[-1] and breadths[-1]>=.5);market_exit=bool((idx.iloc[-2:]<sma.iloc[-2:]).all() or all(x<.35 for x in breadths))
 selected=[]
 for ticker,row in result.items():
  row['previous_peer_rank']=prior.get(ticker)
  if risk_on and row['peer_rank']>=.8 and min(row['r20'],row['r126'],row['pressure20'])>0:selected.append({'ticker':ticker,**row})
 selected.sort(key=lambda r:(-r['score'],r['ticker']))
 return {'ranked':result,'signals':selected,'breadth50':breadths[-1],'previous_breadth50':breadths[-2],'risk_on':risk_on,'market_exit':market_exit,'as_of':as_of.isoformat()}

def normal_sessions(start,end,*,root,now):
 from .market_scanner import trading_day
 from datetime import timedelta
 if start>end:return 0
 if (end-start).days>3700:raise ValueError('PARTICIPATION_SESSION_RANGE_TOO_LARGE')
 count=0;cursor=start
 while cursor<end:
  cursor+=timedelta(days=1);good,reason=trading_day(cursor,now=now,root=root)
  if not good and any(word in str(reason).upper() for word in ['UNAVAILABLE','UNVERIFIED','UNKNOWN']):raise ValueError('PARTICIPATION_CALENDAR_UNAVAILABLE')
  if good:
   from .market_scanner import session
   bounds=session(cursor,now=now,root=root)
   if bounds and bounds[0].hour==9 and bounds[0].minute==15:count+=1
 return count

def weekly_entry_day(source,*,root,now):
 from .market_scanner import trading_day,session
 from datetime import timedelta,time
 for offset in range(1,16):
  target=source+timedelta(days=offset)
  good,reason=trading_day(target,now=now,root=root)
  if not good and any(word in str(reason).upper() for word in ['UNAVAILABLE','UNVERIFIED','UNKNOWN']):raise ValueError('PARTICIPATION_CALENDAR_UNAVAILABLE')
  if good:
   bounds=session(target,now=now,root=root)
   if bounds is None:raise ValueError('PARTICIPATION_CONTINUOUS_SESSION_UNVERIFIED')
   if bounds and bounds[0]==time(9,15) and bounds[1] in (time(15,15),time(15,30)):
    return target if source.isocalendar()[:2]!=target.isocalendar()[:2] else None
 raise ValueError('PARTICIPATION_NEXT_NORMAL_SESSION_UNAVAILABLE')
