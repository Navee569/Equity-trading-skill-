import { useEffect, useState } from 'react';
import { strategyComparison } from './api';
import './StrategyComparison.css';
import type {
  ComparisonHorizon, ComparisonProfile, Snapshot,
  StrategyComparisonReview,
} from './types';

const HORIZONS: ComparisonHorizon[] = ['intraday', 'swing', 'positional'];
const PROFILES: ComparisonProfile[] = ['baseline', 'gemini'];
const TITLES: Record<ComparisonHorizon, string> = {
  intraday: 'Intraday', swing: 'Swing', positional: 'Positional',
};

function money(value: number | null | undefined): string {
  return value == null || !Number.isFinite(value) ? '—' :
    new Intl.NumberFormat('en-IN', {
      style: 'currency', currency: 'INR', minimumFractionDigits: 2,
      maximumFractionDigits: 2,
    }).format(value);
}
function configuredMoney(value: unknown): string {
  if (value == null || value === '') return '—';
  const parsed=Number(value);
  return Number.isFinite(parsed) && parsed >= 0 ? money(parsed) : '—';
}
function dateTime(value: string | null | undefined): string {
  if (!value) return 'No recorded observation';
  const stamp = new Date(value);
  return !Number.isFinite(stamp.getTime()) ? 'Invalid observation time' :
    new Intl.DateTimeFormat('en-IN', {
      dateStyle: 'medium', timeStyle: 'short', timeZone: 'Asia/Kolkata',
    }).format(stamp);
}
function statusLabel(value: string) {
  return value.replaceAll('_', ' ');
}

