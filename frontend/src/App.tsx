import { statusTone as tone } from './statusTone';
import { useEffect, useRef, useState } from 'react';
import type { FormEvent } from 'react';
import { credentialStatus, overview, pushPublicKey, pushStatus, registerPush, removeCredential,
  saveCredential, saveSettings, setEntryHalt, streamSnapshots, unregisterPush,
  aiKeyStatus, saveAIKey, removeAIKey, aiModels, testAIModel,
  startPaperPortfolio, archivedPaperPortfolio, changeDashboardKey, dashboardKeyStatus } from './api';
import type { CredentialState, AIKeyStatus, AIModel, AIProviderName } from './api';
import type { AIConfig, Candidate, Decision, MarketConfig, NotificationConfig, PaperConfig, Position, Snapshot } from './types';
import OvernightDesk from './OvernightDesk';
import OvernightSettings from './OvernightSettings';
import StrategySettings, { strategyLabel } from './StrategySettings';
import NextNseSession from './NextNseSession';
import DailyPulseChart from './DailyPulseChart';
import StrategyComparison from './StrategyComparison';

declare const __APP_VERSION__: string;
declare const __BUILD_TIME__: string;

type Tab = 'dashboard' | 'debate' | 'trading' | 'swing' | 'positional' | 'comparison' | 'settings';
const tabs: { id: Tab; label: string; icon: string }[] = [
  { id: 'dashboard', label: 'Dashboard', icon: '◫' },
  { id: 'debate', label: 'AI Studio', icon: '✦' },
  { id: 'trading', label: 'Trading', icon: '▣' },
  { id: 'swing', label: 'Swing', icon: '↗' },
  { id: 'positional', label: 'Positional', icon: '◈' },
  { id: 'comparison', label: 'Compare', icon: '≋' },
  { id: 'settings', label: 'Settings', icon: '⚙' },
];

const inr = (value: number | null | undefined, digits = 2) => value == null || !Number.isFinite(value)
  ? '—' : new Intl.NumberFormat('en-IN', { style: 'currency', currency: 'INR', minimumFractionDigits: digits, maximumFractionDigits: digits }).format(value);
const num = (value: number | null | undefined) => value == null || !Number.isFinite(value)
  ? '—' : new Intl.NumberFormat('en-IN').format(value);
const when = (value?: string | null) => {
  if (!value) return 'Not yet';
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? 'Unknown time' : new Intl.DateTimeFormat('en-IN', {
    dateStyle: 'medium', timeStyle: 'short', timeZone: 'Asia/Kolkata',
  }).format(date);
};
const signed = (value: number | null | undefined) => value == null ? '—' : `${value > 0 ? '+' : ''}${inr(value)}`;


function Pill({ value, label }: { value?: string | null; label?: string }) {
  return <span className={`pill ${tone(value)}`}>{label || value || 'Unknown'}</span>;
}

function Empty({ title, text }: { title: string; text: string }) {
  return <div className="empty"><span className="empty-symbol">◇</span><strong>{title}</strong><p>{text}</p></div>;
}

function Metric({ label, value, note, accent }: { label: string; value: string; note: string; accent?: string }) {
  return <div className={`metric ${accent || ''}`}><span>{label}</span><strong>{value}</strong><small>{note}</small></div>;
}

function LivePnLStrip({ data, compact = false }: { data: Snapshot; compact?: boolean }) {
  const strategies = [
    { id: 'intraday', label: 'Intraday', accent: 'cyan', icon: '⌁' },
    { id: 'swing', label: 'Swing', accent: 'mint', icon: '↗' },
    { id: 'positional', label: 'Positional', accent: 'violet', icon: '◈' }
  ] as const;
  return <section className={`live-pnl-strip ${compact ? 'compact' : ''}`}
    aria-label="Fresh live mark to market profit and loss across three paper strategies">
    <div className="live-pnl-title"><div><span className="eyebrow">READ-ONLY PAPER MARKS</span>
      <h2>Paper P&amp;L <span>· 3 strategies</span></h2></div>
      <span className="live-pnl-indicator">● BOOKED LEDGER + FRESH MARKS</span></div>
    <div className="live-pnl-grid">
      {strategies.map(({id,label,accent,icon})=>{
        const mark=data.live_pnl?.[id];
        const marked=mark?.status === 'FRESH_INDICATIVE_MARK' ||
          mark?.status === 'NO_OPEN_POSITIONS';
        const totalPnl = marked && mark?.realized_inr != null && mark.unrealized_inr != null
          ? mark.realized_inr + mark.unrealized_inr : null;
        const noBookedProfit = mark?.status === 'NO_OPEN_POSITIONS' && totalPnl === 0;
        return <article className={`live-pnl-tile ${accent}`} key={id}>
          <div className="live-pnl-tile-top"><span className="live-pnl-symbol" aria-hidden="true">{icon}</span>
            <span>{label}</span><span className={`live-pnl-dot ${marked ? 'ready' : ''}`}>●</span></div>
          <div className="live-pnl-amount" title="Booked realized P&L plus fresh indicative unrealized P&L; not executable proceeds">
            {signed(totalPnl)}</div>
          <div className="live-pnl-caption">{noBookedProfit ? 'No paper profit booked' :
            marked ? 'Total P&L · realized + indicative unrealized' :
            'Total P&L unavailable without a fresh mark'}</div>
          <div className="live-pnl-row"><span>Realized</span>
            <strong>{signed(mark?.realized_inr)}</strong></div>
          <div className="live-pnl-row"><span>Marked equity</span>
            <strong>{marked ? inr(mark?.marked_equity_inr) : '—'}</strong></div>
          <div className="live-pnl-row"><span>Fresh coverage</span>
            <strong>{mark ? `${mark.positions_with_fresh_quotes} / ${mark.positions_total}` : '—'}</strong></div>
          <div className="live-pnl-state">{mark?.status.replaceAll('_',' ') || 'UNAVAILABLE'}</div>
        </article>;
      })}
    </div>
    <p className="live-pnl-disclaimer">Realized P&amp;L comes from saved paper fills. Unrealized P&amp;L updates only with fresh verified Full-depth broker quotes.
      Missing or stale quotes leave total P&amp;L unavailable for open positions. Indicative marks are NOT guaranteed SELL prices
      and exclude potential future exit charges. Existing paper ledgers remain authoritative.</p>
  </section>;
}

function SectionTitle({ eyebrow, title, right }: { eyebrow: string; title: string; right?: string }) {
  return <div className="section-heading"><div><span className="eyebrow">{eyebrow}</span><h2>{title}</h2></div>{right && <span className="section-right">{right}</span>}</div>;
}

const qualityReasons: Record<string, string> = {
  ILLIQUID: 'Turnover below the minimum',
  VOLATILITY_OUTSIDE_LIMIT: 'Day range outside the allowed band',
  SPREAD_UNVERIFIED: 'Bid and ask spread unavailable',
  SPREAD_TOO_WIDE: 'Bid and ask spread too wide',
  ONE_MINUTE_STALE: 'One-minute candle is stale',
  QUOTE_BAR_DIVERGENCE: 'Quote differs too much from the last candle',
  ONE_MINUTE_BELOW_BREAKOUT: 'One-minute close fell below the breakout level',
  VERIFIED_FEED_OR_CALCULATION_FAILED: 'Verified broker data is unavailable',
  TRIGGER_OLDER_THAN_MAX_AGE: 'The first breakout is older than the allowed five minutes',
  UPSTOX_INVALID_DATA: 'Upstox candles or market status failed validation',
  UPSTOX_AUTH: 'Upstox rejected the data token',
  UPSTOX_OUTAGE: 'Upstox data request failed',
  UPSTOX_RATE_LIMIT: 'Upstox data request was rate limited',
  UPSTOX_COOLDOWN: 'Upstox is temporarily cooling down after a failure',
  UPSTOX_EXPIRED: 'Upstox data token has expired',
  FYERS_NOT_CONFIGURED: 'FYERS fallback is not configured',
  FYERS_NOT_CONFIGURED_OR_INELIGIBLE: 'FYERS fallback is unavailable',
};

function paperWaitReason(data: Snapshot, ticker: string): string | null {
  const last = data.trading.last_cycle;
  const cycleAt = typeof last?.at === 'string' ? Date.parse(last.at) : NaN;
  const currentAt = Date.parse(data.as_of);
  if (!Number.isFinite(cycleAt) || !Number.isFinite(currentAt) || currentAt - cycleAt > 120_000) return null;
  const waits = last?.entry_wait;
  if (!Array.isArray(waits)) return null;
  const match = waits.find((item: unknown) => item && typeof item === 'object' &&
    (item as { ticker?: unknown }).ticker === ticker);
  return match && typeof match.reason === 'string' ? match.reason : null;
}

function CandidateRow({ row, decision, data }: { row: Candidate; decision?: Decision; data: Snapshot }) {
  const metrics = row.metrics || {};
  const checkedAt = row.last_verified_at ? Date.parse(row.last_verified_at) : NaN;
  const currentAt = Date.parse(data.as_of);
  const stale = Number.isFinite(checkedAt) && Number.isFinite(currentAt) &&
    currentAt - checkedAt > 120_000;
  const directPaper = data.settings.paper?.ai_debate_enabled === false;
  const signalRecorded = row.status === 'AWAITING_AI_REVIEW' || row.status === 'SIGNAL_ALREADY_RECORDED';
  const triggerAt = row.trigger_at ? Date.parse(row.trigger_at) : NaN;
  const signalExpired = Number.isFinite(triggerAt) && Number.isFinite(currentAt) &&
    currentAt >= triggerAt + 300_000;
  const paperWait = directPaper && signalRecorded ? paperWaitReason(data, row.ticker) : null;
  const status = directPaper && signalRecorded
    ? signalExpired ? 'SIGNAL_EXPIRED' : 'PAPER_CHECK_PENDING'
    : stale && row.status === 'QUALITY_BLOCKED' ? 'STALE' : decision?.outcome || row.status;
  const statusLabel = directPaper && signalRecorded
    ? signalExpired ? 'Signal expired' : 'Paper checks pending'
    : stale && row.status === 'QUALITY_BLOCKED' ? 'Past quality block' : undefined;
  return <article className="candidate-row">
    <div className="candidate-main"><div className="ticker-icon">{row.ticker.slice(0, 2)}</div><div>
      <strong>{row.ticker.replace('.NS', '')}</strong><small>NSE cash equity · {row.setup || 'Opening range'}</small>
    </div></div>
    <div className="candidate-facts"><span><b>{inr(metrics.vwap)}</b><small>VWAP</small></span>
      <span><b>{num(metrics.day_volume)}</b><small>Volume</small></span>
      <span><b>{metrics.spread_pct == null ? '—' : `${metrics.spread_pct.toFixed(2)}%`}</b><small>Spread</small></span></div>
    <div className="candidate-end"><Pill value={status} label={statusLabel} />
      <small>{row.last_verified_at ? `Checked ${when(row.last_verified_at)}${stale ? ' · stale' : ''}` : 'Not live verified'}</small></div>
    {directPaper && signalRecorded && <small className="quality-reason">AI Debate is off. {signalExpired
      ? 'This scanner signal is too old for a new paper entry.'
      : 'The scanner sent this signal directly to paper checks.'}{paperWait ? ` Latest paper check: ${paperWait}.` : ''}</small>}
    {!!row.checks?.length && <small className="quality-reason">Why: {row.checks.map((reason) => qualityReasons[reason] || reason.replaceAll('_', ' ')).join(' · ')}</small>}
    {!!row.feed_details?.length && <small className="quality-reason">Broker detail: {row.feed_details.join(' · ')}</small>}
    {row.status === 'MONITORING' && row.five_minute_status === 'WAIT' && <small className="quality-reason">Waiting for a completed five-minute close above {inr(row.breakout_level)}. Latest close {inr(row.five_minute_last_close)}{row.distance_pct == null ? '' : ` (${row.distance_pct.toFixed(2)}% from the level)`}.</small>}
    {row.status === 'EXPIRED_TRIGGER' && row.trigger_at && <small className="quality-reason">First breakout {when(row.trigger_at)}. It was too old when detailed verification completed.</small>}
  </article>;
}

