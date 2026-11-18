import type {
  ComparisonHorizon, NiftyScreenFunnel, Snapshot,
  PaperOperationalReview,
} from './types';

const HORIZONS: ComparisonHorizon[] = ['intraday','swing','positional'];
const TITLES: Record<ComparisonHorizon,string> = {
  intraday: 'Intraday', swing: 'Swing', positional: 'Positional',
};

function readable(value: string | null | undefined) {
  return value ? value.replaceAll('_',' ') : 'Not recorded';
}
function money(value: number | null | undefined) {
  return value == null || !Number.isFinite(value) ? '—' :
    new Intl.NumberFormat('en-IN', {
      style:'currency', currency:'INR', maximumFractionDigits:2,
    }).format(value);
}
function count(value: number | null | undefined) {
  return value == null || !Number.isFinite(value) ? 'Unverified' :
    new Intl.NumberFormat('en-IN').format(value);
}
function time(value: string | null | undefined) {
  if (!value) return 'Not recorded';
  const parsed=new Date(value);
  return Number.isFinite(parsed.getTime()) ?
    parsed.toLocaleString('en-IN',{timeZone:'Asia/Kolkata',
      dateStyle:'medium',timeStyle:'short'}) : 'Invalid source timestamp';
}

function OriginalExitPolicies({data}: {data:Snapshot}) {
  const audit=data.operational_review;
  const rows=audit?.exit_policies ?? [];
  const observed=Date.parse(data.as_of);
  const stale=!Number.isFinite(observed) || observed>Date.now()+30_000 ||
    Date.now()-observed>20_000;
  return <section className="card panel comparison-panel" aria-label="Actual saved per-holding original exit policies">
    <div className="section-heading">
      <div><span className="eyebrow">POINT 10 · ORIGINAL PAPER SOURCE</span>
        <h2>Effective exit policy for each holding</h2></div>
      <span className={'comparison-flag '+(stale?'caution':'')}>
        {stale?'STALE PAPER SNAPSHOT':'READ-ONLY ORIGINAL LEDGER'}
      </span>
    </div>
    <p className="hint">These are the policies and exit levels actually stored on each existing paper position. The active account's newest strategy is not substituted for a legacy holding. A stored stop is not proof of a filled SELL or a guaranteed maximum loss.</p>
    {!audit ? <div className="comparison-empty">No source-linked exit-policy snapshot is available. All policy identities remain unverified.</div> :
    rows.length===0 ? <div className="comparison-empty">No current open paper positions have saved exit-policy records.</div> :
    <div className="comparison-scroll"><table className="comparison-table comparison-wide-table">
      <thead><tr><th scope="col">Holding / version</th><th scope="col">Original policy proof</th>
        <th scope="col">Exit mode</th><th scope="col">Original / active stops</th>
        <th scope="col">Targets / emergency</th>
        <th scope="col">R milestones / EOD structure</th>
        <th scope="col">Pending protective SELL</th></tr></thead>
      <tbody>{rows.map((row,index)=><tr key={row.horizon+row.ticker+index}>
        <th scope="row">{TITLES[row.horizon]} · {row.ticker}
          <small className="comparison-cell-detail">Shares {row.quantity ?? 'unknown'}</small>
          <small className="comparison-cell-detail">{row.strategy_version || 'Unverified strategy version'}</small></th>
        <td><span className={'comparison-flag '+(
          row.original_policy_proof==='PERSISTED_POSITION_POLICY_MATCHES_PINNED_CONTRACT' ?
          '' : 'caution')}>{row.original_policy_proof==='PERSISTED_POSITION_POLICY_MATCHES_PINNED_CONTRACT' ?
          'LEDGER VERSION MATCH' : 'POLICY UNVERIFIED'}</span>
          <small className="comparison-cell-detail">Exit: {readable(row.exit_policy_version)}</small>
          <small className="comparison-cell-detail">Risk: {readable(row.risk_policy_version)}</small>
          <small className="comparison-cell-detail">Fees: {readable(row.cost_policy_version)}</small></td>
        <td>{readable(row.source_exit_mode)}
          <small className="comparison-cell-detail">Time exit: {row.time_exit_at_ist || 'Not recorded'}</small>
        </td>
        <td>Original {money(row.original_stop_inr)}
          <small className="comparison-cell-detail">Stored stop {money(row.current_stop_inr)}</small>
          <small className="comparison-cell-detail">Trailing / effective {money(row.active_trailing_stop_inr)}</small></td>
        <td>Target {money(row.target_inr)}
          <small className="comparison-cell-detail">T1 {money(row.t1_inr)}</small>
          <small className="comparison-cell-detail">Emergency {money(row.catastrophe_stop_inr)}</small></td>
        <td>First-fill R {money(row.first_fill_r_inr)}
          <small className="comparison-cell-detail">1.2R {row.r12_active===null?'Not recorded':row.r12_active?'Activated':'Inactive'} · 1.5R {row.r15_active===null?'Not recorded':row.r15_active?'Activated':'Inactive'}</small>
          <small className="comparison-cell-detail">Holding sessions: {row.holding_sessions ?? '—'}</small>
          <small className="comparison-cell-detail">Below SMA200 closes: {row.below_sma200_consecutive ?? '—'}</small></td>
        <td>{row.pending_protective_sell_shares===null ?
          'Not reported' : count(row.pending_protective_sell_shares)+' shares'}
          <small className="comparison-cell-detail">{readable(row.pending_exit_reason)}</small>
          <small className="comparison-cell-detail">Market mark: {readable(row.monitor_quote_status)}</small></td>
      </tr>)}</tbody></table></div>}
    <p className="hint">Readiness comes from the real protective monitor and per-ticker market data, not this table. Original exit-policy identifiers and numbers may be absent for older holdings; those values are deliberately not reconstructed from the latest policy.</p>
  </section>;
}

