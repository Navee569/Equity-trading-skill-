import { useState } from 'react';
import { cancelOvernightBatch } from './api';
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
  const view=data.overnight?.[strategy];
  const account=view?.account;
  const research=view?.research;
  const config=data.settings.overnight;
  const automated=Boolean(config?.automation_enabled && config[strategy].enabled);
  const cycleState=data.overnight_automation?.strategies.find(x=>x.strategy===strategy)?.status;
  const label=strategy==='swing'?'Swing trading':'Positional trading';
  const protection = strategy==='swing'?account?.swing_protection:account?.positional_protection;
  const protectedPositions = strategy==='swing'?
    account?.swing_protected_positions:account?.positional_protected_positions;
  async function withdraw(id:string) {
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
  return <div className="overnight-desk">
    <section className="card panel">
      <span className="eyebrow">ISOLATED OVERNIGHT · PAPER ONLY</span>
      <h2>{label}</h2>
      <p className="hint">Automation: {automated?'ENABLED':'DISABLED'} ·
        EOD quote marks are not live prices. Simulation places no broker orders.
         Market-hours paper stops can create protective SELL intents. A fill requires
        validated broker book depth and completed-bar evidence; no stop price is guaranteed.</p>
      {notice && <div className="notice" role="status">{notice}</div>}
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
      {<section className="card panel" aria-label={strategy+' protective monitoring'}>
        <h2>Market-hours paper protection</h2>
        <p className="hint">Last monitor: {stamp(protection?.at)} · Status: {protection?.status||'NOT_RUN'}.
          {strategy==='positional'?' Weekly Clenow rankings continue after EOD; protective stops run independently.':' Swing signals still use the original EOD rules.'}
          The legacy next-completed-close execution model remains the default.
          Quotes are not guaranteed executable, and pending exits are not completed sales.</p>
        <p className="hint">Last protective trigger: {stamp(protection?.last_exit_trigger_at)} ·
          Quote time: {stamp(protection?.last_exit_source_quote_at)} ·
          Last modeled SELL fill: {stamp(protection?.last_exit_fill_at)} ·
          Monitor cycle: {protection?.cycle_duration_ms?.toFixed(1)||'—'} ms
          (observed runtime, not broker execution latency).</p>
        {!!protection?.alerts?.length && <div className="notice" role="status">
          Attention: {protection.alerts.map(x=>x.ticker+': '+x.status).join('; ')}
        </div>}
        {(protectedPositions||[]).length>0?<div className="table-scroll"><table>
          <thead><tr><th>Ticker</th><th>Shares</th><th>Initial stop</th><th>Active stop</th>
            <th>{strategy==='swing'?'Target':'Synthetic 3R reference (no auto-SELL)'}</th>
            <th>Last verified quote</th><th>Unrealized mark P&amp;L</th><th>Outstanding SELL</th></tr></thead>
          <tbody>{(protectedPositions||[]).map(p=><tr key={p.ticker}>
            <td>{p.ticker}</td><td>{p.quantity}</td>
            <td>{money(p.original_stop_inr)}</td><td>{money(p.active_stop_inr)}</td>
            <td>{money(p.target_inr)}</td>
            <td>{money(p.market_price_inr)} · {p.market_price_provider||'—'} · {stamp(p.market_price_at)}</td>
            <td>{money(p.unrealized_mark_pnl_inr)} <small>(before potential exit fees)</small></td>
            <td>{p.pending_exit_quantity>0?p.pending_exit_quantity+' pending ('+(p.pending_exit_reason||'SELL')+')':'No pending exit'}</td>
          </tr>)}</tbody></table></div>:<p className="hint">No open {strategy} positions requiring protection.</p>}
        {!!protection?.pending_exits?.length && <p className="hint">
          Unfilled exit risk: {protection.pending_exits.map(p=>p.ticker+' '+p.remaining+' shares · '+p.status).join('; ')}
        </p>}
        {strategy==='positional'&&!!protection?.research_target_observations?.length&&
          <p className="hint">The Clenow adapter's 3R levels were observed, but are
          research-only; no automatic profit-taking SELL was submitted.</p>}
        {!!protection?.entry_events?.length && <p className="hint">
          Latest next-session paper execution: {protection.entry_events.slice(-5).map(
            e=>(e.ticker||'batch')+': '+e.status).join('; ')}
        </p>}
      </section>}
      <div className="two-col">
        <section className="card panel"><h2>Completed daily screening</h2>
          <span className="pill">{research?.status==='NOT_RUN' && automated && cycleState
            ? cycleState : research?.status||'NOT_RUN'}</span>
          {research?.status==='NOT_RUN' && cycleState==='WAIT_FOR_FINAL_EOD' &&
            <p className="hint">Scheduled screening starts after the completed daily session is available at 18:00 IST. An eligible paper entry can fill only in a later completed session.</p>}
          <p className="hint">As of {research?.as_of||'not available'} · regime {research?.regime?.state||'unknown'}.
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
          <span className="pill">{view.backtest.status}</span>
          <p className="hint"><strong>Acceptance: {view.backtest.acceptance||'NOT_ACCEPTED'}</strong>.
            {' '}{view.backtest.reason||'Independent point-in-time backtests are not verified.'}</p>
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