function StreamLatencyPanel({ data }: { data: Snapshot }) {
  const info = data.providers.stream_latency;
  const rotation = data.providers.full_rotation;
  const nseSource = data.providers.nifty500_source;
  // Official NSE verification is independent of whether streaming is live.
  // An idle worker is observable, while stale/missing heartbeat is not healthy.
  const verifiedUniverseCount = nseSource?.last_success_at ? nseSource.count : undefined;
  // The NSE research master and the live NIFTY 500 subscription are distinct;
  // never imply that the larger research master is simultaneously streaming.
  const offSession = data.market.status !== 'OPEN';
  const rotationHealth = rotation?.status ?? 'WORKER_HEARTBEAT_MISSING';
  const telemetryHealth = offSession && rotation?.status === 'MARKET_CLOSED'
    ? 'NO_LIVE_MEASUREMENTS_OFF_SESSION' : info?.status ?? 'UNAVAILABLE';
  const live = info?.status === 'OBSERVING' && rotation?.status === 'CONNECTED';
  const metrics = info?.metrics;
  const value = (v?: number | null) => live && v != null && Number.isFinite(v)
    ? `${v.toFixed(1)} ms` : '—';
  const fields: { title: string; key: 'trade_to_callback_ms' | 'mode_command_ms' |
    'switch_to_first_full_quote_ms'; description: string }[] = [
      { title: 'Trade timestamp → feed callback', key: 'trade_to_callback_ms',
        description: 'Includes broker/network/clock skew; not pure RTT' },
      { title: 'Subscription commands', key: 'mode_command_ms',
        description: 'SDK subscription-command duration only; not provider acceptance' },
      { title: 'Subscribe → first usable depth quote', key: 'switch_to_first_full_quote_ms',
        description: 'Per-stock first quote only; not all stocks acknowledged' }
    ];
  return <section className="card panel" aria-label="Upstox NIFTY 500 Full-mode feed and latency">
    <SectionTitle eyebrow="UPSTOX • NIFTY 500 • FULL MODE" title="Live feed and latency"
      right={`Last subscription: ${when(rotation?.last_switch_at)}`} />
    <div className="metric-grid compact">
      <Metric label="Official NIFTY 500 members" value={num(verifiedUniverseCount)}
        note={nseSource?.status === 'CURRENT' ? 'Verified official NIFTY 500 index constituents'
          : verifiedUniverseCount != null ? 'Previously verified NIFTY 500; fresh membership not confirmed'
          : 'Awaiting successful official NIFTY 500 refresh'} />
      <Metric label="NIFTY 500 Full subscription" value={rotation ? `${num(rotation.page)} / ${num(rotation.pages)}` : '—'}
        note={rotation ? `${num(rotation.fresh_within_10s)} / ${num(rotation.requested)} quotes fresh within 10 seconds; ${num(rotation.observed)} seen since subscription` : 'Awaiting stream'} />
      <Metric label="FIFO protected holdings" value={offSession ? '—' : num(rotation?.protected)}
        note={offSession ? 'No current live depth; existing holdings remain in their paper ledgers'
          : rotation ? `${num(rotation.protected_live_depth)} with fresh Full depth; subscribed is not the same as receiving` : 'Awaiting live broker'}
        accent="teal" />
      <Metric label="Protected overflow" value={num(rotation?.protected_overflow)}
        note="Excess holdings cannot be continuously protected; an entry requires valid protection evidence"
        accent={rotation?.protected_overflow ? 'rose' : undefined} />
    </div>
    <div className="health-grid">
      <div><span>Intraday ticks pre-screened</span>
        <strong>{num(rotation?.screen?.events_checked)}</strong></div>
      <div><span>Distinct NIFTY 500 stocks pre-screened today</span>
        <strong>{num(rotation?.screen?.unique_tickers_checked)}</strong></div>
      <div><span>Preliminary price-movement hints</span>
        <strong>{num(rotation?.screen?.preliminary_price_hints)}</strong></div>
      <div><span>Signal verification</span>
        <strong>Completed-candle scanner required</strong></div>
    </div>
    <div className="latency-grid">
      {fields.map((field) => {
        const reading = metrics?.[field.key];
        return <div className="latency-card" key={field.key}>
          <span className="latency-title">{field.title}</span>
          <strong>{value(reading?.p50_ms)}</strong>
          <div className="latency-percentiles">
            <span>Median <b>{value(reading?.p50_ms)}</b></span>
            <span>Latest stock <b>{value(reading?.last_ms)}</b></span>
            <span>P95 <b>{value(reading?.p95_ms)}</b></span>
            <span>P99 <b>{value(reading?.p99_ms)}</b></span>
          </div>
          <small>{field.description}</small>
          <small>{live ? reading?.samples ?? 0 : 0} recent measured samples</small>
        </div>;
      })}
    </div>
    <div className="health-grid">
      <div><span>NIFTY 500 source</span>
        <Pill value={nseSource?.status || 'NOT_VERIFIED'} /></div>
      <div><span>Latest official refresh</span>
        <strong>{when(nseSource?.last_success_at)}</strong></div>
      <div><span>NIFTY 500 feed health</span><Pill value={rotationHealth} /></div>
      <div><span>Measured telemetry</span><Pill value={telemetryHealth} /></div>
      <div><span>Unused Full capacity</span><strong>{offSession && rotation?.status === 'MARKET_CLOSED' ? 'Idle' : num(rotation?.rotating_capacity)}</strong></div>
      <div><span>Awaiting initial Full quotes</span><strong>{live ? num(info?.pending_full) : '—'}</strong></div>
    </div>
    {rotation?.status === 'CONNECTED' && <div className="quality-reason">
      All {num(rotation.requested)} stocks remain subscribed. {num(Math.max(0, rotation.requested - rotation.fresh_within_10s))} currently lack a quote younger than 10 seconds; their instant price hints and new intraday paper entries wait for an update. Separately, the completed-candle scanner has selected {num(Number(data.scanner.coverage.securities_scanned))} of {num(rotation.universe)} stocks for broad checks today.
    </div>}
    {rotation && rotation.protected > rotation.protected_live_depth &&
      data.market.status === 'OPEN' ? <div className="alert-box" role="alert">
      Only {num(rotation.protected_live_depth)} of {num(rotation.protected)} protected
      stocks currently have fresh verified executable depth. Streaming may be
      connected while individual securities are temporarily not receiving trades.
    </div> : null}
    {(rotation?.unprotected_outside_index ?? 0) > 0 ? <div className="alert-box" role="alert">
      {num(rotation?.unprotected_outside_index)} existing paper holdings or pending exits
      are outside NIFTY 500 and do NOT have coverage from this Full-mode socket.
      Independent protective checks require fresh verified broker data. Do not
      assume continuous protection for these positions.</div> : null}
    {rotation?.protected_overflow ? <div className="alert-box" role="alert">
      {num(rotation.protected_overflow)} open stocks cannot occupy the 1,000 FIFO protected slots.
      Protection coverage is degraded; do not open new positions without verified protection.</div> : null}
    <p className="hint">Only the verified official NIFTY 500 constituents are subscribed
      over one Upstox Full-mode feed, without whole-NSE page rotation. All Intraday, Swing and Positional selection uses the same official index membership.
      Index members can change after a verified daily refresh. Holdings outside the index
      are not subscribed by this feed; protective monitoring must independently verify data.
      No latency values are invented when markets are closed, timestamps are stale,
      or the stream has not produced observations.</p>
  </section>;
}

function Dashboard({ data, onNavigate, token }: { data: Snapshot; onNavigate: (tab: Tab) => void; token: string }) {
  const latestDecisions = new Map(data.committee.decisions.map((item) => [item.ticker, item]));
  const rotation = data.providers.full_rotation;
  const overnight = data.settings.overnight;
  const active = data.market.status === 'OPEN';
  const progress = rotation?.requested
    ? Math.max(0, Math.min(100, rotation.observed / rotation.requested * 100)) : 0;
  return <>
    <NextNseSession token={token} />
    <section className="hero card command-hero" aria-label="Paper trading command center">
      <div className="command-hero-copy">
        <div className="command-kicker"><span className="command-beacon" aria-hidden="true" />
          MARKET INTELLIGENCE <span className="command-separator">/</span> PAPER SIMULATION</div>
        <h1>Every signal.<span> One clear view.</span></h1>
        <p>One focused paper-trading desk for NSE data, risk-controlled positions,
          overnight research and your next verified market session.</p>
        <div className="hero-tags">
          <Pill value={data.market.status} label={`NSE ${data.market.status}`} />
          <span className="hero-tag">NIFTY 500 · one Full feed</span>
          <span className="hero-tag">AI {data.settings.paper?.ai_debate_enabled === false ? 'OFF' : 'ON'}</span>
          <span className="hero-tag">PAPER ONLY</span>
          {data.entry_control.halted && <Pill value="BLOCKED" label="Entry halt active" />}
        </div>
        <div className="command-actions">
          <button className="command-primary" onClick={() => onNavigate('swing')}>Swing desk <span aria-hidden="true">↗</span></button>
          <button className="command-secondary" onClick={() => onNavigate('trading')}>Paper positions <span aria-hidden="true">→</span></button>
        </div>
      </div>
      <div className="command-telemetry" aria-label="Full mode market data coverage">
        <div className="command-telemetry-top"><span>NIFTY 500 FEED / LIVE COVERAGE</span>
          <span className={active ? 'command-status online' : 'command-status'}>
              {active ? 'SESSION ACTIVE' : data.market.status === 'UNVERIFIED'
                ? 'SESSION UNVERIFIED' : 'MARKET CLOSED'}</span></div>
        <strong>{num(rotation?.universe)}</strong>
        <small>Official index constituents in the loaded stream</small>
        <div className="command-progress-heading"><span>NIFTY 500 Full quote observations</span>
          <span>{num(rotation?.observed)} / {num(rotation?.requested)} observed</span></div>
        <div className="command-progress" role="progressbar" aria-valuemin={0} aria-valuemax={100}
          aria-valuenow={progress} aria-label="NIFTY 500 Full-mode quote coverage">
          <span style={{width: `${progress}%`}} /></div>
        <div className="command-telemetry-bottom">
          <span><b>{rotation ? `${rotation.page} / ${rotation.pages}` : '—'}</b> Subscription page</span>
          <span><b>{num(rotation?.protected)}</b> FIFO protected</span>
        </div>
        <small className="command-telemetry-note">{rotation?.status || 'Awaiting live socket'} ·
          Live coverage is unavailable while the market is closed.</small>
      </div>
    </section>
    <LivePnLStrip data={data} />
    <section className="strategy-lanes" aria-label="Trading strategy workspaces">
      <button className="strategy-lane intraday" onClick={() => onNavigate('trading')}>
        <span className="strategy-lane-icon">⌁</span><span className="strategy-lane-body">
          <small>01 / MARKET SESSION</small><strong>Intraday</strong>
          <em>{data.settings.strategies?.intraday.enabled === false ? 'New BUYs disabled · exits continue' : data.settings.strategies ? strategyLabel(data.settings.strategies.intraday.strategy_version) : 'Paper intraday research'}</em>
        </span><span className="strategy-arrow" aria-hidden="true">↗</span>
      </button>
      <button className="strategy-lane swing" onClick={() => onNavigate('swing')}>
        <span className="strategy-lane-icon">↗</span><span className="strategy-lane-body">
          <small>02 / MULTI-DAY</small><strong>Swing</strong>
          <em>{overnight?.swing.enabled && overnight.automation_enabled ? strategyLabel(data.settings.strategies?.swing.strategy_version) : 'Research paused · exits continue'}</em>
        </span><span className="strategy-arrow" aria-hidden="true">↗</span>
      </button>
      <button className="strategy-lane positional" onClick={() => onNavigate('positional')}>
        <span className="strategy-lane-icon">◈</span><span className="strategy-lane-body">
          <small>03 / LONGER HORIZON</small><strong>Positional</strong>
          <em>{overnight?.positional.enabled && overnight.automation_enabled ? strategyLabel(data.settings.strategies?.positional.strategy_version) : 'Research paused · exits continue'}</em>
        </span><span className="strategy-arrow" aria-hidden="true">↗</span>
      </button>
    </section>
    <div className="metric-grid">
      <Metric label="Portfolio value" value={inr(data.summary.portfolio_value_inr)}
        note={data.summary.ledger_started ? (data.summary.portfolio_value_inr == null ? 'Fresh quote needed' : 'Marked paper account') : 'Paper ledger not started'} accent="teal" />
      <Metric label="Today’s realized P&L" value={signed(data.summary.today_realized_pnl_inr)} note="Closed paper trades today" accent={data.summary.today_realized_pnl_inr < 0 ? 'rose' : 'teal'} />
      <Metric label="Total realized P&L" value={signed(data.summary.total_realized_pnl_inr)} note="After modeled costs" />
      <Metric label="Open positions" value={num(data.summary.open_positions)} note={`${data.trading.balance?.reserved_inr != null ? inr(data.trading.balance.reserved_inr) : '—'} reserved`} />
    </div>
    <div className="two-col">
      <section className="card panel"><SectionTitle eyebrow="SYSTEM PULSE" title="What’s running" right={when(data.as_of)} />
        <div className="health-grid"><div><span>Background signal screening</span><Pill value={data.health.scanner} /></div>
          <div><span>Event controller</span><Pill value={data.health.orchestrator} /></div>
          <div><span>AI committee</span>{data.settings.paper?.ai_debate_enabled === false ?
              <Pill value="DISABLED" label="OFF · NO MODEL CALLS" /> :
              <Pill value={data.health.committee} />}</div>
          <div><span>Paper monitor</span><Pill value={data.health.paper} /></div>
          <div><span>Market socket</span><Pill value={data.providers.stream_status}
            label={data.providers.stream_status === 'CONNECTED'
              ? `${data.providers.stream_provider} · ${data.providers.stream_quotes} quotes`
              : data.providers.stream_status} /></div>
          <div><span>Active data source</span><strong>{data.providers.active || 'No live source'}</strong></div></div>
        {data.health.paper === 'STALE' && <div className="alert-box">Paper monitor stopped updating after {when(typeof data.trading.last_cycle?.at === 'string' ? data.trading.last_cycle.at : null)}. No automatic simulated buy can happen until its worker is running again.</div>}
        {data.entry_control.halted && <div className="alert-box">New paper buys are stopped. Existing positions still receive protective exit checks.</div>}
        {data.settings.notifications?.show_feed_warnings !== false && data.health.errors.length > 0 &&
          <div className="alert-box">{data.health.errors.join(' · ')}</div>}
      </section>
      <section className="card panel"><SectionTitle eyebrow="PAPER PERFORMANCE" title="Daily Pulse · Equity & Realized P&L" right="Historical paper ledger" />
        <DailyPulseChart daily={data.trading.daily} />
      </section>
    </div>
    <section className="card panel comparison-home-card" aria-label="Paper strategy comparison and audit readiness">
      <div className="section-heading"><div><span className="eyebrow">PAPER STRATEGY AUDIT</span>
        <h2>Version, risk &amp; comparison</h2></div><span className="pill muted">Read-only</span></div>
      <p className="hint">Compare baseline and Gemini strategy identities, inspect protective-monitor risk, and review real six-account paper observation milestones. Performance remains unverified until independent source and execution QA.</p>
      <button type="button" className="button comparison-home-open" onClick={() => onNavigate('comparison')}>
        View strategy comparison and risk evidence</button>
    </section>
    <StreamLatencyPanel data={data} />
    <section className="card panel"><SectionTitle eyebrow="MARKET WATCH" title="Latest candidates" right={`${data.scanner.coverage.candidate_pool ?? data.scanner.candidates.length} in pool`} />
      {data.scanner.candidates.length ? data.scanner.candidates.slice(0, 4).map((row) =>
        <CandidateRow key={row.ticker} row={row} data={data} decision={data.settings.paper?.ai_debate_enabled === false ? undefined : latestDecisions.get(row.ticker)} />) :
        <Empty title="Awaiting broker-verified candidates" text="Candidates appear only after completed-candle and risk checks during a verified NSE cash session. Full-mode snapshots alone cannot authorize a paper buy." />}
    </section>
  </>;
}

