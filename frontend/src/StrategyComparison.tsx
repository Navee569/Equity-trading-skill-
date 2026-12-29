import { useEffect, useState } from 'react';
import { strategyComparison } from './api';
import './StrategyComparison.css';
import OperationalAudit from './OperationalAudit';
import RiskAdjustedMatrix from './RiskAdjustedMatrix';
import type {
  ComparisonHorizon, ComparisonProfile, Snapshot, Position,
  HistoricalNetReview, StrategyComparisonReview,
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
      protection?.readiness === 'READY_OFF_SESSION' ||
      protection?.readiness === 'READY_OBSERVATION_ONLY';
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


function pct(value: number | null | undefined): string {
  return value == null || !Number.isFinite(value) ? '—' :
    value.toFixed(2) + '%';
}
function decimal(value: number | null | undefined, places=2): string {
  return value == null || !Number.isFinite(value) ? '—' :
    value.toFixed(places);
}
function validPrice(value: unknown): value is number {
  return typeof value === 'number' && Number.isFinite(value) && value > 0;
}

function CurrentMarketRegimes({data}: {data: Snapshot}) {
  const rows=HORIZONS.map(h=>{
    const research=h==='intraday' ? null :
      data.overnight?.[h]?.research ?? null;
    const dated=research?.as_of;
    const researchClock=dated ? Date.parse(dated) : NaN;
    const stale=!Number.isFinite(researchClock) ||
      researchClock > Date.now()+30_000 ||
      Date.now()-researchClock>36*60*60*1000;
    const state=(research && !stale &&
      research.regime?.state) || 'NOT_VERIFIED';
    return {
      horizon:h,
      benchmark:'NIFTY 500',
      state,
      source:research?.status || (
        h==='intraday' ? 'NO_SIGNED_INTRADAY_MACRO_REGIME_IN_OVERVIEW' :
          'NO_EOD_RESEARCH_REPORT'),
      asof:dated,
      coverage:research?.universe_coverage?.complete === true ?
        'Reported complete' : 'Unverified stock coverage',
    };
  });
  return <section className="card panel comparison-panel" aria-label="Latest strategy-specific Nifty 500 benchmark and regime">
    <div className="section-heading"><div>
      <span className="eyebrow">DEPLOYED PAPER STRATEGY RESEARCH</span>
      <h2>Latest market benchmark &amp; regime</h2>
    </div><span className="pill muted">Observed EOD data only</span></div>
    <div className="comparison-scroll"><table className="comparison-table">
      <thead><tr><th scope="col">Strategy</th><th scope="col">Benchmark</th>
        <th scope="col">Reported regime</th><th scope="col">Research state</th>
        <th scope="col">Data cutoff</th><th scope="col">Coverage</th></tr></thead>
      <tbody>{rows.map(r=><tr key={r.horizon}>
        <th scope="row">{TITLES[r.horizon]}</th>
        <td>{r.benchmark}</td><td>{statusLabel(r.state)}</td>
        <td>{statusLabel(r.source)}</td><td>{dateTime(r.asof)}</td>
        <td>{r.coverage}</td>
      </tr>)}</tbody></table></div>
    <p className="hint">The current research panel comes from existing paper-worker output. Missing intraday nightly macro evidence is not RISK-ON, and an old overnight market regime is not a current permission to BUY. The historical comparison below independently uses original signed source dates.</p>
  </section>;
}

function PositionRiskPanel({data}: {data: Snapshot}) {
  // Read the *actual current positions* in the authenticated paper overview.
  // Never substitute a hypothetical Gemini stop for a legacy position.
  const dated = Date.parse(data.as_of);
  const stale = !Number.isFinite(dated) ||
    Math.abs(Date.now()-dated)>20000;
  const rows=HORIZONS.flatMap(horizon=>{
    const positions: Position[] = horizon==='intraday' ? data.trading.positions :
      data.overnight?.[horizon]?.account?.accounting.open_positions ?? [];
    return positions.map(position=>{
      const quantity = position.quantity;
      const basis = position.average_cost_inr;
      const usable = Number.isInteger(quantity) && quantity>0 &&
        validPrice(basis);
      const normal = validPrice(position.initial_stop_inr) ?
        position.initial_stop_inr : validPrice(position.stop_inr) ?
        position.stop_inr : null;
      const emergency = validPrice(position.catastrophe_stop_inr) ?
        position.catastrophe_stop_inr : null;
      const sourceEntryFees = typeof position.entry_fees_inr==='number' &&
        Number.isFinite(position.entry_fees_inr) &&
        position.entry_fees_inr>=0 ? position.entry_fees_inr : null;
      const calculation=(stop:number|null)=>{
        if (!usable || stop===null) return null;
        return Math.max(0,basis-stop)*quantity + (sourceEntryFees ?? 0);
      };
      return {
        horizon,ticker:position.ticker,quantity,basis,
        normal, emergency, normalRisk:calculation(normal),
        emergencyRisk:calculation(emergency),
        feeIncluded:sourceEntryFees!==null,
        entryFees:sourceEntryFees,
        exitMode:position.exit_mode ?? 'Not recorded',
        strategyVersion:position.strategy_version ?? 'Original policy unverified',
        trailing:validPrice(position.trailing_stop_inr) ?
          position.trailing_stop_inr : null,
      };
    });
  });
  return <section className="card panel comparison-panel" aria-label="Per-holding nominal and catastrophe risk">
    <div className="section-heading"><div>
      <span className="eyebrow">ORIGINAL PAPER POSITION RECORDS</span>
      <h2>Nominal vs catastrophe risk by holding</h2>
    </div><span className={'comparison-flag ' + (stale ? 'caution' : '')}>
      {stale ? 'STALE SOURCE SNAPSHOT' : 'Saved source positions'}
    </span></div>
    <p className="hint">Estimated rupee exposure to each stored threshold = shares × (average cost − stop), floored at zero, plus remaining modeled entry fees when recorded. These are policy-threshold exposures, not guaranteed worst-case losses: gaps, liquidity, slippage, taxes and exit charges can increase loss. Missing or legacy-incompatible thresholds remain unknown, never zero.</p>
    {rows.length===0 ? <div className="comparison-empty">
      <strong>No open paper holdings in the last overview snapshot</strong>
      <p>Risk amounts appear only when existing paper account position records contain the original effective thresholds.</p>
    </div> :
    <div className="comparison-scroll"><table className="comparison-table" aria-label="Nominal and catastrophe risk by paper position">
      <thead><tr><th scope="col">Sleeve / holding</th>
        <th scope="col">Qty / average cost</th>
        <th scope="col">Nominal stop</th>
        <th scope="col">Nominal risk *</th>
        <th scope="col">Emergency stop</th>
        <th scope="col">Catastrophe risk *</th>
        <th scope="col">Effective exit policy</th></tr></thead>
      <tbody>{rows.map((row,index)=><tr key={row.horizon + row.ticker + index}>
        <th scope="row"><strong>{TITLES[row.horizon]}</strong>
          <small className="comparison-cell-detail">{row.ticker}</small></th>
        <td>{row.quantity} × {money(row.basis)}</td>
        <td>{money(row.normal)}</td>
        <td>{money(row.normalRisk)}</td>
        <td>{money(row.emergency)}</td>
        <td>{money(row.emergencyRisk)}
          <small className="comparison-cell-detail">Entry fees: {row.feeIncluded ?
            money(row.entryFees) : 'not recorded'}</small>
        </td>
        <td>{row.exitMode}
          <small className="comparison-cell-detail">Version: {row.strategyVersion}</small>
          <small className="comparison-cell-detail">Trailing threshold: {money(row.trailing)}</small>
        </td>
      </tr>)}</tbody>
    </table></div>}
    <p className="hint">* Risk figures are price-to-threshold exposure plus recorded remaining modeled entry fees (when available); they exclude future exit fees, uncertain tax treatment and potentially much larger gap/slippage losses. Thresholds are shown from each holding's original saved policy; an existing trailing stop may improve protection but does not rewrite nominal entry risk. Neither threshold guarantees fill execution.</p>
  </section>;
}

function HistoricalComparison({historical}: {historical: HistoricalNetReview | undefined}) {
  const view=historical?.by_horizon;
  return <section className="card panel comparison-panel" aria-label="Historical after-cost performance and Nifty 500 market regime">
    <div className="section-heading"><div>
      <span className="eyebrow">INDEPENDENT HISTORICAL SOURCE AUDIT</span>
      <h2>After-cost returns, benchmark &amp; market regime</h2>
    </div><span className="comparison-flag caution">
      {statusLabel(historical?.status ?? 'NO_HISTORICAL_STUDY')}
    </span></div>
    <p className="hint">This is a separate retrospective study, not the F11 live paper observation above. It requires original Nifty 500 history, dated tariffs, executable quotes, original decisions and cross-sleeve capital evidence. A modelled profit is never certified net outperformance.</p>
    {!view ? <div className="comparison-empty" role="status">
      <strong>No independently sourced historical comparison is configured</strong>
      <p>Supply the owner-private Point 7 result through <code>DAY_TRADER_GEMINI_HISTORICAL_NET_REPORT</code>. The dashboard will not synthesize returns, infer market regimes or promote marked-equity differences to profits.</p>
    </div> : <>
      <h3 className="comparison-subtitle">Pinned benchmark and regime by strategy</h3>
      <div className="comparison-scroll"><table className="comparison-table">
        <thead><tr><th scope="col">Sleeve</th><th scope="col">Profile</th>
          <th scope="col">Benchmark</th><th scope="col">Original regime</th>
          <th scope="col">Reason / source cutoff</th></tr></thead>
        <tbody>{HORIZONS.flatMap(h=>PROFILES.map(profile=>{
          const r=view[h].benchmark_and_regime[profile];
          return <tr key={h+profile}><th scope="row">{TITLES[h]}</th>
            <td className="comparison-capitalize">{profile}</td>
            <td>{r.benchmark}</td>
            <td>{statusLabel(r.state)}</td>
            <td>{statusLabel(r.reason)}
              <small className="comparison-cell-detail">{dateTime(r.as_of)}</small>
            </td></tr>;
        }))}</tbody>
      </table></div>
      <h3 className="comparison-subtitle">Locked OOS comparison (after modeled fees)</h3>
      <div className="comparison-scroll"><table className="comparison-table">
        <thead><tr><th scope="col">Strategy / fold</th>
          <th scope="col">Sessions</th><th scope="col">Baseline net</th>
          <th scope="col">Gemini net</th><th scope="col">Nifty 500 TRI</th>
          <th scope="col">Gemini − Baseline</th><th scope="col">Sharpe: B / G</th>
          <th scope="col">Drawdown: B / G</th><th scope="col">30-bps Gemini stress</th>
          <th scope="col">Adjusted excess-return CI lower</th>
          <th scope="col">Evidence</th></tr></thead>
        <tbody>{HORIZONS.flatMap(h=>Object.entries(view[h].periods).map(([fold,entry])=>
          <tr key={h+fold}><th scope="row">{TITLES[h]}
            <small className="comparison-cell-detail">{fold.replaceAll('_',' ')}</small></th>
            <td>{entry.base.session_count}</td>
            <td>{pct(entry.base.baseline_net_return_pct)}</td>
            <td>{pct(entry.base.gemini_net_return_pct)}</td>
            <td>{pct(entry.base.nifty500_tri_return_pct)}</td>
            <td>{pct(entry.base.gemini_minus_baseline_pct_points)}</td>
            <td>{decimal(entry.base.baseline_sharpe_0_cash_rate)} / {decimal(entry.base.gemini_sharpe_0_cash_rate)}</td>
            <td>{pct(entry.base.baseline_max_drawdown_pct)} / {pct(entry.base.gemini_max_drawdown_pct)}</td>
            <td>{pct(entry.stress30.gemini_net_return_pct)}</td>
            <td>{pct(entry.simultaneous_lower_daily_pct_points)} per day</td>
            <td><span className={'comparison-flag ' +
              (entry.full_window_source_coverage &&
               entry.statistical_reference_rule_passed ? '' : 'caution')}>
              {entry.full_window_source_coverage &&
               entry.statistical_reference_rule_passed ?
                'REFERENCE TEST MET · UNVERIFIED' : 'NOT ACCEPTED'}
            </span></td>
          </tr>))}</tbody>
      </table></div>
      <p className="hint">Every return is a separate virtual paper-sleeve calculation using contemporaneous available quotes, not an actual brokerage statement. The paired block-bootstrap lower bound adjusts for the six planned horizon/fold comparisons; a positive modelled bound is not proof of live profitability.</p>
      {historical?.uncertified_acceptance_blockers?.length ? <div className="comparison-note">
        <strong>Acceptance blocked by missing or failed independent evidence</strong>
        <span>{historical.uncertified_acceptance_blockers.slice(0,10).map(statusLabel).join(' · ')}</span>
      </div> : null}
    </>}
  </section>;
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
    <CurrentMarketRegimes data={data}/>
    <PositionRiskPanel data={data}/>
    <OperationalAudit data={data}/>
    {error && <div className="alert-box" role="alert">{error}. No performance figures are available.</div>}
    {loading && <p className="hint" role="status">Checking signed-in paper comparison evidence…</p>}
    {review && <><VersionMatrix review={review}/><EvidenceComparison review={review}/><HistoricalComparison historical={review.historical_net_and_regimes}/><RiskAdjustedMatrix historical={review.historical_net_and_regimes}/></>}
  </div>;
}