function CurrentSafety({ data }: { data: Snapshot }) {
  const [wallClock,setWallClock]=useState(()=>Date.now());
  useEffect(()=>{
    const id=window.setInterval(()=>setWallClock(Date.now()),5000);
    return ()=>window.clearInterval(id);
  },[]);
  const ageMs=wallClock-Date.parse(data.as_of);
  const snapshotStale=!Number.isFinite(ageMs) || ageMs < -30000 || ageMs > 20000;
  const sources = data.providers.nifty500_source;
  const positions = HORIZONS.map((horizon) => {
    const mark = data.live_pnl?.[horizon];
    const isOvernight = horizon !== 'intraday';
    const overnight = horizon === 'intraday' ? undefined : data.overnight?.[horizon];
    const account = overnight?.account;
    const protection = horizon === 'swing' ? account?.swing_protection :
      horizon === 'positional' ? account?.positional_protection : undefined;
    const unknownMark = snapshotStale || !mark ||
      !['FRESH_INDICATIVE_MARK', 'NO_OPEN_POSITIONS'].includes(mark.status);
    const protectedAge=protection?.at ? wallClock-Date.parse(protection.at) : NaN;
    const protectionStale=!Number.isFinite(protectedAge) ||
      protectedAge < -30000 || protectedAge > 180000;
    const readinessVerified = protection?.readiness === 'READY' ||
      protection?.readiness === 'READY_OFF_SESSION';
    const protectionUnverified = isOvernight && (account?.accounting.open_positions.length ?? 0) > 0 &&
      (!protection || protectionStale || !readinessVerified ||
        !!protection.pending_exits?.length || !!protection.alerts?.length);
    return {
      horizon, mark, account, unknownMark, protection,
      protectionUnverified, label: TITLES[horizon],
    };
  });
  const contracts=HORIZONS.map(horizon=>({
    horizon, label:TITLES[horizon],
    meta:horizon==='intraday' ? data.trading.strategy_contracts :
      data.overnight?.[horizon]?.account?.strategy_contracts,
  }));
  return <section className="card panel comparison-panel" aria-label="Current deployed paper risk controls">
    <div className="section-heading"><div><span className="eyebrow">CURRENT DEPLOYED PAPER ACCOUNT</span>
      <h2>Risk and execution readiness</h2></div>
      <span className="pill muted">Read-only</span></div>
    <p className="hint">This section describes the existing paper dashboard, not the separate F11 comparison study. A running worker or a recorded mark does not authorize an order.</p>
    {snapshotStale && <div className="alert-box" role="alert">Dashboard snapshot is stale or its timestamp is unverified. Current market, risk and quote-readiness indicators must be refreshed before relying on them.</div>}
    <div className="comparison-risk-grid">
      <div className="comparison-risk-item"><span>NSE session</span>
        <strong>{snapshotStale ? 'SNAPSHOT STALE' : statusLabel(data.market.status)}</strong>
        <small>{data.market.status === 'OPEN' ? 'Verify the per-stock quote and trade window separately' :
          'New paper entries require verified exchange execution evidence'}</small></div>
      <div className="comparison-risk-item"><span>New paper entries</span>
        <strong>{snapshotStale ? 'STATUS STALE' : data.entry_control.halted ? 'HALTED' : 'No manual halt'}</strong>
        <small>{data.entry_control.halted ? data.entry_control.reason :
          'Other strategy, broker and risk gates still apply'}</small></div>
      <div className="comparison-risk-item"><span>Official Nifty 500 source</span>
        <strong>{!snapshotStale && sources?.status === 'CURRENT' ? 'Current source' : 'Not verified'}</strong>
        <small>{sources?.count ?? '—'} reported constituents · never infer full coverage from a count</small></div>
      <div className="comparison-risk-item"><span>Market data stream</span>
        <strong>{snapshotStale ? 'STATUS STALE' : statusLabel(data.providers.stream_status)}</strong>
        <small>Transport connected does not establish executable quote depth</small></div>
    </div>
    <h3 className="comparison-subtitle">Saved intraday paper risk limits</h3>
    <div className="comparison-risk-budget">
      <div><span>Maximum open positions</span><strong>{data.settings.paper?.max_open_positions ?? '—'}</strong></div>
      <div><span>Maximum one-trade loss</span><strong>{configuredMoney(data.settings.paper?.risk_limits.max_loss_per_trade_inr)}</strong></div>
      <div><span>Daily loss limit</span><strong>{configuredMoney(data.settings.paper?.risk_limits.max_daily_loss_inr)}</strong></div>
      <div><span>Portfolio exposure cap</span><strong>{data.settings.paper?.max_portfolio_exposure_pct == null ? '—' : `${data.settings.paper.max_portfolio_exposure_pct}%`}</strong></div>
      <div><span>Sector exposure cap</span><strong>{data.settings.paper?.max_sector_exposure_pct == null ? '—' : `${data.settings.paper.max_sector_exposure_pct}%`}</strong></div>
    </div>
    <p className="hint">These limits come from last-read saved intraday paper settings. A worker may require a restart before changed settings take effect. Overnight accounts have their own separate strategy risk policies.</p>
    <div className="comparison-sleeve-grid">
      {positions.map(({horizon,label,mark,account,unknownMark,protection,protectionUnverified}) =>
        <article key={horizon} className="comparison-sleeve">
          <div className="comparison-sleeve-heading"><strong>{label}</strong>
            <span className={unknownMark || protectionUnverified ? 'comparison-flag caution' : 'comparison-flag'}>
              {unknownMark ? 'MARK NOT VERIFIED' : protectionUnverified ?
                'PROTECTION CHECK NEEDED' : 'MARK OBSERVED'}
            </span></div>
          <dl><div><dt>Indicative equity</dt><dd>{unknownMark ? '—' : money(mark?.marked_equity_inr)}</dd></div>
            <div><dt>Mark freshness</dt><dd>{statusLabel(mark?.status ?? 'UNAVAILABLE')}</dd></div>
            <div><dt>Open positions</dt><dd>{mark?.positions_total ?? '—'}</dd></div>
            {horizon !== 'intraday' && <>
              <div><dt>Stop monitor</dt><dd>{statusLabel(protection?.readiness ?? protection?.status ?? 'NOT_VERIFIED')}</dd></div>
              <div><dt>Pending protective SELLs</dt><dd>{protection?.pending_exits?.length ?? '—'}</dd></div>
              <div><dt>EOD guard</dt><dd>{statusLabel(account?.eod_risk_guard?.status ?? 'NOT_VERIFIED')}</dd></div>
            </>}</dl>
        </article>)}
    </div>
    <h3 className="comparison-subtitle">Active deployed strategy and policy versions</h3>
    <div className="comparison-scroll"><table className="comparison-table">
      <thead><tr><th scope="col">Strategy</th><th scope="col">Active strategy</th>
        <th scope="col">Risk policy</th><th scope="col">Exit policy</th>
        <th scope="col">Fee policy</th></tr></thead>
      <tbody>{contracts.map(({horizon,label,meta}) => {
        const active=meta?.active_contract;
        return <tr key={horizon}><th scope="row">{label}</th>
          <td>{active?.strategy_version || 'Not observed'}</td>
          <td>{active?.risk_policy_version || 'Not verified'}</td>
          <td>{active?.exit_policy_version || 'Not verified'}</td>
          <td>{active?.cost_policy_version || 'Not verified'}</td>
        </tr>;
      })}</tbody>
    </table></div>
    <p className="hint">These contract identities come from existing deployed paper ledgers, where available. Legacy holdings can retain different original risk, exit and fee policies. No configuration or position is changed by this display.</p>
    <p className="hint">Quotes may turn stale between updates. Unrealized P&amp;L is indicative, excludes possible exit costs and is not an executable sale price. Unverified protective orders may remain unfilled.</p>
  </section>;
}