function Debate({ data }: { data: Snapshot }) {
  const usage = data.committee.usage as { calls?: number; tokens?: number; reported_tokens?: number;
    estimated_tokens?: number; by_agent?: Record<string, { calls: number; tokens: number;
      successes: number; failures: number; rate_limits: number; rolling_hour_calls?: number;
      last_success_at?: string | null; last_success_model?: string }>;
    by_provider?: Record<string, { calls: number; tokens: number; successes: number;
      failures: number; rate_limits: number; rolling_hour_calls?: number;
      quota_remaining?: number | null; quota_source_header?: string }> };
  return <>
    <SectionTitle eyebrow="AI COMMITTEE" title="Evidence, arguments, decision" right={data.settings.paper?.ai_debate_enabled === false ? 'Paused' : `${data.committee.analyst_count} analyst${data.committee.analyst_count === 1 ? '' : 's'} + AI4`} />
    {data.settings.paper?.ai_debate_enabled === false && <div className="alert-box">AI Debate is off. The committee makes no new model requests. Usage totals below include requests made earlier today, before it was turned off. Verified scanner signals can still pass replay, fresh-data, and risk checks for paper buys.</div>}
    <div className="agent-grid">{data.committee.agents.map((agent) => <div className="agent-card card" key={agent.id}>
      <div className="agent-top"><span className="agent-number">{agent.id}</span><Pill value={data.settings.paper?.ai_debate_enabled === false ? 'DISABLED' : agent.enabled ? 'RUNNING' : 'DISABLED'} label={data.settings.paper?.ai_debate_enabled === false ? 'Paused' : agent.enabled ? 'Enabled' : 'Off'} /></div>
      <strong>{agent.role.replaceAll('_', ' ')}</strong><small>{agent.provider} · {agent.model || 'Default model'}</small>
    </div>)}</div>
    <section className="card panel"><SectionTitle eyebrow="AI USAGE TODAY" title="Requests and tokens" />
      <p>{usage.calls || 0} requests · {usage.tokens || 0} tokens · {usage.reported_tokens || 0} reported · {usage.estimated_tokens || 0} estimated. Provider quota: Unknown.</p>
      <div className="provider-grid">{['AI1', 'AI2', 'AI3', 'AI4'].map((id) => { const row = usage.by_agent?.[id];
        return <div key={id}><strong>{id}</strong><small>{row?.calls || 0} calls · {row?.rolling_hour_calls || 0} in last hour · {row?.successes || 0} succeeded · {row?.failures || 0} failed · {row?.rate_limits || 0} rate limited · {row?.tokens || 0} tokens · last success {when(row?.last_success_at)} ({row?.last_success_model || 'Unknown model'})</small></div>; })}</div>
      <p className="hint">By provider: {Object.entries(usage.by_provider || {}).map(([name, row]) =>
        `${name}: ${row.calls} calls, ${row.rolling_hour_calls || 0} last hour, ${row.tokens} tokens, ${row.successes} succeeded, ${row.failures} failed, ${row.rate_limits} rate limited, remaining ${row.quota_remaining ?? 'Unknown'}`).join(' · ') || 'No requests yet'}</p>
    </section>
    <section className="card panel"><SectionTitle eyebrow="FINAL JUDGMENTS" title="Ranked paper decisions" right={`Updated ${when(data.committee.updated_at)}`} />
      {data.committee.status === 'AI_UNAVAILABLE_NO_SELECTION' && <div className="alert-box">AI unavailable: no new paper selections. {data.committee.last_reason || ''}</div>}
      {data.committee.decisions.length ? data.committee.decisions.map((decision) =>
        <article className="decision" key={decision.signal_id}>
          <div className="decision-top"><div><span className="eyebrow">{decision.rank ? `RANK ${decision.rank}` : 'NO RANK'} · {decision.instrument_id}</span>
            <h3>{decision.ticker.replace('.NS', '')}</h3></div><div className="decision-result"><Pill value={decision.outcome} />
            <span>{decision.score == null ? '—' : `${decision.score}/100`}</span></div></div>
          <p>{decision.reasoning || 'No final reasoning recorded.'}</p>
          <div className="decision-meta"><span>Evidence {when(decision.evidence_at)}</span><span>Expires {when(decision.valid_until)}</span></div>
          <details><summary>Read analyst debate and risks</summary>
            {!!decision.company_context?.length && <div className="debate-block"><strong>News and company context</strong>
              {decision.company_context.map((item) => <p key={item.evidence_id}>
                <b>{item.kind}</b> · {when(item.observed_at)} · {item.verification.replaceAll('_', ' ')}<br />
                {item.summary} <a href={item.source_url} target="_blank" rel="noopener noreferrer">Source</a>
              </p>)}
            </div>}
            {decision.company_context?.length === 0 && <p className="hint">No fresh company or market context was available for this decision.</p>}
            {!!decision.context_sources && <div className="debate-block"><strong>Context feed status</strong>
              {Object.entries(decision.context_sources).map(([source, status]) =>
                <p key={source}>{source.replaceAll('_', ' ')}: {status.replaceAll('_', ' ')}</p>)}
            </div>}
            <div className="analysis-grid">{decision.analyses?.map((item) => <div className="analysis" key={item.analyst_id}>
              <strong>{item.analyst_id} · {item.assessment.stance || 'UNCERTAIN'}</strong><p>{item.assessment.reasoning}</p>
              {!!item.assessment.risk_concerns?.length && <small>Risks: {item.assessment.risk_concerns.join(' · ')}</small>}</div>)}</div>
            {!!decision.debate?.length && <div className="debate-block"><strong>Debate</strong>{decision.debate.map((item, index) =>
              <p key={`${item.analyst_id}-${index}`}><b>{item.analyst_id}:</b> {item.assessment.reasoning} {item.assessment.challenges?.join(' · ')}</p>)}</div>}
            {!!decision.risk_concerns?.length && <p><b>AI4 risks:</b> {decision.risk_concerns.join(' · ')}</p>}
            {!!decision.entry_conditions?.length && <p><b>Conditions:</b> {decision.entry_conditions.join(' · ')}</p>}
            <small>Evidence IDs: {decision.evidence_ids?.join(', ') || '—'}</small>
          </details>
        </article>) : <Empty title="No AI judgment yet" text="The committee waits for a fresh, verified Stage 3 handoff during a normal session." />}
    </section>
  </>;
}

function PositionCard({ position }: { position: Position }) {
  return <article className="position-card"><div className="position-top"><div><strong>{position.ticker.replace('.NS', '')}</strong>
    <small>{position.quantity} shares · opened {when(position.opened_at)}</small></div><Pill value={position.mark_fresh ? 'VERIFIED' : 'STALE'} label={position.mark_fresh ? 'Fresh mark' : 'Mark unavailable'} /></div>
    <div className="position-prices"><span><small>Entry</small><b>{inr(position.average_cost_inr)}</b></span>
      <span><small>Current</small><b>{inr(position.mark_price_inr)}</b></span>
      <span><small>Stop / trail</small><b>{inr(position.trailing_stop_inr ?? position.stop_inr)}</b></span>
      <span><small>Target</small><b>{inr(position.target_inr)}</b></span></div></article>;
}

