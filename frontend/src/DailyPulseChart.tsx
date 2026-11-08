import { useId, useMemo, useState } from 'react';
import type { Daily } from './types';
import './DailyPulseChart.css';

type Mode = 'equity' | 'pnl';
type Lookback = 7 | 14;

const rupees = (value: number | null | undefined) =>
  value == null || !Number.isFinite(value) ? 'Unavailable' :
    new Intl.NumberFormat('en-IN', {
      style: 'currency', currency: 'INR', maximumFractionDigits: 2,
    }).format(value);

function usableNumber(value: unknown): value is number {
  return typeof value === 'number' && Number.isFinite(value);
}

function dailyRows(daily: Daily[]): Daily[] {
  // Dated, deduplicated snapshots from the actual paper ledger only.
  // A zero P&L is valid; missing equity is NOT inferred from cash.
  const indexed = new Map<string, Daily>();
  for (const item of daily) {
    if (!/^\d{4}-\d{2}-\d{2}$/.test(item.date) ||
        !usableNumber(item.realized_net_pnl_inr)) continue;
    indexed.set(item.date, item);
  }
  return Array.from(indexed.values()).sort((a, b) =>
    a.date.localeCompare(b.date));
}

const WIDTH = 760;
const HEIGHT = 252;
const LEFT = 62;
const RIGHT = 737;
const TOP = 23;
const BOTTOM = 205;
const SPAN = RIGHT - LEFT;

function formatCompact(value: number) {
  return new Intl.NumberFormat('en-IN', {
    notation: 'compact', maximumFractionDigits: 2,
  }).format(value);
}