function FunnelStage({label,value}: {label:string;value:number|null|undefined}) {
  return <div className="comparison-funnel-stage">
    <span>{label}</span><strong>{count(value)}</strong>
  </div>;
}

function Nifty500Funnel({data}: {data:Snapshot}) {
  const all=HORIZONS.map(horizon=>{
    const funnel: NiftyScreenFunnel | undefined=horizon==='intraday' ?
      data.scanner.screening_funnel :
      data.overnight?.[horizon]?.research?.screening_funnel;
    return {horizon,funnel};
  });
  return <section className="card panel comparison-panel" aria-label="Nifty 500 complete per-strategy screening funnel">
    <div className="section-heading">
      <div><span className="eyebrow">POINT 11 · FULL ORIGINAL RESEARCH UNIVERSE</span>
        <h2>Nifty 500: members → eligible → top 25 → verified</h2></div>
      <span className="pill muted">Research only · not a BUY trigger</span>
    </div>
    <p className="hint">Each count comes from its own saved source report. Approximately 500 official as-of index constituents must be accounted for; failed or missing histories never vanish from the denominator. Top 25 is a ranking, and source-verified history does not mean a next-session BUY order was approved or filled.</p>
    <div className="comparison-funnel-grid">
      {all.map(({horizon,funnel})=><article className="comparison-sleeve" key={horizon}>
        <div className="comparison-sleeve-heading"><strong>{TITLES[horizon]}</strong>
          <span className={'comparison-flag '+(
            funnel?.status?.startsWith('CURRENT_') ||
            funnel?.status?.startsWith('SOURCE_VERIFIED_') ? '' : 'caution')}>
            {readable(funnel?.status ?? 'SOURCE_UNAVAILABLE')}
          </span></div>
        <div className="comparison-funnel-stages">
          <FunnelStage label="Official Nifty 500 members" value={funnel?.official_nifty500_count}/>
          <FunnelStage label="Usable history" value={funnel?.history_available_count}/>
          <FunnelStage label="Strategy eligible" value={funnel?.eligible_strategy_candidates}/>
          <FunnelStage label="Original top 25 ranked" value={funnel?.top25_count}/>
          <FunnelStage label="Source-qualified top 25" value={funnel?.source_verified_top25_count}/>
          <FunnelStage label="Next-session entry verified" value={funnel?.next_session_execution_verified_count}/>
        </div>
        <p className="hint">Research: {funnel?.as_of || 'not available'} · Captured {time(funnel?.captured_at)}.
          {' '}Strategy result: {readable(funnel?.report_status)}.
          {' '}Ranking evidence: {readable(funnel?.ranking_evidence_status)}.
          {' '}Unusable source rows: {count(funnel?.history_excluded_count)}.
          {' '}Trading authorization: <strong>Not established by screening</strong>.</p>
        {funnel?.top25?.length ? <div className="comparison-top25" aria-label={TITLES[horizon]+' original top 25'}>
          {funnel.top25.map(row=><span key={row.ticker} className="comparison-top25-ticker">
            {row.rank}. {row.ticker} <small>{row.score.toFixed(3)}</small>
          </span>)}
        </div> : <p className="hint">Original complete ranking not available or research incomplete; no top-25 stocks fabricated.</p>}
      </article>)}
    </div>
  </section>;
}