function Trading({ data }: { data: Snapshot }) {
  const balance = data.trading.balance;
  const history = data.trading.decision_history || [];
  const candidateStatuses = data.scanner.candidates.reduce<Record<string, number>>((counts, row) => {
    const status = row.status || 'UNKNOWN';
    counts[status] = (counts[status] || 0) + 1;
    return counts;
  }, {});
  return <>
    <SectionTitle eyebrow="PAPER TRADING" title="Portfolio and activity" right="Local simulation only" />
    <LivePnLStrip data={data} compact />
    <div className="metric-grid compact">
      <Metric label="Cash" value={inr(balance?.cash_inr)} note="Paper balance" accent="teal" />
      <Metric label="Available" value={inr(balance?.available_cash_inr)} note="After pending reservations" />
      <Metric label="Reserved" value={inr(balance?.reserved_inr)} note="Pending paper buys" />
      <Metric label="Live unrealized" value={
        data.live_pnl?.intraday?.status === 'FRESH_INDICATIVE_MARK'
          || data.live_pnl?.intraday?.status === 'NO_OPEN_POSITIONS'
          ? signed(data.live_pnl.intraday.unrealized_inr) : '—'}
        note={data.live_pnl?.intraday?.status.replaceAll('_',' ') || 'Awaiting verified Full broker marks'} />
    </div>
    <section className="card panel"><SectionTitle eyebrow="OPEN PAPER POSITIONS" title="What is being monitored" />
      {data.trading.positions.length ? <div className="position-grid">{data.trading.positions.map((p) => <PositionCard key={p.ticker} position={p} />)}</div> :
        <Empty title="No open paper positions" text={data.settings.paper?.ai_debate_enabled === false
          ? "A verified scanner signal must still pass replay, a new bar, capital, and risk checks before a simulated fill."
          : "A verified AI selection must still pass a new bar, capital, and risk checks before a simulated fill."} />}
    </section>
    <div className="two-col">
      <section className="card panel"><SectionTitle eyebrow="ORDER QUEUE" title="Virtual orders" />
        {data.trading.orders.length ? <div className="stack-list">{[...data.trading.orders].reverse().slice(0, 10).map((o) =>
          <div className="list-row" key={o.id}><div><strong>{o.side} {o.ticker}</strong><small>{o.filled_quantity}/{o.quantity} shares · {when(o.submitted_at)}</small></div><Pill value={o.status} /></div>)}</div> :
          <Empty title="No orders recorded" text={data.trading.no_order_reason || "Simulated orders and rejections will appear here."} />}
      </section>
      <section className="card panel"><SectionTitle eyebrow="CLOSED TRADES" title="Recent history" />
        {data.trading.trades.length ? <div className="stack-list">{[...data.trading.trades].reverse().slice(0, 10).map((t, index) =>
          <div className="list-row" key={`${t.closed_at}-${index}`}><div><strong>{t.ticker} · {t.quantity} shares</strong><small>{t.reason.replaceAll('_', ' ')} · {when(t.closed_at)}</small></div>
            <b className={t.net_pnl_inr < 0 ? 'text-loss' : 'text-gain'}>{signed(t.net_pnl_inr)}</b></div>)}</div> :
          <Empty title="No closed trades" text="Net paper P&L appears after a simulated sell." />}
      </section>
    </div>
    <section className="card panel"><SectionTitle eyebrow="WHY A PAPER BUY DID OR DID NOT HAPPEN" title="Decision history" right={`${history.length} recent checks`} />
        <p className="hint">Paper decision history begins after a scanner signal passes completed-candle and quality checks. Waiting signals can be checked again until they expire.</p>
        <p className="hint">Scanner today: {num(Number(data.scanner.coverage.securities_scanned))} / {num(Number(data.scanner.coverage.universe))} stocks selected for broad checks; {num(data.scanner.signals.length)} qualified signals. Candidate states: {Object.entries(candidateStatuses).map(([status, count]) => `${status.replaceAll('_', ' ')} ${count}`).join(' · ') || 'none'}.</p>
      {data.trading.sector_coverage && <p className="hint">Sector data: {data.trading.sector_coverage.status.replaceAll('_', ' ').toLowerCase()} · {data.trading.sector_coverage.mapped_count} mapped stocks. {data.trading.sector_coverage.unmapped_signals.length} recent signals lack a sector.</p>}
      {history.length ? <div className="stack-list">{history.map((item, index) => <details className="list-row" key={`${item.signal_id}-${item.processed_at}-${index}`}>
        <summary><strong>{item.ticker}</strong> · {item.status.replaceAll('_', ' ')} · {when(item.processed_at)}</summary>
        <small>{item.stage.replaceAll('_', ' ')}: {item.reason.replaceAll('_', ' ')} · Signal age {item.age_seconds ?? '—'} seconds</small>
        <small>Sources: {item.provider_1m || '—'} / {item.provider_5m || '—'} / {item.quote_provider || '—'} · One-minute close {inr(item.one_close)} · Breakout {inr(item.signal_opening_high ?? item.opening_high)} · Quote {inr(item.quote_price)}</small>
        {item.risk_reasons?.length ? <small>Risk: {item.risk_reasons.join(', ')}</small> : null}
        </details>)}</div> : <Empty title="No paper decisions recorded yet" text={data.scanner.signals.length
          ? 'A scanner signal exists; the paper worker has not recorded a decision for it yet. Check worker health and signal age.'
          : 'No completed-candle scanner signal has passed every quality check today. Candidate states above show why paper checks have not started.'} />}
    </section>
    <section className="card panel"><SectionTitle eyebrow="DAILY SUMMARY" title="Cash and modeled costs" />
      {data.trading.daily.length ? <div className="table-scroll"><table><thead><tr><th>Day</th><th>Realized P&L</th><th>Charges</th><th>Fills</th><th>Ending cash</th><th>Equity</th></tr></thead><tbody>
        {[...data.trading.daily].reverse().map((day) => <tr key={day.date}><td>{day.date}</td>
          <td className={day.realized_net_pnl_inr < 0 ? 'text-loss' : 'text-gain'}>{signed(day.realized_net_pnl_inr)}</td>
          <td>{inr(day.total_modeled_charges_inr)}</td><td>{day.simulated_fills}</td>
          <td>{inr(day.ending_cash_inr)}</td><td>{inr(day.end_of_day_equity_inr)}</td></tr>)}</tbody></table></div> :
        <Empty title="No daily activity" text="The account will add a dated summary while the paper controller runs." />}
    </section>
  </>;
}

const fieldHelp: Record<string, string> = {
  'Candidate pool limit': 'Maximum names kept on the watchlist; this does not buy them.',
  'Maximum spread %': 'Rejects expensive buy/sell quotes above this gap. A lower value is stricter.',
  'Minimum turnover ₹': 'Rejects shares with too little money traded today. A higher value is stricter.',
  'Candidate expiry minutes': 'How long a scanner idea remains usable before it must be checked again.',
  'Max open positions': 'The most companies the intraday paper account may hold at once.',
    'Target reward:risk (R)': 'Plans the paper target from the stop. A target of 2R means two units of potential reward for one unit of planned risk before costs.',
    'Minimum entry reward:risk (R)': 'Rejects a new paper buy when the checked reward:risk is lower. Fees, slippage and the current quote can reduce the checked value.',
    'brokerage bps': '10 basis points equals 0.1% of the trade value. Groww also applies a cap and a small-order minimum.',
    'brokerage min inr': 'Groww minimum brokerage per executed equity order; very small orders are capped at 2.5% of value.',
    'ipft bps': 'NSE Investor Protection Fund Trust charge. 0.01 basis points equals 0.0001%.',
    'dp sell inr': 'Zero for NSE equity intraday. Delivery sales may have a separate DP charge.',
  'Max loss per trade ₹': 'Maximum planned loss for one paper buy; lower means smaller trades.',
  'Daily loss cap ₹': 'Stops new intraday paper buys after this daily loss.',
  'Portfolio exposure %': 'Maximum share of the paper account invested at once.',
  'Max one-sector exposure %': 'Limits how much may be invested in one industry.',
  'Trailing stop %': 'Moves the paper exit level up as price rises; it never guarantees a sell price.',
  'Maximum quote age seconds': 'Rejects old market prices before a new paper buy.',
  'Volume participation %': 'Limits simulated order size relative to recent trading volume.',
  'Debate rounds': 'How many times the AI reviewers may discuss one idea.',
  'Daily AI call limit': 'Maximum model requests each day across the AI committee.',
  'Daily AI token limit': 'Estimated AI usage budget for the day.',
};
function NumberField({ label, value, onChange, min = 0, max, step = 1, disabled = false }: {
  label: string; value: number; onChange: (value: number) => void; min?: number; max?: number; step?: number; disabled?: boolean;
}) {
  return <label className="field"><span>{label}</span><input type="number" value={value} min={min} max={max} step={step}
    disabled={disabled} onChange={(event) => onChange(Number(event.target.value))} />
    {fieldHelp[label] && <small className="field-help">{fieldHelp[label]}</small>}</label>;
}