function VersionMatrix({ review }: { review: StrategyComparisonReview }) {
  return <section className="card panel comparison-panel" aria-label="Baseline and Gemini strategy version identities">
    <div className="section-heading"><div><span className="eyebrow">SIX ISOLATED PAPER STRATEGIES</span>
      <h2>Source-pinned strategy versions</h2></div>
      <span className="pill muted">Historical positions retain original policy</span></div>
    <div className="comparison-scroll"><table className="comparison-table">
      <thead><tr><th scope="col">Horizon</th><th scope="col">Baseline</th><th scope="col">Gemini</th></tr></thead>
      <tbody>{HORIZONS.map((horizon) => <tr key={horizon}><th scope="row">{TITLES[horizon]}</th>
        {PROFILES.map((label) => {
          const version = review.versions[label][horizon];
          return <td key={label}>
            <strong className="comparison-version">{version.observed || version.expected}</strong>
            <small>{version.matched ? 'Observed source version matches' :
              'Expected policy only · no verified account observation'}</small>
          </td>;
        })}</tr>)}</tbody>
    </table></div>
    <p className="hint">Expected versions come from the pinned strategy contracts. Until an F11 paper observation has been checked, expected does not mean currently active. Older holdings and fee/exit policies are not silently relabelled.</p>
  </section>;
}