function CancellationDiagnostics({audit}: {audit:PaperOperationalReview|undefined}) {
  const sources=audit?.cancellations;
  const events=HORIZONS.flatMap(horizon=>(sources?.[horizon]?.events??[])
    .map(row=>({...row,horizon}))).sort((a,b)=>(
      b.at??'').localeCompare(a.at??'')).slice(0,36);
  const details=HORIZONS.flatMap(horizon=>(sources?.[horizon]?.intent_revocations??[])
    .map(row=>({...row,horizon}))).sort((a,b)=>(
      b.at??'').localeCompare(a.at??'')).slice(0,12);
  const batchRows=HORIZONS.flatMap(horizon=>(sources?.[horizon]?.staged_batch_cancellations??[])
    .map(row=>({...row,horizon}))).sort((a,b)=>(
      b.at??'').localeCompare(a.at??'')).slice(0,12);
  return <section className="card panel comparison-panel" aria-label="Unified original paper cancellation diagnostics">
    <div className="section-heading">
      <div><span className="eyebrow">POINT 12 · ORIGINAL ORDER/EVENT JOURNALS</span>
        <h2>Cancellation, rejection &amp; protection diagnostics</h2></div>
      <span className="pill muted">All three paper portfolios</span>
    </div>
    <p className="hint">Cancelled submitted orders, rejected proposals, expired orders, deliberate BUY revocations and withdrawn staged batches are distinct events. The counts are checked against original paper order IDs and event records; a rejected BUY is not booked as released cash, and a canceled protective SELL must be investigated.</p>
    <div className="comparison-scroll"><table className="comparison-table">
      <thead><tr><th scope="col">Strategy</th><th scope="col">Journal status</th>
        <th scope="col">Cancelled</th><th scope="col">Rejected</th>
        <th scope="col">Expired</th><th scope="col">Pending BUYs</th>
        <th scope="col">Protective SELL cancels</th><th scope="col">Source mismatches</th></tr></thead>
      <tbody>{HORIZONS.map(horizon=>{
        const row=sources?.[horizon], x=row?.counts;
        return <tr key={horizon}><th scope="row">{TITLES[horizon]}</th>
          <td><span className={'comparison-flag ' + (
            row?.status==='ORIGINAL_PAPER_EVENT_CROSSCHECK_COMPLETE'?'':'caution')}>
            {readable(row?.status??'SOURCE_UNAVAILABLE')}</span></td>
          <td>{count(x?.cancelled)}</td><td>{count(x?.rejected)}</td>
          <td>{count(x?.expired)}</td><td>{count(x?.pending_buys)}</td>
          <td>{count(x?.cancelled_protective_sells)}</td>
          <td>{count(x?.source_discrepancies)}</td>
        </tr>;
      })}</tbody></table></div>
    {events.length ? <>
      <h3 className="comparison-subtitle">Recent original order events</h3>
      <div className="comparison-scroll"><table className="comparison-table">
        <thead><tr><th scope="col">Time (IST)</th><th scope="col">Sleeve / ticker</th>
          <th scope="col">Event</th><th scope="col">Reason</th>
          <th scope="col">Unfilled shares / earlier partial</th></tr></thead>
        <tbody>{events.map((r,i)=><tr key={r.horizon+r.ticker+r.at+i}>
          <td>{time(r.at)}</td><th scope="row">{TITLES[r.horizon]} · {r.ticker||'Unknown'}</th>
          <td>{r.side} {r.kind}</td><td>{readable(r.reason)}</td>
          <td>{r.remaining_shares} / {r.order_was_partially_filled?'Partially filled':'No partial fill'}</td>
        </tr>)}</tbody></table></div>
    </> : <p className="hint">No journal-matched cancellation rows are available in the supplied account snapshots. Check the source statuses above before interpreting zero activity.</p>}
    {details.length ? <>
      <h3 className="comparison-subtitle">Explicit intentional BUY revocations (separate from order cancellations)</h3>
      <div className="comparison-scroll"><table className="comparison-table">
        <thead><tr><th scope="col">Time / sleeve</th><th scope="col">Reason</th>
          <th scope="col">Pending BUYs cancelled</th>
          <th scope="col">New BUY intents blocked</th>
          <th scope="col">Shares released</th>
          <th scope="col">Protective SELLs cancelled</th></tr></thead>
        <tbody>{details.map((r,i)=><tr key={r.horizon+i}>
          <th scope="row">{TITLES[r.horizon]} · {time(r.at)}</th>
          <td>{readable(r.reason)}</td><td>{r.affected_pending_buy_orders}</td>
          <td>{r.blocked_new_buy_intents}</td>
          <td>{count(r.cancelled_remaining_shares)}</td>
          <td>{count(r.protective_sells_cancelled)}</td>
        </tr>)}</tbody></table></div>
    </> : null}
    {batchRows.length ? <p className="hint"><strong>Withdrawn staged batches:</strong>{' '}
      {batchRows.map((r,i)=><span key={i}>{TITLES[r.horizon]} ({readable(r.reason)}, {time(r.at)}){i<batchRows.length-1?' · ':''}</span>)}
    </p> : null}
    <p className="hint">This panel never cancels orders. A missing or inconsistent paper journal is a diagnostic failure, not permission to retry entries or assume positions are safe.</p>
  </section>;
}

export default function OperationalAudit({data}: {data:Snapshot}) {
  return <>
    <OriginalExitPolicies data={data}/>
    <Nifty500Funnel data={data}/>
    <CancellationDiagnostics audit={data.operational_review}/>
  </>;
}