type SettingsArea = 'strategies' | 'guide' | 'data' | 'ai' | 'intraday' | 'overnight' | 'alerts' | 'access';
const settingsAreas: { id: SettingsArea; title: string; detail: string; icon: string }[] = [
  { id: 'strategies', title: 'Strategies', detail: 'Enable desks and choose rules', icon: '⇄' },
  { id: 'guide', title: 'Start here', detail: 'What the desk is doing', icon: '✧' },
  { id: 'data', title: 'Market data', detail: 'Prices and scanning', icon: '⌁' },
  { id: 'ai', title: 'AI helpers', detail: 'Keys, models and limits', icon: '✦' },
  { id: 'intraday', title: 'Same-day trading', detail: 'Paper risk and costs', icon: '◫' },
  { id: 'overnight', title: 'Overnight trading', detail: 'Swing and positional', icon: '↗' },
  { id: 'alerts', title: 'Alerts', detail: 'Browser notifications', icon: '◉' },
  { id: 'access', title: 'Access key', detail: 'Change dashboard sign-in', icon: '◇' },
];
function SettingsScreen({ data, token, onTokenChange }: { data: Snapshot; token: string; onTokenChange: (key: string) => void }) {
  const [area, setArea] = useState<SettingsArea>('guide');
  const [newKey, setNewKey] = useState('');
  const [confirmKey, setConfirmKey] = useState('');
  const [keyBusy, setKeyBusy] = useState(false);
  const [keyEditable, setKeyEditable] = useState<boolean | null>(null);
  const [ai, setAi] = useState<AIConfig | null>(null);
  const [paper, setPaper] = useState<PaperConfig | null>(null);
  const [market, setMarket] = useState<MarketConfig | null>(null);
  const [notifications, setNotifications] = useState<NotificationConfig | null>(null);
  const [message, setMessage] = useState('');
  const [saving, setSaving] = useState(false);
  const [stopping, setStopping] = useState(false);
  const [pushEnabled, setPushEnabled] = useState(false);
  const [pushBusy, setPushBusy] = useState(false);
  const [pushWorker, setPushWorker] = useState('Checking');
  const [credentialInfo, setCredentialInfo] = useState<Record<'upstox' | 'fyers', CredentialState> | null>(null);
  const [credentialBusy, setCredentialBusy] = useState(false);
  const [upstoxToken, setUpstoxToken] = useState('');
  const [upstoxExpiry, setUpstoxExpiry] = useState('');
  const [fyersAppId, setFyersAppId] = useState('');
  const [fyersToken, setFyersToken] = useState('');
  const [fyersExpiry, setFyersExpiry] = useState('');
  const [aiKeys, setAiKeys] = useState<Record<AIProviderName, AIKeyStatus> | null>(null);
  const aiKeyRefs = useRef<Record<AIProviderName, HTMLInputElement | null>>({ gemini: null, groq: null, mistral: null });
  const [aiKeyPresent, setAiKeyPresent] = useState<Record<AIProviderName, boolean>>({ gemini: false, groq: false, mistral: false });
  const [modelLists, setModelLists] = useState<Partial<Record<AIProviderName, AIModel[]>>>({});
  const [aiBusy, setAiBusy] = useState(false);
  const [newCapital, setNewCapital] = useState(100000);
  const [portfolioConfirmation, setPortfolioConfirmation] = useState('');
  const [archivedView, setArchivedView] = useState<{ id: string; cash: number; pnl: number;
    trades: { ticker: string; closed_at: string; net_pnl_inr: number; quantity: number }[];
    orderStatuses: Record<string, number>; charges: number } | null>(null);
  useEffect(() => {
    if (ai === null && data.settings.ai) setAi(structuredClone(data.settings.ai));
    if (paper === null && data.settings.paper) setPaper(structuredClone(data.settings.paper));
    if (market === null && data.settings.market) setMarket(structuredClone(data.settings.market));
    if (notifications === null && data.settings.notifications) setNotifications(structuredClone(data.settings.notifications));
  }, [data.settings, ai, paper, market, notifications]);
  useEffect(() => {
    void credentialStatus(token).then(setCredentialInfo).catch(() => setCredentialInfo(null));
    void aiKeyStatus(token).then(setAiKeys).catch(() => setAiKeys(null));
    void dashboardKeyStatus(token).then((result) => setKeyEditable(result.editable)).catch(() => setKeyEditable(null));
    const refresh = () => { void pushStatus(token).then((status) => setPushWorker(status.worker_status))
      .catch(() => setPushWorker('UNAVAILABLE')); };
    refresh();
    const interval = window.setInterval(() => {
      refresh();
      void credentialStatus(token).then(setCredentialInfo).catch(() => setCredentialInfo(null));
    }, 30000);
    if ('serviceWorker' in navigator) {
      void navigator.serviceWorker.getRegistration('/').then(async (registration) => {
        const subscribed = Boolean(await registration?.pushManager.getSubscription());
        setPushEnabled(subscribed);
        if (subscribed) localStorage.setItem('paper-push-enabled', '1');
        else localStorage.removeItem('paper-push-enabled');
      }).catch(() => setPushEnabled(false));
    }
    return () => window.clearInterval(interval);
  }, [token]);
  async function storeCredential(provider: 'upstox' | 'fyers') {
    setCredentialBusy(true); setMessage('');
    try {
      const expires = provider === 'upstox' ? upstoxExpiry : fyersExpiry;
      const expiry = expires ? { expires_at: new Date(expires).toISOString() } : {};
      const payload = provider === 'upstox' ? { analytics_token: upstoxToken, ...expiry }
        : { app_id: fyersAppId, access_token: fyersToken, ...expiry };
      const effective = await saveCredential(token, provider, payload);
      setUpstoxToken(''); setUpstoxExpiry(''); setFyersAppId(''); setFyersToken(''); setFyersExpiry('');
      setCredentialInfo((previous) => previous ? { ...previous, [provider]: effective } : previous);
      void credentialStatus(token).then(setCredentialInfo).catch(() => {});
      setMessage(effective.source === 'dashboard'
        ? `${provider === 'upstox' ? 'Upstox' : 'FYERS'} data credential saved. Connection is not yet verified.`
        : 'Saved locally. An external credential currently takes priority.');
    } catch (error) { setMessage(error instanceof Error ? error.message : 'Could not save credential'); }
    finally { setCredentialBusy(false); }
  }
  async function clearCredential(provider: 'upstox' | 'fyers') {
    setCredentialBusy(true); setMessage('');
    try {
      const effective = await removeCredential(token, provider);
      setCredentialInfo((previous) => previous ? { ...previous, [provider]: effective } : previous);
      void credentialStatus(token).then(setCredentialInfo).catch(() => {});
      setMessage(effective.configured ? 'Saved credential removed. An external credential remains configured.'
        : 'Saved credential removed. New paper entries require a fresh verified data provider.');
    } catch (error) { setMessage(error instanceof Error ? error.message : 'Could not remove credential'); }
    finally { setCredentialBusy(false); }
  }
  const credentialLabel = (provider: 'upstox' | 'fyers') => {
    const source = data.providers[provider === 'upstox' ? 'upstox_source' : 'fyers_source'];
    return source === 'dashboard' ? 'Saved in dashboard' : source === 'compose_secret' ? 'Server secret file'
      : source === 'environment' ? 'Process environment' : source === 'error' ? 'Storage error' : 'Not configured';
  };
  const credentialDetail = (provider: 'upstox' | 'fyers') => {
    const item = credentialInfo?.[provider];
    if (!item) return 'Checking credential status…';
    const expiry = item.expiry_at ? ` · Expires ${when(item.expiry_at)}` : ' · Expiry unknown';
    const auth = item.auth_status === 'VERIFIED' ? ' · Last data check succeeded'
      : item.auth_status === 'AUTH_FAILED' ? ' · Last authentication failed; renew token'
      : ' · Data access not checked';
    return `${item.status.replaceAll('_', ' ')}${item.configured ? expiry : ''}${auth}`;
  };
  async function enablePush() {
    setPushBusy(true); setMessage('');
    try {
      if (!window.isSecureContext || !('serviceWorker' in navigator) || !('PushManager' in window) || !('Notification' in window)) {
        throw new Error('This browser needs a secure connection and push support.');
      }
      if (await Notification.requestPermission() !== 'granted') throw new Error('Allow notifications in this browser first.');
      const key = await pushPublicKey(token);
      const registration = await navigator.serviceWorker.register('/push-sw.js', { scope: '/' });
      const previous = await registration.pushManager.getSubscription();
      if (previous) await previous.unsubscribe();
      const decoded = atob(key.replace(/-/g, '+').replace(/_/g, '/') + '='.repeat((4 - key.length % 4) % 4));
      const bytes = Uint8Array.from(decoded, (char) => char.charCodeAt(0));
      const subscription = await registration.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: bytes.buffer });
      try { await registerPush(token, subscription); }
      catch (error) { await subscription.unsubscribe(); throw error; }
      localStorage.setItem('paper-push-enabled', '1');
      setPushEnabled(true);
      const status = await pushStatus(token);
      setPushWorker(status.worker_status);
      setMessage(status.worker_status === 'OK' || status.worker_status === 'NOT_CONFIGURED'
        ? 'Background paper alerts enabled on this browser.'
        : 'Browser registered. Start the notification worker to deliver background alerts.');
    } catch (error) { setMessage(error instanceof Error ? error.message : 'Could not enable alerts'); }
    finally { setPushBusy(false); }
  }
  async function disablePush() {
    setPushBusy(true); setMessage('');
    try {
      const registration = await navigator.serviceWorker.getRegistration('/');
      const subscription = await registration?.pushManager.getSubscription();
      if (subscription) {
        await unregisterPush(token, subscription.endpoint);
        await subscription.unsubscribe();
      }
      localStorage.removeItem('paper-push-enabled');
      setPushEnabled(false); setMessage('Background alerts disabled on this browser.');
    } catch (error) { setMessage(error instanceof Error ? error.message : 'Could not disable alerts'); }
    finally { setPushBusy(false); }
  }
  async function save(section: string, payload: unknown) {
    setSaving(true); setMessage('');
    try {
      if (section === 'notifications' && notifications?.browser_events && 'Notification' in window && Notification.permission === 'default') {
        await Notification.requestPermission();
      }
      setMessage(await saveSettings(token, section, payload));
    } catch (error) { setMessage(error instanceof Error ? error.message : 'Could not save settings'); }
    finally { setSaving(false); }
  }
  async function changeEntryHalt(halted: boolean) {
    if(halted && !window.confirm('Emergency halt all NEW PAPER BUYs and revoke outstanding '+
      'unfilled BUY orders across Intraday, Swing and Positional accounts? '+
      'Previously completed fills will not be reversed; protective SELLs continue.')) return;
    setStopping(true); setMessage('');
    try {
      const detail = await setEntryHalt(token, halted);
      setMessage(detail);
    } catch (error) { setMessage(error instanceof Error ? error.message : 'Could not update entry stop'); }
    finally { setStopping(false); }
  }
  const updateAnalyst = (index: number, patch: Partial<AIConfig['analysts'][number]>) => setAi((previous) => previous && ({
    ...previous, analysts: previous.analysts.map((agent, i) => i === index ? { ...agent, ...patch } : agent),
  }));
  async function keyAction(provider: AIProviderName, action: 'save' | 'remove' | 'test') {
    setAiBusy(true); setMessage('');
    try {
      if (action === 'save') {
        await saveAIKey(token, provider, aiKeyRefs.current[provider]?.value || '');
        if (aiKeyRefs.current[provider]) aiKeyRefs.current[provider].value = '';
        setAiKeyPresent((previous) => ({ ...previous, [provider]: false }));
        setMessage(`${provider} key saved on the server.`);
      } else if (action === 'remove') {
        await removeAIKey(token, provider); setMessage(`${provider} dashboard key removed.`);
      } else {
        const models = await aiModels(token, provider);
        setModelLists((previous) => ({ ...previous, [provider]: models }));
        setMessage(`${provider} connection succeeded; ${models.length} models listed. Model calls are tested separately.`);
      }
      setAiKeys(await aiKeyStatus(token));
    } catch (error) { setMessage(error instanceof Error ? error.message : 'AI provider request failed'); }
    finally { setAiBusy(false); }
  }
  async function modelAction(index: number) {
    if (!ai) return;
    const agent = ai.analysts[index];
    if (!['gemini', 'groq', 'mistral'].includes(agent.provider)) return;
    setAiBusy(true); setMessage('');
    try {
      await testAIModel(token, agent.provider as AIProviderName, agent.model || '',
        agent.reasoning || 'default', Boolean(agent.free_tier_confirmed));
      setMessage(`${agent.id} model returned a valid structured response.`);
      setAiKeys(await aiKeyStatus(token));
    } catch (error) { setMessage(error instanceof Error ? error.message : 'Model test failed'); }
    finally { setAiBusy(false); }
  }
  async function createPortfolio() {
    if (portfolioConfirmation !== 'START NEW PAPER PORTFOLIO') return;
    setSaving(true); setMessage('');
    try {
      const id = await startPaperPortfolio(token, newCapital);
      setPortfolioConfirmation('');
      setMessage(`New paper portfolio ${id} created. Entries remain stopped. Restart the paper worker, review its settings, then resume entries when ready.`);
    } catch (error) { setMessage(error instanceof Error ? error.message : 'Portfolio creation failed'); }
    finally { setSaving(false); }
  }
  const updatePaper = (patch: Partial<PaperConfig>) => setPaper((previous) => previous && ({ ...previous, ...patch }));
  const updateRisk = (key: string, value: number) => setPaper((previous) => previous && ({
    ...previous, risk_limits: { ...previous.risk_limits, [key]: value },
  }));
  const resetRecommended = () => {
    setAi((previous) => previous && ({ ...previous,
      analysts: previous.analysts.map((agent, index) => ({ ...agent,
        provider: (['gemini', 'mistral', 'groq'] as const)[index], model: null,
        reasoning: 'default', free_tier_confirmed: false, enabled: true })),
    }));
    setMessage('Recommended providers selected. Choose a current free model and confirm eligibility for each analyst before paper trading.');
  };
  const reasoningChoices = (agent: AIConfig['analysts'][number]) => {
    const model = (modelLists[agent.provider as AIProviderName] || []).find((item) => item.id === agent.model);
    if (model) return model.reasoning_options;
    if (agent.provider === 'gemini' && agent.model?.startsWith('gemini-3')) return ['default', 'low', 'medium', 'high'];
    if (agent.provider === 'gemini' && agent.model?.startsWith('gemini-2.5-flash')) return ['default', 'off', 'low', 'medium', 'high'];
    if (agent.provider === 'groq' && ['openai/gpt-oss-20b', 'openai/gpt-oss-120b'].includes(agent.model || ''))
      return ['default', 'low', 'medium', 'high'];
    return ['default'];
  };
  async function rotateKey() {
    setKeyBusy(true); setMessage('');
    try {
      await changeDashboardKey(token, newKey);
      onTokenChange(newKey);
      setNewKey(''); setConfirmKey('');
      setMessage('Dashboard access key changed. Use the new key next time you sign in.');
    } catch (error) { setMessage(error instanceof Error ? error.message : 'Could not change access key'); }
    finally { setKeyBusy(false); }
  }
  return <div className={`settings-layout settings-area-${area}`}>
    <div className="settings-heading"><span className="eyebrow">CONTROL CENTER</span><h2>Make one clear change at a time</h2>
      <p>Choose an area. Each setting explains what it does to your paper trading desk.</p>
      <p className="hint" data-testid="dashboard-version">Dashboard version <strong>{__APP_VERSION__}</strong> · Built {when(__BUILD_TIME__)}</p></div>
    <nav className="settings-nav" aria-label="Settings areas">{settingsAreas.map((item) => <button key={item.id}
      type="button" className={area === item.id ? 'selected' : ''} aria-current={area === item.id ? 'page' : undefined}
      onClick={() => { setArea(item.id); setMessage(''); }}><span className="settings-nav-icon">{item.icon}</span>
      <span><strong>{item.title}</strong><small>{item.detail}</small></span></button>)}</nav>
    <div className="settings-main">
    {area === 'strategies' && <StrategySettings data={data} token={token} />}
    {area === 'guide' && <section className="card panel settings-guide"><span className="eyebrow">YOUR PAPER DESK</span>
      <h2>Here is the simple version</h2><div className="guide-grid">
        <div><span>01</span><h3>Find ideas</h3><p>The scanner checks market prices and history. A candidate is only an idea, not a buy.</p></div>
        <div><span>02</span><h3>Check the idea</h3><p>Fresh data, strategy rules and risk limits decide whether a paper buy is allowed. AI can add a review when enabled.</p></div>
        <div><span>03</span><h3>Simulate a trade</h3><p>The virtual account records a buy, watches for an exit, and records a paper sell. No real broker order is sent.</p></div>
      </div><div className="guide-status"><strong>Right now</strong><p>New paper entries: {data.entry_control.halted ? 'stopped' : 'allowed'} · Market data: {data.providers.entry_data_available ? 'available' : 'unavailable'} · Dashboard: paper only</p></div>
      <p className="hint">Same-day trading closes during the trading session. Swing and positional accounts hold overnight and use completed daily prices.</p></section>}
    {message && <div className="notice" role="status">{message}</div>}
    <section className="card panel settings-intraday"><SectionTitle eyebrow="SAFETY SWITCH" title="Allow new paper buys" right={data.entry_control.halted ? 'Stopped' : 'Allowed'} />
      <p className="hint">This is the global emergency paper-entry halt. Stopping blocks future BUYs
        and revokes existing BUY remainders across Intraday, Swing and Positional accounts.
        Protective SELLs continue. Any ledger cancellation error is shown explicitly.
        Resuming NEVER resurrects cancelled orders or previously blocked staged BUYs.
        Turning OFF ordinary Swing/Positional scans does NOT perform this emergency halt.</p>
      <button className="button primary" disabled={stopping} onClick={() => changeEntryHalt(!data.entry_control.halted)}>
        {stopping ? 'Applying…' : data.entry_control.halted ? 'Resume new entries' : 'Stop new entries'}</button>
      {data.entry_control.changed_at && <p className="hint">Last changed {when(data.entry_control.changed_at)} · {data.entry_control.reason}</p>}</section>
    <section className="card panel settings-data"><SectionTitle eyebrow="PRICE CONNECTIONS" title="Where market prices come from" />
      <div className="provider-grid"><div><strong>Upstox</strong><Pill value={data.providers.upstox_status} label={credentialLabel('upstox')} /><small>{credentialDetail('upstox')}</small></div>
        <div><strong>FYERS</strong><Pill value={data.providers.fyers_status} label={credentialLabel('fyers')} /><small>{credentialDetail('fyers')}</small></div>
        <div><strong>Yahoo</strong><Pill value="MONITOR" label="Research fallback" /></div></div>
      {!data.providers.entry_data_available && <p className="hint">New paper entries are blocked: no usable broker data credential is available.</p>}
      <p className="hint">Enter only market-data credentials. Values are saved privately on the server and never shown again. Upstox Analytics Tokens are read-only; for FYERS, use a non-trading app. This app places no live orders. An expiry marked unknown still needs a fresh successful data check before a paper entry.</p>
      <div className="form-grid"><div className="credential-fields"><label className="field"><span>Upstox Analytics Token</span><input type="password" value={upstoxToken}
        autoComplete="off" spellCheck={false} onChange={(event) => setUpstoxToken(event.target.value)} placeholder="Paste read-only token" /></label>
        <label className="field"><span>Upstox expiry (optional, local time)</span><input type="datetime-local" value={upstoxExpiry}
          onChange={(event) => setUpstoxExpiry(event.target.value)} /></label>
        <div className="credential-actions"><button className="button primary" disabled={credentialBusy || !upstoxToken} onClick={() => void storeCredential('upstox')}>Save Upstox data token</button>
        {credentialInfo?.upstox.ui_managed && <button className="button" disabled={credentialBusy} onClick={() => void clearCredential('upstox')}>Remove saved Upstox token</button>}</div></div>
        <div className="credential-fields"><label className="field"><span>FYERS non-trading App ID</span><input type="password" value={fyersAppId}
          autoComplete="off" spellCheck={false} onChange={(event) => setFyersAppId(event.target.value)} placeholder="App ID" /></label>
          <label className="field"><span>FYERS data access token</span><input type="password" value={fyersToken}
            autoComplete="off" spellCheck={false} onChange={(event) => setFyersToken(event.target.value)} placeholder="Access token" /></label>
          <label className="field"><span>FYERS expiry (optional, local time)</span><input type="datetime-local" value={fyersExpiry}
            onChange={(event) => setFyersExpiry(event.target.value)} /></label>
          <div className="credential-actions"><button className="button primary" disabled={credentialBusy || !fyersAppId || !fyersToken} onClick={() => void storeCredential('fyers')}>Save FYERS data access</button>
          {credentialInfo?.fyers.ui_managed && <button className="button" disabled={credentialBusy} onClick={() => void clearCredential('fyers')}>Remove saved FYERS access</button>}</div></div></div>
      <p className="hint">Existing server secret files take priority over dashboard values. Removing dashboard values does not remove external credentials. Fresh candles, quotes, and market-status checks are still required before a paper entry.</p>
    </section>
    {market && <section className="card panel settings-data"><SectionTitle eyebrow="UNIVERSE ENGINE" title="NIFTY 500 only · all three strategies" />
      <div className="engine-profile">
        <div className="engine-orbit" aria-hidden="true">⌁</div>
        <div><span className="eyebrow">UPSTOX V3 · FULL MODE</span>
          <h3>One NIFTY 500 Full-mode subscription</h3>
          <p>The Upstox data socket subscribes only to the verified NIFTY 500 members
            on a single Full-mode page (no whole-NSE rotation). Overnight historical research and Intraday candidate screening use the same verified index members.</p></div>
        <div className="engine-stats"><span><strong>{num(data.providers.nifty500_source?.last_success_at
            ? data.providers.nifty500_source.count : undefined)}</strong>NIFTY 500 members</span>
          <span><strong>{data.providers.full_rotation?.status === 'MARKET_CLOSED' ? 'Idle' :
            data.providers.full_rotation ? `${data.providers.full_rotation.page} / ${data.providers.full_rotation.pages}` : '—'}</strong>Full page</span>
          <span><strong>{data.providers.full_rotation?.status === 'MARKET_CLOSED' ? '—' :
            num(data.providers.full_rotation?.protected)}</strong>Protected</span></div>
      </div>
      <p className="hint">Historical-candle verification retains its independent API request budgets.
        Those budgets do not expand the NIFTY 500 Upstox stream or authorize trades from incomplete data.
        No manual batch-size controls are needed here.</p>
      <div className="form-grid"><NumberField label="Candidate pool limit" value={market.max_candidates} min={1} max={50} onChange={(value) => setMarket({ ...market, max_candidates: value })} />
        <NumberField label="Maximum spread %" value={market.max_spread_pct} min={0.01} max={1} step={0.01} onChange={(value) => setMarket({ ...market, max_spread_pct: value })} />
        <NumberField label="Minimum turnover ₹" value={market.min_turnover_inr} min={0} step={100000} onChange={(value) => setMarket({ ...market, min_turnover_inr: value })} />
        <NumberField label="Candidate expiry minutes" value={market.candidate_ttl_minutes} min={1} max={120} onChange={(value) => setMarket({ ...market, candidate_ttl_minutes: value })} /></div>
      <button className="button primary" disabled={saving} onClick={() => save('market', market)}>Save scanner settings</button></section>}
    <section className="card panel settings-ai"><SectionTitle eyebrow="AI CONNECTIONS" title="Connect your AI helpers" />
      <p className="hint">Keys are saved only on this server. Free API providers process submitted market evidence under their own terms. Broker credentials and private account data are not sent in AI prompts. Check each provider's current free allowance before enabling a model.</p>
      <div className="provider-grid">{(['gemini', 'groq', 'mistral'] as AIProviderName[]).map((provider) => <div key={provider}>
        <strong>{provider === 'gemini' ? 'Google Gemini' : provider === 'groq' ? 'GroqCloud' : 'Mistral AI'}</strong>
        <p className="hint">{aiKeys?.[provider].status || 'Checking'} · {aiKeys?.[provider].source || 'Unknown source'}<br />
          Last success: {when(aiKeys?.[provider].last_success_at)}<br />
          Last error: {aiKeys?.[provider].last_error_category || 'None reported'}</p>
        {provider === 'mistral' && aiKeys?.mistral.status === 'RATE_LIMITED' &&
          <p className="hint">Mistral accepted the key, but model requests reached a usage limit. Check your free allowance in Mistral Studio, then test the selected model again.</p>}
        <label className="field"><span>API key (never shown again)</span><input type="password" autoComplete="off"
          ref={(node) => { aiKeyRefs.current[provider] = node; }}
          onChange={(event) => setAiKeyPresent((previous) => ({ ...previous, [provider]: Boolean(event.target.value) }))} /></label>
        <div className="credential-actions"><button className="button primary" disabled={aiBusy || !aiKeyPresent[provider]}
          onClick={() => void keyAction(provider, 'save')}>{aiKeys?.[provider].ui_managed ? 'Replace key' : 'Save key'}</button>
          <button className="button" disabled={aiBusy || !aiKeys?.[provider].configured} onClick={() => void keyAction(provider, 'test')}>Test connection</button>
          {aiKeys?.[provider].ui_managed && <button className="button" disabled={aiBusy} onClick={() => void keyAction(provider, 'remove')}>Remove key</button>}</div>
      </div>)}</div></section>
    {ai && <section className="card panel settings-ai"><SectionTitle eyebrow="AI REVIEW" title="Who reviews a candidate" />
      <div className="form-grid"><NumberField label="Debate rounds" value={ai.max_debate_rounds} min={0} max={2} onChange={(value) => setAi({ ...ai, max_debate_rounds: value })} />
        <NumberField label="Daily AI call limit" value={ai.max_calls_per_day} min={2} max={200} onChange={(value) => setAi({ ...ai, max_calls_per_day: value })} />
        <NumberField label="Daily AI token limit" value={ai.max_estimated_tokens_per_day} min={1000} max={2000000} step={1000}
          onChange={(value) => setAi({ ...ai, max_estimated_tokens_per_day: value })} /></div>
      <div className="analyst-settings">{ai.analysts.map((agent, index) => <div className="analyst-setting" key={agent.id}>
        <div className="setting-top"><strong>{agent.id} · {agent.role.replaceAll('_', ' ')}</strong><label className="toggle"><input type="checkbox" checked={agent.enabled} onChange={(event) => updateAnalyst(index, { enabled: event.target.checked })} /><span>Enabled</span></label></div>
        <div className="form-grid"><label className="field"><span>Provider</span><select value={agent.provider} onChange={(event) => updateAnalyst(index, { provider: event.target.value, model: null,
          reasoning: 'default', free_tier_confirmed: false })}>
          <option value="gemini">Google Gemini</option><option value="groq">GroqCloud</option><option value="mistral">Mistral AI</option>
          <option value="codex_cli">Codex CLI</option><option value="ollama">Ollama local</option><option value="lmstudio">LM Studio local</option></select></label>
          <label className="field"><span>Model ID (search or enter manually)</span><input list={`models-${agent.id}`} value={agent.model || ''}
            onChange={(event) => updateAnalyst(index, { model: event.target.value || null, reasoning: 'default' })} />
            <datalist id={`models-${agent.id}`}>{(modelLists[agent.provider as AIProviderName] || []).map((item) =>
              <option key={item.id} value={item.id} label={`${item.free_tier} free · context ${item.context || 'unknown'} · JSON ${item.structured_output}`} />)}</datalist></label>
          <label className="field"><span>Reasoning</span><select value={agent.reasoning || 'default'} disabled={reasoningChoices(agent).length === 1}
            onChange={(event) => updateAnalyst(index, { reasoning: event.target.value })}>
            {reasoningChoices(agent).map((choice) => <option key={choice} value={choice}>{choice === 'default' && reasoningChoices(agent).length === 1 ? 'Not supported / provider default' : choice}</option>)}</select></label>
          <NumberField label="Timeout seconds" value={agent.timeout_seconds} min={10} max={180} onChange={(value) => updateAnalyst(index, { timeout_seconds: value })} />
          <NumberField label="Retries" value={agent.max_retries} min={0} max={2} onChange={(value) => updateAnalyst(index, { max_retries: value })} />
          <NumberField label="Daily request limit" value={agent.max_calls_per_day || 40} min={1} max={200} onChange={(value) => updateAnalyst(index, { max_calls_per_day: value })} />
          <NumberField label="Daily token limit" value={agent.max_tokens_per_day || 200000} min={1000} max={2000000} step={1000} onChange={(value) => updateAnalyst(index, { max_tokens_per_day: value })} /></div>
        {['gemini', 'groq', 'mistral'].includes(agent.provider) && <><label className="check-row"><input type="checkbox"
          checked={Boolean(agent.free_tier_confirmed)} onChange={(event) => updateAnalyst(index, { free_tier_confirmed: event.target.checked })} />
          <span><strong>I verified this model is available within my free allowance</strong><small>Listed models are not necessarily free for your account. Check your provider's current limits.</small></span></label>
          <button className="button" disabled={aiBusy || !aiKeys?.[agent.provider as AIProviderName]?.configured}
            onClick={() => void keyAction(agent.provider as AIProviderName, 'test')}>Refresh models</button>{' '}
          <button className="button" disabled={aiBusy || !agent.model || !agent.free_tier_confirmed}
            onClick={() => void modelAction(index)}>Test selected model</button></>}
        <p className="hint">Status: {['gemini', 'groq', 'mistral'].includes(agent.provider) && !aiKeys?.[agent.provider as AIProviderName]?.configured
          ? 'Key missing' : !agent.model && ['gemini', 'groq', 'mistral'].includes(agent.provider) ? 'Choose model'
          : ['gemini', 'groq', 'mistral'].includes(agent.provider) ? aiKeys?.[agent.provider as AIProviderName]?.status || 'Not tested'
          : 'Local provider; test in operation'} ·
          Calls today: {((data.committee.usage as { by_agent?: Record<string, { calls: number; tokens: number; successes: number; failures: number; rate_limits: number }> })?.by_agent?.[agent.id]?.calls || 0)} ·
          Tokens: {((data.committee.usage as { by_agent?: Record<string, { tokens: number }> })?.by_agent?.[agent.id]?.tokens || 0)} ·
          Provider reported remaining: {((data.committee.usage as { by_provider?: Record<string, { quota_remaining?: number | null }> })?.by_provider?.[agent.provider]?.quota_remaining ?? 'Unknown')}</p>
        {agent.model && (modelLists[agent.provider as AIProviderName] || []).some((item) => item.id === agent.model) &&
          <p className="hint">Model metadata: {(modelLists[agent.provider as AIProviderName] || []).find((item) => item.id === agent.model)?.free_tier} free tier ·
            Context {(modelLists[agent.provider as AIProviderName] || []).find((item) => item.id === agent.model)?.context || 'Unknown'} ·
            Structured output {(modelLists[agent.provider as AIProviderName] || []).find((item) => item.id === agent.model)?.structured_output}</p>}
        <label className="field"><span>Instructions</span><textarea rows={2} value={agent.instructions} onChange={(event) => updateAnalyst(index, { instructions: event.target.value })} /></label>
      </div>)}</div>
      <p className="hint">AI4 stays enabled as the independent final judge. A selection is research only; the separate risk gate controls paper entry.</p>
      <div className="form-grid"><NumberField label="AI4 daily request limit" value={ai.judge.max_calls_per_day || 40} min={1} max={200}
        onChange={(value) => setAi({ ...ai, judge: { ...ai.judge, max_calls_per_day: value } })} />
        <NumberField label="AI4 daily token limit" value={ai.judge.max_tokens_per_day || 200000} min={1000} max={2000000} step={1000}
          onChange={(value) => setAi({ ...ai, judge: { ...ai.judge, max_tokens_per_day: value } })} /></div>
      <button className="button" onClick={resetRecommended}>Reset to recommended providers</button>{' '}
      <button className="button primary" disabled={saving} onClick={() => save('ai', ai)}>Save AI settings</button></section>}
    {paper && <section className="card panel settings-intraday"><SectionTitle eyebrow="SAME-DAY PAPER ACCOUNT" title="Money and safety limits" />
      <label className="check-row"><input type="checkbox" checked={paper.ai_debate_enabled}
        onChange={(event) => updatePaper({ ai_debate_enabled: event.target.checked })} />
        <span><strong>Enable AI Debate for paper buys</strong><small>On: the committee reviews verified signals and only AI4 selections can proceed. Off: model reviews pause and verified signals can proceed through replay, fresh broker data, and risk checks.</small></span></label>
      <p className="hint">Save the AI Debate switch; running workers pick it up on their next cycle. Other paper setting changes require a worker restart.</p>
      <p className="hint">Active portfolio: <strong>{data.summary.portfolio_id || 'Not started'}</strong> · Starting capital {inr(data.summary.starting_capital_inr)} · Cash {inr(data.summary.cash_inr)} · Available {inr(data.summary.available_cash_inr)} · Reserved {inr(data.summary.reserved_cash_inr)} · Invested {inr(data.summary.invested_inr)} · Realized P&amp;L {inr(data.summary.total_realized_pnl_inr)} · Current value {inr(data.summary.portfolio_value_inr)}</p>
      <div className="form-grid"><NumberField label="Starting paper capital ₹" value={paper.initial_capital_inr} min={1000} step={1000} disabled={data.summary.ledger_started} onChange={(value) => updatePaper({ initial_capital_inr: value })} />
        <NumberField label="Max open positions" value={paper.max_open_positions} min={1} max={20} onChange={(value) => updatePaper({ max_open_positions: value })} />
        <NumberField label="Target reward:risk (R)" value={paper.reward_risk} min={1} max={5} step={0.1} onChange={(value) => updatePaper({ reward_risk: value })} />
        <NumberField label="Minimum entry reward:risk (R)" value={Number(paper.risk_limits.min_reward_risk)} min={1} max={5} step={0.1} onChange={(value) => updateRisk('min_reward_risk', value)} />
        <NumberField label="Max loss per trade ₹" value={Number(paper.risk_limits.max_loss_per_trade_inr)} min={1} step={50} onChange={(value) => updateRisk('max_loss_per_trade_inr', value)} />
        <NumberField label="Daily loss cap ₹" value={Number(paper.risk_limits.max_daily_loss_inr)} min={1} step={100} onChange={(value) => updateRisk('max_daily_loss_inr', value)} />
        <NumberField label="Portfolio exposure %" value={paper.max_portfolio_exposure_pct} min={1} max={100} onChange={(value) => updatePaper({ max_portfolio_exposure_pct: value })} />
        <NumberField label="Max one-sector exposure %" value={paper.max_sector_exposure_pct} min={1} max={100} onChange={(value) => updatePaper({ max_sector_exposure_pct: value })} />
        <NumberField label="Trailing stop %" value={paper.trailing_pct} min={0} max={10} step={0.1} onChange={(value) => updatePaper({ trailing_pct: value })} />
        <NumberField label="Maximum quote age seconds" value={paper.max_quote_age_seconds} min={1} max={30} onChange={(value) => updatePaper({ max_quote_age_seconds: value })} />
        <NumberField label="Volume participation %" value={paper.max_volume_participation_pct} min={0.01} max={25} step={0.5} onChange={(value) => updatePaper({ max_volume_participation_pct: value })} /></div>
      <details className="cost-settings"><summary>Modeled India charges</summary><p className="hint">{paper.cost_schedule.market === 'GROWW_NSE_CASH_INTRADAY_ILLUSTRATIVE'
        ? 'Groww NSE equity intraday assumptions, including brokerage minimum and IPFT. Edit to match your contract note; no broker orders are sent.'
        : 'These are configurable paper assumptions, not a broker contract note.'}</p>
        <div className="form-grid">{Object.entries(paper.cost_schedule).filter(([key]) => key !== 'market').map(([key, value]) =>
          <NumberField key={key} label={key.replaceAll('_', ' ')} value={Number(value)} min={0} max={1000} step={0.001}
            onChange={(next) => setPaper({ ...paper, cost_schedule: { ...paper.cost_schedule, [key]: next } })} />)}</div></details>
      {data.summary.ledger_started && <p className="hint">Starting capital is locked once a paper ledger exists. Other changes apply after restarting the paper worker.</p>}
      {data.summary.ledger_started && <div className="cost-settings"><h3>Start New Paper Trading Portfolio</h3>
        <p className="hint">Only a flat portfolio with no pending orders can be archived. Entries stop during the transition and remain stopped until you restart the paper worker and resume them.</p>
        <NumberField label="New starting capital ₹" value={newCapital} min={1000} max={100000000} step={1000} onChange={setNewCapital} />
        <label className="field"><span>Type START NEW PAPER PORTFOLIO to confirm</span><input value={portfolioConfirmation}
          onChange={(event) => setPortfolioConfirmation(event.target.value)} /></label>
        <button className="button" disabled={saving || portfolioConfirmation !== 'START NEW PAPER PORTFOLIO'}
          onClick={() => void createPortfolio()}>Archive old and start new paper portfolio</button></div>}
      {!!data.paper_portfolios?.archived.length && <details className="cost-settings"><summary>Archived paper portfolios ({data.paper_portfolios.archived.length})</summary>
        {data.paper_portfolios.archived.map((old) => <p key={old.id}>{old.id} · {inr(old.initial_capital_inr)} · {old.order_count} orders · {old.trade_count} trades{' '}
          <button className="button" onClick={() => void archivedPaperPortfolio(token, old.id).then((item) =>
            setArchivedView({ id: item.manifest.id, cash: item.report.balance.cash_inr,
              pnl: item.report.realized_pnl_inr, trades: item.report.trade_history,
              orderStatuses: item.report.order_statuses,
              charges: item.report.daily.reduce((sum, day) => sum + day.total_modeled_charges_inr, 0) }))
            .catch((error) => setMessage(error instanceof Error ? error.message : 'Archived report unavailable'))}>View report</button></p>)}
        {archivedView && <div className="hint"><strong>{archivedView.id}</strong> · Ending cash {inr(archivedView.cash)} · Realized P&amp;L {inr(archivedView.pnl)} · Modeled charges {inr(archivedView.charges)}
          <p>Orders: {Object.entries(archivedView.orderStatuses).map(([name, count]) => `${name} ${count}`).join(' · ')}</p>
          {archivedView.trades.map((trade, index) => <p key={index}>{when(trade.closed_at)} · {trade.ticker} · {trade.quantity} shares · {inr(trade.net_pnl_inr)} net</p>)}</div>}</details>}
      <button className="button primary" disabled={saving} onClick={() => save('paper', paper)}>Save paper settings</button></section>}
    {notifications && <section className="card panel settings-alerts"><SectionTitle eyebrow="NOTIFICATIONS" title="Paper alerts" />
      <p className="hint">Background alerts can reach this browser after the dashboard closes when the server is running and browser push is available. They cover simulated fills, scanner handoffs, AI selections and paper exit data outages.</p>
      <p className="hint">Notification worker: <strong>{pushWorker.replaceAll('_', ' ')}</strong></p>
      <button className="button primary" disabled={pushBusy} onClick={() => void (pushEnabled ? disablePush() : enablePush())}>
        {pushBusy ? 'Working…' : pushEnabled ? 'Disable background alerts on this browser' : 'Enable background alerts on this browser'}</button>
      <label className="check-row"><input type="checkbox" checked={notifications.browser_events} onChange={(event) => setNotifications({ ...notifications, browser_events: event.target.checked })} />
        <span><strong>Browser paper-fill alerts</strong><small>Only while this page is connected and browser permission is granted.</small></span></label>
      <label className="check-row"><input type="checkbox" checked={notifications.show_feed_warnings} onChange={(event) => setNotifications({ ...notifications, show_feed_warnings: event.target.checked })} />
        <span><strong>Show feed warnings</strong><small>Keep data outages visible in the dashboard.</small></span></label>
      <button className="button primary" disabled={saving} onClick={() => save('notifications', notifications)}>Save preferences</button></section>}
    {area === 'overnight' && <OvernightSettings data={data} token={token} />}
    {area === 'access' && <section className="card panel settings-access"><SectionTitle eyebrow="PRIVATE ACCESS" title="Change dashboard access key" />
      <p className="hint">This key unlocks the local dashboard. It is different from your Upstox and AI keys. Changing it signs out other dashboard tabs when they next connect.</p>
      {keyEditable === false && <div className="alert-box" role="status">This server controls the key through its environment. Change it in the server configuration, then restart the dashboard.</div>}
      {keyEditable === null && <p className="hint">Checking how this server manages its dashboard key…</p>}
      {keyEditable === true && <>
      <div className="form-grid"><label className="field"><span>New access key</span><input type="password" autoComplete="new-password" value={newKey}
        onChange={(event) => setNewKey(event.target.value)} placeholder="At least 24 characters" /></label>
        <label className="field"><span>Type the new key again</span><input type="password" autoComplete="new-password" value={confirmKey}
          onChange={(event) => setConfirmKey(event.target.value)} /></label></div>
      <p className="hint">Keep a copy in your password manager. The dashboard cannot show it after you save it.</p>
      <button className="button primary" disabled={keyBusy || newKey.length < 24 || newKey !== confirmKey}
        onClick={() => void rotateKey()}>{keyBusy ? 'Changing…' : 'Change dashboard access key'}</button></>}</section>}
    </div></div>;
}

