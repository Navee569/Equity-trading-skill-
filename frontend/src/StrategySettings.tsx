import { useEffect, useState } from 'react';
import { saveSettings } from './api';
import type { Snapshot, StrategyControls } from './types';
import './StrategySettings.css';

export const strategyChoices = {
  intraday: [
    ['intra-orb-legacy-v1', 'Legacy Intraday ORB'],
    ['intra-orb-gemini-v1', 'Gemini Intraday ORB'],
  ],
  swing: [
    ['swing-momentum-legacy-v1', 'Legacy Momentum Swing'],
    ['swing-donchian-gemini-v1', 'Gemini Donchian Swing'],
    ['swing-four-stock-participation-v1', 'Four-Stock Participation Swing'],
  ],
  positional: [
    ['positional-clenow-legacy-v1', 'Legacy Clenow Positional'],
    ['positional-momentum-gemini-v1', 'Gemini Monthly Momentum'],
  ],
} as const;
export function strategyLabel(version?: string): string {
  return Object.values(strategyChoices).flat().find(([id]) => id === version)?.[1] || version || 'Account not initialized';
}
const horizons = ['intraday', 'swing', 'positional'] as const;
export default function StrategySettings({data,token}:{data:Snapshot;token:string}) {
  const [choices,setChoices] = useState<StrategyControls|null>(null);
  const [busy,setBusy] = useState(false);
  const [message,setMessage] = useState('');
  useEffect(()=>{if(!choices && data.settings.strategies) setChoices(structuredClone(data.settings.strategies));},[choices,data.settings.strategies]);
  async function save() {
    if(!choices)return;
    setBusy(true);setMessage('');
    try {await saveSettings(token,'strategies',choices);setMessage('Saved. Running workers apply these choices on their next cycle. Protective exits stay active.');}
    catch(error){setMessage(error instanceof Error?error.message:'Could not save strategy choices');}
    finally{setBusy(false);}
  }
  return <section className="card panel strategy-settings" aria-label="Trading strategy controls">
    <span className="eyebrow">YOUR THREE PAPER DESKS</span>
    <h3>Choose what runs</h3>
    <p className="hint">Enable each trade type and choose its strategy. Turning a desk off cancels unfilled BUY remainders and stops new BUYs. Existing holdings keep their original protective SELL rules.</p>
    {!choices ? <p role="status">Strategy preferences are unavailable. No settings have changed.</p> : <>
      <div className="strategy-settings-grid">{horizons.map(horizon=><div className="strategy-settings-card" key={horizon}>
        <div className="strategy-card-head"><h4>{horizon==='intraday'?'Intraday':horizon==='swing'?'Swing':'Positional'}</h4><span className="strategy-card-status">{choices[horizon].enabled?'ON':'OFF'}</span></div>
        <label className="check-row"><input type="checkbox" role="switch" aria-checked={choices[horizon].enabled} checked={choices[horizon].enabled} disabled={busy} onChange={event=>setChoices({...choices,[horizon]:{...choices[horizon],enabled:event.target.checked}})} />Enable {horizon}</label>
        <label className="field"><span>{horizon==='intraday'?'Intraday':horizon==='swing'?'Swing':'Positional'} strategy</span>
          <select value={choices[horizon].strategy_version} disabled={busy} onChange={event=>setChoices({...choices,[horizon]:{...choices[horizon],strategy_version:event.target.value}})}>
            {strategyChoices[horizon].map(([id,label])=><option key={id} value={id}>{label}</option>)}
          </select></label>
        <p className="strategy-selected-name">Using: {strategyLabel(choices[horizon].strategy_version)}</p>
        <p className="hint">{horizon==='intraday'?'Same-day entries and exits.':horizon==='swing'?'Holds across sessions; exits follow the selected entry policy.':'Legacy weekly or Gemini month-end entries; independent exit monitoring.'}</p>
      </div>)}</div>
      {choices.swing.strategy_version==='swing-four-stock-participation-v1' && <div className="strategy-research-note" role="note">
        <strong>Four-Stock Participation Swing · paper research</strong>
        <p>Weekly entries, up to four stocks, 25% per stock, 40% per sector and 90% total exposure. Initial stop at 90% of the signal close; a 10% trail updates after completed daily closes. Exits also follow market breadth, weak weekly ranks and the 35-session limit.</p>
        <p>Known stop risk is capped at 2.5% per entry and 10% overall, including modeled costs. Existing account capital stays unchanged. Historical results were cost-sensitive and do not establish future returns.</p>
        <p>The historical test used an opening-price proxy. The paper worker uses the first verified quote and completed minute bar between 09:16 and 09:20 IST in the next weekly session; unavailable evidence means no fill.</p>
      </div>}
      <p className="hint">Selecting a strategy cancels older unfilled BUY intentions. Filled shares, cash, fees, history and pending SELLs are preserved. A running worker must contain this version of the application to apply these settings.</p>
      <button className="button primary" disabled={busy} onClick={()=>void save()}>{busy?'Saving…':'Save strategy choices'}</button>
    </>}
    {message && <p className="hint" role="status">{message}</p>}
  </section>;
}