function EvidenceComparison({ review }: { review: StrategyComparisonReview }) {
  const recorded = review.comparison !== null && review.profiles !== null;
  return <>
    <section className="card panel comparison-panel" aria-label="Observed baseline versus Gemini paper comparison">
      <div className="section-heading"><div><span className="eyebrow">F11 FORWARD PAPER OBSERVATIONS</span>
        <h2>Baseline vs Gemini</h2></div>
        <span className={'comparison-flag ' + (recorded && review.status !== 'STALE_OBSERVATION' ? '' : 'caution')}>
          {statusLabel(review.status)}</span></div>
      <p className="hint">{review.reason}. Last captured: {dateTime(review.last_observed_at)}.
        {' '}{review.observations} recorded snapshot{review.observations === 1 ? '' : 's'}.</p>
      {!recorded ? <div className="comparison-empty" role="status">
        <strong>No valid comparison evidence to display</strong>
        <p>Configure <code>DAY_TRADER_GEMINI_REVIEW_DIR</code> on the dashboard server and collect real F11 observations from six isolated paper accounts. No performance values are substituted.</p>
      </div> : <>
        <div className="comparison-note" role="status">
          <strong>Descriptive paper marks only — NOT certified outperformance.</strong>
          <span>Two independently funded virtual profiles, each starting with {money(review.comparison!.capital_per_profile_inr)}. No shared live capital, independently certified fills or validated trading edge.</span>
        </div>
        <div className="comparison-scroll"><table className="comparison-table">
          <thead><tr><th scope="col">Strategy</th><th scope="col">Baseline paper equity</th>
            <th scope="col">Gemini paper equity</th><th scope="col">Gemini − Baseline *</th></tr></thead>
          <tbody>{HORIZONS.map((horizon) => {
            const entry = review.comparison!.by_horizon[horizon];
            return <tr key={horizon}><th scope="row">{TITLES[horizon]}</th>
              <td>{money(entry.baseline_marked_equity_inr)}</td>
              <td>{money(entry.gemini_marked_equity_inr)}</td>
              <td className="comparison-delta">{entry.gemini_minus_baseline_inr > 0 ? '+' : ''}
                {money(entry.gemini_minus_baseline_inr)}</td></tr>;
          })}</tbody>
        </table></div>
        <small className="comparison-caption">* Marked-equity differences only. Marks may be stale, may omit future exit fees and are not independently verified execution proceeds.</small>
      </>}
    </section>
    {recorded && <section className="card panel comparison-panel" aria-label="Strategy sample gates and observation risk">
      <div className="section-heading"><div><span className="eyebrow">AUDIT SAMPLE MILESTONES</span>
        <h2>Trade evidence &amp; exit risks</h2></div><span className="pill muted">Not profitability certification</span></div>
      <div className="comparison-scroll"><table className="comparison-table">
        <thead><tr><th scope="col">Horizon</th><th scope="col">Profile</th>
          <th scope="col">Samples / target</th><th scope="col">Open</th>
          <th scope="col">≤120s exits</th><th scope="col">Unverified trade evidence</th>
          <th scope="col">Milestone</th></tr></thead>
        <tbody>{HORIZONS.flatMap((horizon) => PROFILES.map((label) => {
          const row=review.profiles![label][horizon];
          const missing=row.unverified_exit_age_count + row.unverified_completion_count;
          return <tr key={label+horizon}><th scope="row">{TITLES[horizon]}</th>
            <td className="comparison-capitalize">{label}</td>
            <td>{row.sample_count == null ? '—' : row.sample_count} / {row.sample_target}</td>
            <td>{row.open_positions}</td>
            <td>{row.early_exit_count}</td>
            <td>{missing}{row.legacy_trades_excluded ? ` · ${row.legacy_trades_excluded} legacy excluded` : ''}</td>
            <td><span className={row.sample_gate_met ? 'comparison-flag' : 'comparison-flag caution'}>
              {row.sample_gate_met ? 'SAMPLE COUNT MET' : 'MORE EVIDENCE NEEDED'}</span></td>
          </tr>;
        }))}</tbody>
      </table></div>
      <p className="hint">Intraday and swing samples require completed flat-to-flat position cycles. Positional samples count distinct completed review months. An early exit is an investigation flag, not automatic evidence of an incorrect SELL.</p>
      <p className="hint">Independent market-data provenance, corporate actions, broker executions, fee assumptions, and holdout/out-of-sample statistical acceptance remain unverified.</p>
    </section>}
  </>;
}

export default function StrategyComparison({data,token}: {
  data: Snapshot; token: string;
}) {
  const [review,setReview]=useState<StrategyComparisonReview | null>(null);
  const [error,setError]=useState('');
  const [loading,setLoading]=useState(true);
  const [refresh,setRefresh]=useState(0);

  useEffect(() => {
    const controller=new AbortController();
    const fetchReport=async () => {
      try {
        const result=await strategyComparison(token,controller.signal);
        if (controller.signal.aborted) return;
        setReview(result); setError(''); setLoading(false);
      } catch (cause) {
        if (controller.signal.aborted) return;
        setReview(null);
        setError(cause instanceof Error ? cause.message : 'Comparison report is unavailable');
        setLoading(false);
      }
    };
    void fetchReport();
    const timer=window.setInterval(()=>{void fetchReport();},60_000);
    return () => {controller.abort();window.clearInterval(timer);};
  },[token,refresh]);

  return <div className="comparison-workspace">
    <div className="comparison-intro">
      <p>Read-only controls, strategy contract identities, and separately observed baseline/Gemini paper results. Nothing on this page can create an order, change capital or deploy a worker.</p>
      <button type="button" className="button" onClick={() => {
        setLoading(true);setRefresh(value=>value+1);
      }}>Refresh evidence</button>
    </div>
    <CurrentSafety data={data}/>
    {error && <div className="alert-box" role="alert">{error}. No performance figures are available.</div>}
    {loading && <p className="hint" role="status">Checking signed-in paper comparison evidence…</p>}
    {review && <><VersionMatrix review={review}/><EvidenceComparison review={review}/></>}
  </div>;
}