export default function App() {
  const [access, setAccess] = useState('');
  const [token, setToken] = useState('');
  const [data, setData] = useState<Snapshot | null>(null);
  const [tab, setTab] = useState<Tab>('dashboard');
  const [moreOpen, setMoreOpen] = useState(false);
  const [loginError, setLoginError] = useState('');
  const [connecting, setConnecting] = useState(false);
  const [live, setLive] = useState('Connecting');
  const lastFillAt = useRef<string | null>(null);

  // A long-lived dashboard tab can keep old JavaScript after the local UI is
  // rebuilt. Reload it when the hashed entry asset changes so old schema
  // labels cannot be paired with a newer paper-state API.
  useEffect(() => {
    const loaded = document.querySelector<HTMLScriptElement>('script[type="module"][src^="/assets/"]')?.getAttribute('src');
    if (!loaded) return; // Vite development mode has no hashed entry asset.
    const check = async () => {
      try {
        const response = await fetch('/', { cache: 'no-store' });
        if (!response.ok) return;
        const html = await response.text();
        const current = html.match(/<script[^>]+src="(\/assets\/[^"]+)"/i)?.[1];
        if (current && current !== loaded) window.location.reload();
      } catch { /* A temporary dashboard outage is handled by stream reconnect. */ }
    };
    const timer = window.setInterval(() => { void check(); }, 30_000);
    return () => window.clearInterval(timer);
  }, []);

  // Close the mobile More menu with Escape without disrupting dashboard streams.
  useEffect(() => {
    if (!moreOpen) return;
    const onEscape = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setMoreOpen(false);
    };
    window.addEventListener('keydown', onEscape);
    return () => window.removeEventListener('keydown', onEscape);
  }, [moreOpen]);

  async function signIn(event: FormEvent<HTMLFormElement>) {
    event.preventDefault(); setConnecting(true); setLoginError('');
    try {
      const initial = await overview(access.trim());
      lastFillAt.current = typeof initial.trading.last_cycle.at === 'string' ? initial.trading.last_cycle.at : null;
      setData(initial); setToken(access.trim()); setAccess('');
    } catch (error) { setLoginError(error instanceof Error ? error.message : 'Could not connect'); }
    finally { setConnecting(false); }
  }
  useEffect(() => {
    if (!token) return;
    const controller = new AbortController();
    let stopped = false;
    async function connect() {
      while (!stopped) {
        try {
          setLive('Connecting');
          await streamSnapshots(token, (next) => {
            setLive('Dashboard connected');
            const at = next.trading.last_cycle.at;
            const fills = next.trading.last_cycle.fills;
            if (typeof at === 'string' && at !== lastFillAt.current && Array.isArray(fills) && fills.length &&
                next.settings.notifications?.browser_events && !localStorage.getItem('paper-push-enabled') &&
                'Notification' in window && Notification.permission === 'granted') {
              new Notification('Paper fill recorded', { body: `${fills.length} simulated fill event${fills.length === 1 ? '' : 's'}. Open the Trading tab for details.` });
            }
            if (typeof at === 'string') lastFillAt.current = at;
            setData(next);
          }, controller.signal);
        } catch { if (!stopped) setLive('Reconnecting'); }
        if (!stopped) await new Promise((resolve) => setTimeout(resolve, 2500));
      }
    }
    void connect();
    return () => { stopped = true; controller.abort(); };
  }, [token]);

  if (!token || !data) return <div className="login-shell"><div className="login-glow" /><div className="login-card card">
    <div className="brand-mark">₹<span className="brand-pulse" /></div><span className="eyebrow">NSE INTELLIGENCE · PAPER ONLY</span>
    <h1>Private market command.</h1><p>Explore Full-mode NSE coverage, automated Swing and Positional research, and risk-controlled paper positions. AI is optional and disabled by default.</p>
    <form onSubmit={signIn}><label className="field"><span>Dashboard access key</span><input type="password" autoComplete="off" value={access}
      onChange={(event) => setAccess(event.target.value)} placeholder="Paste the key from your computer" required /></label>
      {loginError && <div className="alert-box" role="alert">{loginError}</div>}
      <button className="button primary full" disabled={connecting}>{connecting ? 'Connecting…' : 'Open dashboard'}</button></form>
    <small>Find the key at trader/state/ui-access-token.txt on the computer running the dashboard. It stays in this browser tab’s memory only.</small>
  </div></div>;

  const visibleTabs = data.settings.paper?.ai_debate_enabled === false
    ? tabs.filter((item) => item.id !== 'debate') : tabs;
  const activeTab: Tab = visibleTabs.some(item => item.id === tab) ? tab : 'dashboard';
  const currentTab = visibleTabs.find((item) => item.id === activeTab)!;
  return <div className="app-shell"><a className="skip-link" href="#main-content">Skip to content</a><aside className="sidebar"><div className="brand"><span className="brand-mark">₹<span className="brand-pulse" /></span><div><strong>Day Trader India</strong><small>PAPER DESK</small></div></div>
    <nav aria-label="Primary navigation">{visibleTabs.map((item) => <button key={item.id} className={`nav-item ${activeTab === item.id ? 'active' : ''}`}
      aria-current={activeTab === item.id ? 'page' : undefined} onClick={() => { setTab(item.id); setMoreOpen(false); }}><span aria-hidden="true">{item.icon}</span>{item.label}</button>)}</nav>
    <div className="sidebar-foot"><span className="sidebar-dot" />Local paper simulation<br /><small>No real order connection</small></div></aside>
    <div className="main-shell"><header className="topbar"><div className="mobile-brand"><span className="brand-mark">₹</span><strong>Day Trader India</strong></div>
      <div className="breadcrumb">WORKSPACE <span>/</span> {currentTab.label.toUpperCase()}</div><div className="top-actions">
         <span className="topbar-market" title="Market status is read-only; not execution authorization">{data.market.status === 'OPEN' ? '● NSE SESSION' : '○ NSE ' + data.market.status}</span>
        <span className={`live-indicator ${live === 'Dashboard connected' ? '' : 'offline'}`}
          title="Dashboard connection only; paper simulation has no broker order connection"><i />{live}</span>
        <button className="lock-button" aria-label="Lock dashboard" title="Lock dashboard" onClick={() => { setToken(''); setData(null); }}>Lock</button>
      </div></header>
      <main id="main-content" className="content" tabIndex={-1}><div className="page-intro"><div><span className="eyebrow">NSE CASH EQUITIES · PAPER ONLY</span>
        <h1>{currentTab.label}</h1></div><div className="asof">Updated {when(data.as_of)}</div></div>
        {activeTab === 'dashboard' && <Dashboard data={data} onNavigate={setTab} token={token} />}
        {activeTab === 'debate' && <Debate data={data} />}
        {activeTab === 'trading' && <Trading data={data} />}
        {activeTab === 'swing' && <OvernightDesk data={data} strategy="swing" token={token} />}
        {activeTab === 'positional' && <OvernightDesk data={data} strategy="positional" token={token} />}
        {activeTab === 'comparison' && <StrategyComparison data={data} token={token} />}
        {activeTab === 'settings' && <SettingsScreen data={data} token={token} onTokenChange={setToken} />}
        <footer className="page-foot">Paper research and simulation only. No live broker orders. Data and AI decisions can be unavailable or stale.</footer>
      </main></div>
    <nav className="bottom-nav" aria-label="Mobile primary navigation">
      {visibleTabs.filter((item) => ['dashboard', 'trading', 'swing', 'positional'].includes(item.id)).map((item) =>
        <button key={item.id} className={activeTab === item.id ? 'active' : ''}
          aria-label={item.label} aria-current={activeTab === item.id ? 'page' : undefined}
          onClick={() => { setTab(item.id); setMoreOpen(false); }}>
          <span aria-hidden="true">{item.icon}</span><small>{item.label}</small>
        </button>)}
      <button type="button" className={moreOpen || activeTab === 'settings' || activeTab === 'debate' || activeTab === 'comparison' ? 'active' : ''}
        aria-label="More workspaces" aria-expanded={moreOpen} aria-controls="mobile-more-menu"
        onClick={() => setMoreOpen((value) => !value)}>
        <span aria-hidden="true">☷</span><small>More</small>
      </button>
    </nav>
    {moreOpen && <>
      <button type="button" className="mobile-more-scrim" aria-label="Close more workspaces"
        onClick={() => setMoreOpen(false)} />
      <section id="mobile-more-menu" className="mobile-more-sheet" aria-label="Additional workspaces" role="region">
        <div className="mobile-more-head"><div><span className="eyebrow">WORKSPACES</span>
          <h2>Navigate your desk</h2></div>
          <button type="button" className="mobile-more-close" aria-label="Close more workspaces"
            onClick={() => setMoreOpen(false)}>×</button>
        </div>
        <nav aria-label="Additional workspaces">
          {visibleTabs.filter((item) => ['settings', 'debate', 'comparison'].includes(item.id)).map((item) =>
            <button type="button" key={item.id}
              className={activeTab === item.id ? 'selected' : ''}
              aria-current={activeTab === item.id ? 'page' : undefined}
              onClick={() => { setTab(item.id); setMoreOpen(false); }}>
              <span aria-hidden="true">{item.icon}</span>
              <span>{item.label}<small>{item.id === 'settings' ? 'Accounts, sources and preferences' :
                  item.id === 'comparison' ? 'Source versions, risks and paper evidence' :
                  'Optional AI research controls'}</small></span>
              <span className="mobile-more-arrow" aria-hidden="true">↗</span>
            </button>)}
        </nav>
        <p>Paper simulation only · No real broker orders</p>
      </section>
    </>}

  </div>;
}
