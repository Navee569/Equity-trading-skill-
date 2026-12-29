import { strategyLabel } from './StrategySettings';
import { useEffect, useState } from 'react';
import { cancelOvernightBatch, cancelPendingOvernightBuys } from './api';
import type { OvernightKind, Snapshot } from './types';

const money = (v:number|null|undefined) => v == null || !Number.isFinite(v)
  ? '—' : new Intl.NumberFormat('en-IN',{style:'currency',currency:'INR'}).format(v);
const signed = (v:number|null|undefined) => v==null?'—':(v>0?'+':'')+money(v);
const stamp = (value:string|null|undefined) => {
  if (!value) return 'not yet';
  const at = new Date(value);
  return Number.isNaN(at.getTime()) ? 'unverified' : at.toLocaleString('en-IN',
    {timeZone:'Asia/Kolkata',dateStyle:'medium',timeStyle:'medium'});
};


function BacktestEquityCurve({ points }: {points:{session:string;equity_inr:number}[]}) {
  const clean=points.filter(x=>Number.isFinite(x.equity_inr) && x.equity_inr>=0);
  if(clean.length<2) return null;
  const all=clean.map(x=>x.equity_inr);
  const min=Math.min(...all);
  const range=Math.max(1,Math.max(...all)-min);
  const polyline=clean.map((x,i)=>{
    const xx=10+380*i/(clean.length-1);
    const yy=94-84*(x.equity_inr-min)/range;
    return xx.toFixed(2)+','+yy.toFixed(2);
  }).join(' ');
  return <figure className="backtest-equity-chart">
    <svg viewBox="0 0 400 105" role="img"
      aria-label="Exploratory paper equity over out-of-sample sessions; not a verified historical return">
      <line x1="10" x2="390" y1="94" y2="94" stroke="#b8ccc9" strokeWidth="1"/>
      <polyline points={polyline} fill="none" stroke="#237e74"
        strokeWidth="2.5" strokeLinejoin="round" strokeLinecap="round"/>
    </svg>
    <figcaption className="hint">Exploratory simulated equity. Independent capital resets at
      each fold, so the connecting line is not a continuously invested account.</figcaption>
  </figure>;
}

