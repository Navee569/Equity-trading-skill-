import type {
  ComparisonHorizon, HistoricalNetReview, RiskAdjustedMetrics,
} from './types';

const HORIZONS: ComparisonHorizon[]=['intraday','swing','positional'];
const LABELS: Record<ComparisonHorizon,string>={
  intraday:'Intraday',swing:'Swing',positional:'Positional',
};
function numeric(value: number|null|undefined, precision=2) {
  return value == null || !Number.isFinite(value) ? '—' :
    value.toFixed(precision);
}
function percent(value: number|null|undefined) {
  return value == null || !Number.isFinite(value) ? '—' :
    value.toFixed(2)+'%';
}
function money(value: number|null|undefined) {
  return value == null || !Number.isFinite(value) ? '—' :
    new Intl.NumberFormat('en-IN',{
      style:'currency',currency:'INR',maximumFractionDigits:2,
    }).format(value);
}

function RiskRow({horizon,period,stress,profile,risk}: {
  horizon:ComparisonHorizon;
  period:string;
  stress:string;
  profile:string;
  risk:RiskAdjustedMetrics;
}) {
  return <tr>
    <th scope="row">{LABELS[horizon]}
      <small className="comparison-cell-detail">{period.replaceAll('_',' ')} · {stress} bps/side</small>
    </th>
    <td className="comparison-capitalize">{profile}</td>
    <td>{risk.sessions}</td>
    <td>{percent(risk.annualized_net_return_pct)}</td>
    <td>{percent(risk.annualized_volatility_pct)}</td>
    <td>{numeric(risk.sharpe_zero_cash_rate)}</td>
    <td>{numeric(risk.sortino_zero_cash_rate)}</td>
    <td>{numeric(risk.calmar_zero_cash_rate)}</td>
    <td>{percent(risk.max_drawdown_pct)}</td>
    <td>{percent(risk.worst_5pct_session_cvar_pct)}</td>
    <td>{numeric(risk.information_ratio_vs_nifty500_tri)}</td>
    <td>{numeric(risk.beta_to_nifty500_tri)}</td>
    <td>{percent(risk.annualized_regression_alpha_zero_cash_rate_pct)}</td>
    <td>{percent(risk.mean_exposure_pct)}</td>
    <td>{money(risk.modelled_fees_in_fold_inr)}</td>
    <td>{money(risk.gross_turnover_in_fold_inr)}</td>
    <td>{risk.completed_flat_to_flat_cycles_in_fold??'—'}</td>
  </tr>;
}

export default function RiskAdjustedMatrix({historical}: {
  historical:HistoricalNetReview|undefined;
}) {
  const byHorizon=historical?.by_horizon;
  const rows=byHorizon ? HORIZONS.flatMap(horizon=>
    Object.entries(byHorizon[horizon].periods).flatMap(([period,fold])=>
      (['0','30'] as const).map(stress=>({
        horizon,period,stress,
        risk:stress==='0'?fold.risk_adjusted:fold.risk_adjusted_30bps,
      })))) : [];
  const available=rows.some(row=>row.risk!==null && row.risk!==undefined);
  return <section className="card panel comparison-panel"
    aria-label="Baseline versus Gemini independent risk adjusted performance comparison">
    <div className="section-heading"><div>
      <span className="eyebrow">POINT 13 · SAME-SESSION VIRTUAL PAPER ACCOUNTS</span>
      <h2>Baseline vs Gemini: risk-adjusted performance</h2>
    </div><span className="comparison-flag caution">UNCERTIFIED HISTORICAL STUDY</span></div>
    <p className="hint">For each out-of-sample fold, baseline and Gemini are priced on identical session dates with the same source, modeled brokerage schedule and per-side slippage stress. Statistics use the fold's actual preceding account mark and original daily fees; missing original TRI days suppress benchmark-relative alpha, beta and information ratio.</p>
    {!available ? <div className="comparison-empty" role="status">
      <strong>Missing original risk-adjusted study output</strong>
      <p>Regenerate the source-linked Point 7 historical research and its compact after-cost report. This page will not manufacture Sharpe, Sortino, drawdown, tail risk or relative performance from a single marked-equity observation.</p>
    </div> :
    <div className="comparison-scroll"><table className="comparison-table comparison-risk-adjusted-table">
      <thead><tr><th scope="col">Strategy / OOS fold</th>
        <th scope="col">Profile</th><th scope="col">Sessions</th>
        <th scope="col">Annual net return</th><th scope="col">Annual vol.</th>
        <th scope="col">Sharpe *</th><th scope="col">Sortino *</th>
        <th scope="col">Calmar *</th><th scope="col">Max DD</th>
        <th scope="col">Worst 5% session CVaR</th><th scope="col">Information ratio vs TRI</th>
        <th scope="col">Beta vs TRI</th><th scope="col">Annualized regression alpha *</th>
        <th scope="col">Mean exposure</th><th scope="col">Modeled fees</th>
        <th scope="col">Turnover</th><th scope="col">Completed position cycles</th></tr></thead>
      <tbody>{rows.flatMap(({horizon,period,stress,risk})=>{
        if (!risk) return [];
        return [
          <RiskRow key={horizon+period+stress+'baseline'} horizon={horizon}
            period={period} stress={stress} profile="baseline"
            risk={risk.baseline}/>,
          <RiskRow key={horizon+period+stress+'gemini'} horizon={horizon}
            period={period} stress={stress} profile="gemini"
            risk={risk.gemini}/>,
        ];
      })}</tbody>
    </table></div>}
    {available && <div className="comparison-risk-grid">
      {rows.filter(row=>row.risk).map(({horizon,period,stress,risk})=>
        <article className="comparison-risk-item" key={horizon+period+stress}>
          <span>{LABELS[horizon]} · {period.replaceAll('_',' ')} · {stress} bps</span>
          <strong>Gemini − Baseline</strong>
          <small>Sharpe {numeric(risk!.gemini_minus_baseline.sharpe_zero_cash_rate)} ·
            {' '}Sortino {numeric(risk!.gemini_minus_baseline.sortino_zero_cash_rate)} ·
            {' '}Drawdown {percent(risk!.gemini_minus_baseline.max_drawdown_pct)}</small>
          <small>Paired TRI returns: {risk!.shared_nifty500_tri_sessions ?
            'Observed in source' : 'Source unverified'}</small>
        </article>)}
    </div>}
    <p className="hint">* Sharpe and Sortino use an explicitly assumed zero cash rate; Calmar and regression alpha are descriptive research statistics, not independent performance certification. Undefined denominators or insufficient sessions display as “—”, never infinity. Zero or positive backtested drawdowns cannot establish future loss limits. INR fee figures are original **modeled** scenario charges, not authenticated Upstox contract-note deductions.</p>
    <p className="hint">The signed-source, original BUY/SELL, cross-sleeve capital, historical fee-note, issuer-authenticity and holdout preregistration acceptance gates must all pass separately. Neither this matrix nor the forward-paper F11 equity differences approves live capital.</p>
  </section>;
}