export default function DailyPulseChart({ daily }: { daily: Daily[] }) {
  const [mode, setMode] = useState<Mode>('equity');
  const [lookback, setLookback] = useState<Lookback>(14);
  const [chosen, setChosen] = useState<string | null>(null);
  const uid = useId().replace(/:/g, '');
  const rows = useMemo(() => dailyRows(daily).slice(-lookback), [daily, lookback]);
  const points = useMemo(() => rows.map((row, i) => {
    const val = mode === 'equity' ? row.end_of_day_equity_inr :
      row.realized_net_pnl_inr;
    return {
      date: row.date,
      row,
      value: usableNumber(val) && (mode !== 'equity' || val >= 0) ? val : null,
      x: LEFT + (rows.length === 1 ? SPAN / 2 : SPAN * i / (rows.length - 1)),
    };
  }), [rows, mode]);
  const available = points.filter((p): p is typeof p & { value: number } =>
    p.value !== null);
  const rawValues = available.map(p => p.value);
  const extent = mode === 'pnl' ? [...rawValues, 0] : rawValues;
  const minimum = extent.length ? Math.min(...extent) : 0;
  const maximum = extent.length ? Math.max(...extent) : 1;
  const wiggle = Math.max((maximum - minimum) * .12, Math.abs(maximum || minimum) * .003, 1);
  const low = minimum - wiggle;
  const high = maximum + wiggle;
  const y = (value: number) => BOTTOM - ((value - low) / (high - low)) * (BOTTOM - TOP);
  const neutralY = y(0);
  const highlighted = available.find(p => p.date === chosen) ||
    available[available.length - 1];
  const lineGroups: { x: number; value: number; date: string }[][] = [];
  for (const point of points) {
    if (point.value === null) continue;
    const previous = lineGroups[lineGroups.length - 1];
    const prevIndex = point.date === rows[0]?.date ? -1 :
      rows.findIndex(row => row.date === point.date) - 1;
    if (!previous || previous[previous.length - 1].date !== rows[prevIndex]?.date) {
      lineGroups.push([{ x: point.x, value: point.value, date: point.date }]);
    } else {
      previous.push({ x: point.x, value: point.value, date: point.date });
    }
  }
  const stroke = mode === 'equity' ? '#72f8e0' : '#8ba7ff';
  const baseY = mode === 'equity' ? BOTTOM : neutralY;

  if (!rows.length) return <div className="pulse-empty">
    <div className="pulse-empty-glyph" aria-hidden="true">⌁</div>
    <strong>No paper trading days recorded</strong>
    <p>This graph uses real dated paper-ledger summaries only. It does not
      generate prices, profit or simulated history.</p>
  </div>;

  return <div className="pulse-panel" aria-label="Daily paper performance chart">
    <div className="pulse-controls">
      <div className="pulse-switch" role="group" aria-label="Performance metric">
        <button type="button" className={mode === 'equity' ? 'selected' : ''}
          aria-pressed={mode === 'equity'} onClick={() => { setMode('equity'); setChosen(null); }}>
          Equity</button>
        <button type="button" className={mode === 'pnl' ? 'selected' : ''}
          aria-pressed={mode === 'pnl'} onClick={() => { setMode('pnl'); setChosen(null); }}>
          Realized P&amp;L</button>
      </div>
      <div className="pulse-switch" role="group" aria-label="Number of recorded days">
        {([7, 14] as const).map(days =>
          <button type="button" key={days} className={lookback === days ? 'selected' : ''}
            aria-pressed={lookback === days}
            onClick={() => { setLookback(days); setChosen(null); }}>
            {days}D</button>)}
      </div>
    </div>

    <div className="pulse-headline">
      <div>
        <span className="pulse-caption">{mode === 'equity' ? 'END-OF-DAY MARKED EQUITY' :
          'REALIZED PAPER P&L · SELECTED DAY'}</span>
        <strong className="pulse-value">{highlighted ? rupees(highlighted.value) : 'Unavailable'}</strong>
        <span className="pulse-sub">{highlighted ? highlighted.date :
          'No valid account values yet'} · Paper trading · INR</span>
      </div>
      <div className="pulse-tag"><span className="pulse-live-dot" aria-hidden="true" />
        HISTORICAL LEDGER</div>
    </div>

    {available.length ? <div className="pulse-plot">
      <svg viewBox={`0 0 ${WIDTH} ${HEIGHT}`} width="100%"
        role="img" aria-label={mode === 'equity' ?
          'Dated marked paper equity; gaps indicate missing EOD marks' :
          'Dated realized paper gains and losses'}>
        <defs>
          <linearGradient id={`${uid}-fill`} x1="0" x2="0" y1="0" y2="1">
            <stop offset="0%" stopColor={stroke} stopOpacity=".27" />
            <stop offset="100%" stopColor={stroke} stopOpacity="0" />
          </linearGradient>
          <filter id={`${uid}-glow`} x="-20%" y="-70%" width="140%" height="240%">
            <feGaussianBlur stdDeviation="3" />
          </filter>
        </defs>
        {[0, .25, .5, .75, 1].map((fraction) => {
          const yy = TOP + (BOTTOM - TOP) * fraction;
          return <g key={fraction}>
            <line x1={LEFT} y1={yy} x2={RIGHT} y2={yy}
              stroke="#39727e" strokeWidth="1" strokeDasharray="3 6" opacity=".45" />
            <text x={LEFT - 10} y={yy + 4} fill="#9dc6c8"
              textAnchor="end" fontSize="10">
              {formatCompact(high - fraction * (high - low))}
            </text>
          </g>;
        })}
        {mode === 'pnl' && <line x1={LEFT} y1={neutralY} x2={RIGHT} y2={neutralY}
          stroke="#afcfda" strokeDasharray="5 5" opacity=".75" />}
        {lineGroups.map((group, i) => {
          if (group.length < 2) return null;
          const curve = group.map((p, k) => `${k ? 'L' : 'M'}${p.x.toFixed(2)} ${y(p.value).toFixed(2)}`).join(' ');
          const area = curve + ` L${group[group.length - 1].x} ${baseY} L${group[0].x} ${baseY} Z`;
          return <g key={i}>
            <path d={area} fill={`url(#${uid}-fill)`} />
            <path d={curve} stroke={stroke} strokeWidth="7" opacity=".35"
              fill="none" filter={`url(#${uid}-glow)`} />
            <path d={curve} stroke={stroke} strokeWidth="2.7"
              strokeLinecap="round" strokeLinejoin="round" fill="none" />
          </g>;
        })}
        {available.map(p => <g key={p.date} className="pulse-point"
            onMouseEnter={() => setChosen(p.date)}
            onFocus={() => setChosen(p.date)}
            onClick={() => setChosen(p.date)}
            tabIndex={0} role="button"
            aria-label={`${p.date} ${mode === 'equity' ? 'marked equity' : 'realized profit and loss'} ${rupees(p.value)}`}
            onKeyDown={event => {
              if (event.key === 'Enter' || event.key === ' ') {
                event.preventDefault(); setChosen(p.date);
              }
            }}>
          <circle cx={p.x} cy={y(p.value)} r="15" fill="transparent" />
          <circle cx={p.x} cy={y(p.value)} r={highlighted?.date === p.date ? 5.2 : 3.2}
            fill={highlighted?.date === p.date ? '#f8ffff' : stroke}
            stroke={stroke} strokeWidth="2" />
        </g>)}
        {highlighted && <>
          <line x1={highlighted.x} x2={highlighted.x}
            y1={TOP} y2={BOTTOM} stroke={stroke} opacity=".28" strokeDasharray="3 5" />
          <circle cx={highlighted.x} cy={y(highlighted.value)} r="11"
            fill={stroke} opacity=".18" />
        </>}
        {points.map((p, index) => (index === 0 || index === points.length - 1 ||
          index % Math.max(1, Math.ceil(points.length / 5)) === 0) ?
            <text key={p.date} x={p.x} y={HEIGHT - 14} fontSize="10"
              fill="#b3d4da" textAnchor={index === 0 ? 'start' :
                index === points.length - 1 ? 'end' : 'middle'}>
              {p.date.slice(5)}</text> : null)}
      </svg>
    </div> : <div className="pulse-empty">
      <strong>No verified marked-equity values</strong>
      <p>Daily dates exist, but their account marks are unavailable. No
        chart points are invented.</p>
    </div>}
    <div className="pulse-foot">
      <span>● {mode === 'equity' ? 'Portfolio equity at completed EOD' :
        'Booked P&L after simulated costs'}</span>
      <span>{available.length}/{rows.length} dated observations</span>
    </div>
    <p className="pulse-disclaimer">Not a live market chart. Missing marks are left
      blank; values come exclusively from your persisted paper-ledger daily records.</p>
  </div>;
}