export default function OvernightDesk({data,strategy,token}:{
  data:Snapshot;strategy:OvernightKind;token:string;
}) {
  const [busy,setBusy]=useState(false);
  const [notice,setNotice]=useState('');
  // A previously fetched SSE/API snapshot can become stale while the user
  // keeps the screen open. Expire quotes even without a new server response.
  const [viewClock,setViewClock]=useState(()=>Date.now());
  useEffect(()=>{
    const timer=window.setInterval(()=>setViewClock(Date.now()),5000);
    return ()=>window.clearInterval(timer);
  },[]);
  const view=data.overnight?.[strategy];
  const account=view?.account;
  const liveMark=data.live_pnl?.[strategy];
  const liveMarkReady=liveMark?.status==='FRESH_INDICATIVE_MARK' ||
    liveMark?.status==='NO_OPEN_POSITIONS';
  const research=view?.research;
  const config=data.settings.overnight;
  const automated=Boolean(config?.automation_enabled && config[strategy].enabled);
  const cycleState=data.overnight_automation?.strategies.find(x=>x.strategy===strategy)?.status;
  const pendingBuys=account?.pending_buy_orders||0;
  const stagedBuys=account?.staged_buy_actions||0;
  const label=strategy==='swing'?'Swing trading':'Positional trading';
  const protection = strategy==='swing'?account?.swing_protection:account?.positional_protection;
  const protectedPositions = strategy==='swing'?
    account?.swing_protected_positions:account?.positional_protected_positions;
  const quoteFresh = (row: {market_mark_status?:string;market_price_at:string|null;
      market_price_inr:number|null;market_mark_max_age_seconds?:number}):boolean=>{
    if(row.market_mark_status!=='FRESH'||row.market_price_inr===null||
       !Number.isFinite(row.market_price_inr)||!row.market_price_at)return false;
    const ms=Date.parse(row.market_price_at);
    if(!Number.isFinite(ms))return false;
    const age=viewClock-ms;
    const maxSeconds=Math.min(30,row.market_mark_max_age_seconds||30);
    return age>=0 && age<=maxSeconds*1000;
  };
  const monitorAgeMs = protection?.at ? Date.now()-new Date(protection.at).getTime() : NaN;
  const monitorReadiness = (Number.isFinite(monitorAgeMs) &&
    monitorAgeMs >= -30000 && monitorAgeMs <= 180000)
    ? protection?.readiness||'NOT_VERIFIED' : 'STALE_OR_UNKNOWN';
  const holdingsRequireProtection = (protectedPositions?.length ?? 0) > 0 ||
    (protection?.pending_exits?.length ?? 0) > 0;
  async function revokeBuys(){
    const approved=window.confirm('Cancel all currently pending '+strategy.toUpperCase()+
      ' PAPER BUY orders and remaining staged BUY instructions? This cannot undo past fills. '+
      'Existing holdings, SELL reductions and protective SELL orders remain active.');
    if(!approved)return;
    setBusy(true);setNotice('');
    try {
      const result=await cancelPendingOvernightBuys(token,strategy);
      setNotice(result.status==='BUY_INTENTS_REVOKED'
        ? 'Cancelled '+result.cancelled_pending_buys+' pending BUY orders ('+
          result.cancelled_remaining_shares+' unfilled shares) and blocked '+
          result.newly_blocked_entry_ids+' staged/order IDs. Protective SELLs unchanged.'
        : 'No eligible pending or staged BUY instructions remain.');
    }catch(error){
      setNotice(error instanceof Error?error.message:'BUY cancellation unavailable');
    }finally{setBusy(false);}
  }
  async function withdraw(id:string) {
    if(!window.confirm('Withdraw this staged '+strategy+' PAPER batch? '+
      'This may cancel its remaining BUYs and remove unexecuted research actions. '+
      'Already filled shares cannot be reversed. Protective EOD SELL batches cannot be withdrawn.')) return;
    setBusy(true);setNotice('');
    try {
      await cancelOvernightBatch(token,strategy,id);
      setNotice('Staged paper batch cancelled. The live view will refresh.');
    } catch(error) {
      setNotice(error instanceof Error?error.message:'Cancellation unavailable');
    } finally {setBusy(false);}
  }
  const daily=account?.accounting.daily||[];
  const batches=account?.batches||[];
  const signals=research?.signals||[];
  const latestAttempt = strategy==='swing'?view?.last_research_attempt:null;
  const attemptCoverage = latestAttempt?.universe_coverage || research?.universe_coverage;
  const previousResult = Boolean(latestAttempt && research?.as_of &&
    latestAttempt.requested_session!==research.as_of);
  return <div className="overnight-desk">
    <section className="card panel">
      <span className="eyebrow">ISOLATED OVERNIGHT · PAPER ONLY</span>
      <h2>{label}</h2>
      <p className="hint">Automation: {automated?'ENABLED':'DISABLED'} ·
        Automation OFF disables future scans only, NOT a previously staged batch.
        EOD quote marks are not live prices. Simulation places no broker orders.
         Market-hours paper stops can create protective SELL intents. A fill requires
        validated broker book depth and completed-bar evidence; no stop price is guaranteed.</p>
      {notice && <div className="notice" role="status">{notice}</div>}
      {view?.status==='ACTIVE' && account && <div>
        <p className="hint" role="status">Unfinished paper BUY orders: {pendingBuys} ·
          Unfilled BUY shares: {account.pending_buy_remaining_shares||0} ·
          Previously staged BUY instructions still eligible: {stagedBuys}.
          Existing SELL and protective orders continue whether scans are ON or OFF.</p>
        <button type="button" className="button" disabled={busy||(!pendingBuys&&!stagedBuys)}
          onClick={()=>void revokeBuys()}>Cancel pending {strategy} PAPER BUYs</button>
        {!!account.entry_cancel_audit?.length && <p className="hint">
          Last BUY cancellation: {stamp(account.entry_cancel_audit[account.entry_cancel_audit.length-1]?.at)} ·
          {account.entry_cancel_audit[account.entry_cancel_audit.length-1]?.reason.replaceAll('_',' ')}
          (audited in the separate paper ledger).</p>}
      </div>}
    </section>
    {view?.status!=='ACTIVE' || !account ? <section className="card panel">
      <h3>{view?.status==='LEDGER_UNAVAILABLE'?'Portfolio validation failed':'No separate overnight account yet'}</h3>
      <p className="hint">Initialize a paper-only account in Settings. The intraday ledger is independent.</p>
    </section> : <>
      <div className="metric-grid">
        <div className="metric"><span>Cash</span><strong>{money(account.accounting.balance.cash_inr)}</strong>
          <small>Reconciled paper balance</small></div>
        <div className="metric"><span>Holdings</span><strong>{account.accounting.balance.open_positions}</strong>
          <small>Long cash-equity positions</small></div>
        <div className="metric"><span>Realized P&amp;L</span><strong>{signed(account.accounting.realized_pnl_inr)}</strong>
          <small>After modeled delivery fees</small></div>
        <div className="metric"><span>Last EOD equity</span><strong>{money(account.eod_marked_equity_inr)}</strong>
          <small>{account.valuation_status.replaceAll('_',' ')}</small></div>
      </div>
      <section className="card panel overnight-live-valuation"
        aria-label={strategy+' live marked paper profit and loss'}>
        <div className="overnight-live-header"><div>
          <span className="eyebrow">BROKER-VERIFIED / READ-ONLY</span>
          <h2>{strategy==='swing'?'Swing':'Positional'} live paper valuation</h2></div>
          <span className={`live-pnl-dot ${liveMarkReady?'ready':''}`}>● {liveMarkReady?'FRESH':'NOT LIVE'}</span></div>
        <div className="overnight-live-grid">
          <div><span>Unrealized P&amp;L</span><strong>{liveMarkReady?signed(liveMark?.unrealized_inr):'—'}</strong></div>
          <div><span>Realized P&amp;L</span><strong>{signed(liveMark?.realized_inr)}</strong></div>
          <div><span>Marked equity</span><strong>{liveMarkReady?money(liveMark?.marked_equity_inr):'—'}</strong></div>
          <div><span>Fresh holdings</span><strong>{liveMark?`${liveMark.positions_with_fresh_quotes} / ${liveMark.positions_total}`:'—'}</strong></div>
        </div>
        <p className="hint">Status: {liveMark?.status.replaceAll('_',' ')||'Unavailable'}.
          Indicative live mark from the pinned Upstox Full-depth feed, before possible
          future SELL charges. Missing or stale quotes never count as zero P&amp;L.
          Historical EOD valuation above stays separately labeled.</p>
      </section>
      {<section className="card panel" aria-label={strategy+' protective monitoring'}>
        <h2>Market-hours paper protection</h2>
        {(monitorReadiness==='DEGRADED' || monitorReadiness==='STALE_OR_UNKNOWN') &&
          holdingsRequireProtection &&
          <div className="notice" role="alert">
          Protective monitor not ready: {monitorReadiness==='STALE_OR_UNKNOWN'
            ? 'HEARTBEAT STALE OR MISSING'
            : protection?.readiness_reason?.replaceAll('_',' ')||'unverified'}.
          Unfilled protective SELLs may remain at risk; review the ledger and provider health.
        </div>}
        {monitorReadiness==='READY_OBSERVATION_ONLY' &&
          <p className="hint" role="status">Market quotes are still being observed, but paper SELL fills are disabled outside the verified execution window.</p>}
        {!holdingsRequireProtection && monitorReadiness==='STALE_OR_UNKNOWN' &&
          <p className="hint" role="status">No open {strategy} holdings require protective SELLs,
            but the monitor heartbeat is missing or stale. Verify the worker before new positions open.</p>}
        <p className="hint">Last monitor: {stamp(protection?.at)} · Status: {protection?.status||'NOT_RUN'} ·
          Readiness: {monitorReadiness}.
           Selected strategy: {strategyLabel(data.settings.strategies?.[strategy].strategy_version)}. Existing holdings retain their entry strategy’s exit policy.
          Quotes are not guaranteed executable, and pending exits are not completed sales.</p>
        <p className="hint">Last protective trigger: {stamp(protection?.last_exit_trigger_at)} ·
          Quote time: {stamp(protection?.last_exit_source_quote_at)} ·
          Last modeled SELL fill: {stamp(protection?.last_exit_fill_at)} ·
          Monitor cycle: {protection?.cycle_duration_ms?.toFixed(1)||'—'} ms
          (observed runtime, not broker execution latency).</p>
        {account.eod_risk_guard && account.eod_risk_guard.status !== 'EOD_STAGED_RISK_CLEARED' &&
          <div className="notice" role="alert">
            EOD PROTECTION NEEDS ATTENTION: {account.eod_risk_guard.status.replaceAll('_',' ')}.
            Session {account.eod_risk_guard.source_date} ·
            {account.eod_risk_guard.confirmed_stops.length} confirmed stop breaches ·
            {account.eod_risk_guard.missing_evidence_tickers.length} symbols without verified daily evidence.
            Paper SELLs are pending intents; no historical stop price or fill is fabricated.
          </div>}
        {!!protection?.alerts?.length && <div className="notice" role="status">
          Attention: {protection.alerts.map(x=>x.ticker+': '+x.status).join('; ')}
        </div>}
        {(protectedPositions||[]).length>0 && <p className="hint">
          Current broker-marked prices: {protectedPositions?.filter(p=>quoteFresh(p)).length||0}
          /{protectedPositions?.length||0} currently verified. Stale or unsupported marks
          are not displayed as live prices and have no live unrealized P&amp;L.
          Last EOD equity above remains a separate historical valuation.
        </p>}
        {(protectedPositions||[]).length>0?<div className="table-scroll"><table>
          <thead><tr><th>Ticker</th><th>Shares</th><th>Initial stop</th><th>Active stop</th>
            <th>{strategy==='swing'?'Target':'Synthetic 3R reference (no auto-SELL)'}</th>
            <th>Last verified quote</th><th>Unrealized mark P&amp;L</th><th>Outstanding SELL</th></tr></thead>
          <tbody>{(protectedPositions||[]).map(p=>{
            const fresh=quoteFresh(p);
            return <tr key={p.ticker}>
              <td>{p.ticker}</td><td>{p.quantity}</td>
              <td>{money(p.original_stop_inr)}</td><td>{money(p.active_stop_inr)}</td>
              <td>{money(p.target_inr)}</td>
              <td>{fresh?money(p.market_price_inr):'—'} ·
                {fresh?'FRESH':'STALE / NOT LIVE'} ·
                {p.market_price_provider||'—'} · {stamp(p.market_price_at)}
                <small> ({fresh?'validated quote':({
                  NO_LIVE_MARK:'No live broker quote observed',
                  EOD_ONLY:'Completed historical EOD mark only',
                  STALE:'Last quote is older than the safety limit',
                  OFF_SESSION:'Outside the independently verified NSE session',
                  UNVERIFIED:'Broker mark identity, time or price failed validation',
                } as Record<string,string>)[p.market_mark_status||'NO_LIVE_MARK'] ||
                'Broker mark unavailable'})</small></td>
              <td>{fresh?money(p.unrealized_mark_pnl_inr):'—'}
                <small>{fresh?'(before potential exit fees)':' (no verified live mark)'}</small></td>
              <td>{p.pending_exit_quantity>0?p.pending_exit_quantity+' pending ('+(p.pending_exit_reason||'SELL')+')':'No pending exit'}</td>
            </tr>;
          })}</tbody></table></div>:<p className="hint">No open {strategy} positions requiring protection.</p>}
        {!!protection?.pending_exits?.length && <p className="hint">
          Unfilled exit risk: {protection.pending_exits.map(p=>p.ticker+' '+p.remaining+' shares · '+p.status).join('; ')}
        </p>}
        {strategy==='positional'&&!!protection?.research_target_observations?.length&&
          <p className="hint">The Clenow adapter's 3R levels were observed, but are
          research-only; no automatic profit-taking SELL was submitted.</p>}
        {!!protection?.entry_events?.length && <p className="hint">
          Latest next-session paper execution: {protection.entry_events.slice(-5).map(
            e=>(e.ticker||'batch')+': '+e.status+(e.reason?' ('+e.reason+')':'')).join('; ')}
        </p>}
      </section>}
      <div className="two-col">
        <section className="card panel"><h2>Completed daily screening</h2>
          <span className="pill">{latestAttempt?.status||
            (research?.status==='NOT_RUN' && automated && cycleState
              ? cycleState : research?.status||'NOT_RUN')}</span>
          {latestAttempt && <p className="hint" role="status">
            Latest attempted completed session: {latestAttempt.requested_session}
            {' · checked '+latestAttempt.attempted_at}
            {' · '+latestAttempt.status}.
            {latestAttempt.reason ? ' Reason: '+latestAttempt.reason+'.' : ''}
            {latestAttempt.benchmark_error_category
              ? ' Benchmark failure: '+latestAttempt.benchmark_error_category+'.' : ''}
            {!!latestAttempt.benchmark_provider_attempts?.length &&
              ' Provider attempts: '+latestAttempt.benchmark_provider_attempts.map(
                p=>(p.source||'Unknown')+' '+(p.status||'UNKNOWN')+
                (p.reason?' ('+p.reason+')':'')).join('; ')+'.'}
          </p>}
          {attemptCoverage?.complete===false &&
            <p className="hint" role="status">Partial Swing history: usable daily history for
              {' '+attemptCoverage.valid+' of '+attemptCoverage.total}
              {' index members; '+attemptCoverage.excluded+' excluded.'}
              {attemptCoverage.paper_staging_eligible
                ? ' Coverage passes 95%, but a valid benchmark and all other safety checks are still required.'
                : ' Coverage is below the 95% paper-staging floor; research only.'}</p>}
          {previousResult && <p className="hint" role="status">
            Last saved successful result is from {research?.as_of}. These older
            proposals are historical only; a blocked newer scan cannot create
            fresh BUY authorization from them.
          </p>}
          {research?.status==='NOT_RUN' && cycleState==='WAIT_FOR_FINAL_EOD' &&
            <p className="hint">Scheduled screening starts after the completed daily session is available at 18:00 IST. An eligible paper entry can fill only in a later completed session.</p>}
          <p className="hint">Saved research as of {research?.as_of||'not available'} · regime {research?.regime?.state||'unknown'}.
            Price and corporate-action provenance may be unverified.</p>
          {signals.length>0?<div className="table-scroll"><table><thead><tr><th>Ticker</th><th>Setup/action</th><th>Reference close</th><th>Shares</th></tr></thead>
            <tbody>{signals.slice(0,20).map((x,i)=><tr key={String(x.ticker)+'-'+i}>
              <td>{x.ticker}</td><td>{x.action||x.setup||'REVIEW'}</td><td>{money(x.reference_close)}</td>
              <td>{x.target_shares??x.quantity??'—'}</td></tr>)}</tbody></table></div>:
            <p className="hint">No new strategy proposals available.</p>}
          {Boolean(research?.ranked.length) && <details className="cost-settings">
            <summary>Momentum ranking ({research?.ranked.length})</summary>
            <div className="stack-list">{research?.ranked.slice(0,20).map((x,i)=>
              <div key={x.ticker+'-'+i} className="list-row"><strong>{x.ticker}</strong>
                <small>#{x.rank??i+1} · score {x.momentum_score?.toFixed(2)??'unavailable'}</small>
              </div>)}</div></details>}
        </section>
        <section className="card panel"><h2>Open overnight positions</h2>
          {account.accounting.open_positions.length?<div className="stack-list">
            {account.accounting.open_positions.map((p)=><div className="list-row" key={p.ticker}>
              <div><strong>{p.ticker}</strong><small>{p.quantity} shares · average {money(p.average_cost_inr)}</small>
                <small>Stop {money(p.trailing_stop_inr??p.stop_inr)} ·
                  {strategy==='positional'?'Synthetic 3R research reference: ':'Target: '}
                  {money(p.target_inr)}
                  {strategy==='positional'?' (no automatic profit SELL)':''}</small></div>
                <span className="pill">HELD</span></div>)}</div>:
              <p className="hint">No current paper holdings.</p>}
          <p className="hint">Last settlement: {account.last_settlement_session||'never'} ·
            last verified EOD monitor: {account.last_monitor_session||'none'}.
            {strategy==='positional'?' Weekly reviews: '+account.weekly_reviews:''}</p>
        </section>
      </div>
      <section className="card panel"><h2>Staged entries, exits and weekly reviews</h2>
        {batches.length?<div className="stack-list">{[...batches].reverse().slice(0,15).map((batch)=>
          <div className="list-row" key={batch.id}><div><strong>{batch.source_date} · {batch.id.slice(0,10)}</strong>
            <small>{batch.simulated_fills??0} simulated fills · settlement {batch.settlement_session||'pending'} ·
              {batch.execution_model||'NEXT_COMPLETED_SESSION_CLOSE'}</small>
            {batch.status==='STAGED' && <button className="button" disabled={busy}
              onClick={()=>void withdraw(batch.id)}>Withdraw staged batch</button>}
            {batch.status==='STAGED' && <small>Batch withdrawal cancels its pending
              BUY remainder; protective EOD SELL batches are not withdrawable.</small>}
          </div><span className="pill">{batch.status}</span></div>)}</div>:
          <p className="hint">No paper batches yet.</p>}
      </section>
      <div className="two-col">
        <section className="card panel"><h2>Paper performance and delivery costs</h2>
          {daily.length?<div className="table-scroll"><table><thead><tr>
            <th>Date</th><th>Realized P&amp;L</th><th>Costs</th><th>Fills</th><th>Cash</th>
            </tr></thead><tbody>{[...daily].reverse().slice(0,15).map((d)=><tr key={d.date}>
              <td>{d.date}</td><td>{signed(d.realized_net_pnl_inr)}</td>
              <td>{money(d.total_modeled_charges_inr)}</td><td>{d.simulated_fills}</td>
              <td>{money(d.ending_cash_inr)}</td></tr>)}</tbody></table></div>:
            <p className="hint">No settled transactions to evaluate.</p>}
        </section>
        <section className="card panel"><h2>Historical walk-forward research</h2>
          <span className="pill">{view.backtest.status==='NOT_VERIFIED'
            ?'RESEARCH COMPLETE · UNCERTIFIED':view.backtest.status}</span>
          <p className="hint"><strong>Acceptance: {view.backtest.acceptance||'NOT_ACCEPTED'}</strong>.
            {' '}{view.backtest.reason||'The offline walk-forward replay has run, but its historical inputs have not been independently certified. It uses unofficial price history and a static current-stock universe, so historical membership and survivorship are not verified.'}</p>
          {view.backtest.oos && <div className="metric-grid compact">
            <div className="metric"><span>Exploratory fold return</span>
              <strong>{view.backtest.oos.compounded_fold_return_pct.toFixed(2)}%</strong>
              <small>Independent reset; not an investable return</small></div>
            <div className="metric"><span>Worst fold drawdown</span>
              <strong>{view.backtest.oos.worst_fold_drawdown_pct.toFixed(2)}%</strong>
              <small>Close-only equity</small></div>
            <div className="metric"><span>Simulated completed sessions</span>
              <strong>{view.backtest.oos.test_sessions}</strong>
              <small>Folds without parameter fitting</small></div>
            <div className="metric"><span>Closed paper trades</span>
              <strong>{view.backtest.oos.realized_trades}</strong>
              <small>Not live executions</small></div></div>}
          {Boolean(view.backtest.curve?.length) &&
            <BacktestEquityCurve points={view.backtest.curve||[]} />}
          {Boolean(view.backtest.folds?.length) && <details className="cost-settings">
            <summary>Inspect each out-of-sample simulation</summary>
            <div className="table-scroll"><table><thead><tr><th>Window</th><th>Return</th>
            <th>Drawdown</th><th>Nifty reference</th><th>Excess (pp)</th>
            <th>Sharpe</th><th>Trades</th><th>Win rate</th><th>Costs</th></tr></thead>
            <tbody>{view.backtest.folds?.map((f,i)=><tr key={f.start_session+'-'+i}>
              <td>{f.start_session}–{f.end_session}</td>
              <td>{f.metrics.return_pct.toFixed(2)}%</td>
              <td>{f.metrics.max_drawdown_pct.toFixed(2)}%</td>
              <td>{f.metrics.nifty_reference_return_pct.toFixed(2)}%</td>
              <td>{f.metrics.excess_vs_nifty_pct_points.toFixed(2)}</td>
              <td>{f.metrics.sharpe?.toFixed(2)??'Insufficient variance'}</td>
              <td>{f.metrics.realized_trades}</td>
              <td>{f.metrics.win_rate_pct?.toFixed(1)??'No trades'}%</td>
              <td>{money(f.metrics.modeled_fees_inr)}</td>
            </tr>)}</tbody></table></div></details>}
          {!!view.backtest.acceptance_blockers?.length && <details className="cost-settings">
            <summary>Acceptance blockers ({view.backtest.acceptance_blockers.length})</summary>
            <div className="stack-list">{view.backtest.acceptance_blockers.map((x,i)=>
              <div className="list-row" key={x+'-'+i}><small>{x.replaceAll('_',' ')}</small></div>)}
            </div></details>}
          <p className="hint">Research costs are modeled, not contract notes. A static current
            universe produces survivorship bias. No historical claim of alpha, safe stops, or
            live NSE execution is authorized by these diagnostics.</p>
        </section>
      </div>
    </>}
    <p className="hint">Overnight orchestration: {data.overnight_automation?.status||'NOT_STARTED'}.
      EOD stop checks cannot replace real-time protective orders.</p>
  </div>;
}
