import { useEffect, useState } from 'react';
import { initializeOvernight, saveSettings } from './api';
import type { OvernightAutomationConfig, OvernightKind, Snapshot } from './types';

const initialCapital={swing:500000,positional:500000};
export default function OvernightSettings({data,token}:{data:Snapshot;token:string}) {
  const [config,setConfig]=useState<OvernightAutomationConfig|null>(null);
  const [capital,setCapital]=useState(initialCapital);
  const [confirm,setConfirm]=useState({swing:false,positional:false});
  const [busy,setBusy]=useState(false);
  const [message,setMessage]=useState('');
  useEffect(()=>{
    if(config===null && data.settings.overnight)
      setConfig(structuredClone(data.settings.overnight));
  },[data.settings.overnight,config]);
  if(!config)return null;
  const modes:OvernightKind[]=['swing','positional'];
  async function saveEntrySwitches(next:OvernightAutomationConfig|null){
    if(!next || !data.settings.strategies)return;
    await saveSettings(token,'strategies',{
      ...data.settings.strategies,
      swing:{...data.settings.strategies.swing,enabled:next.automation_enabled && next.swing.enabled},
      positional:{...data.settings.strategies.positional,enabled:next.automation_enabled && next.positional.enabled}
    });
  }
  async function save(){
    setBusy(true);setMessage('');
    try{
      const outcome=await saveSettings(token,'overnight',config);
      await saveEntrySwitches(config);
      setMessage(outcome);
    } catch(error){setMessage(error instanceof Error?error.message:'Settings unavailable');}
    finally {setBusy(false);}
  }
  async function applyPreferredProfile(){
    if(!config || !data.settings.paper){
      setMessage('Paper settings are unavailable; no strategy settings were changed.');
      return;
    }
    if(!window.confirm('Apply the requested paper-only profile: disable Intraday AI, disable overnight AI, enable NIFTY 500-only sequential Swing/Positional research and stop monitoring? This permits FUTURE paper scans and never creates accounts, fills or resurrects cancelled orders.'))return;
    const preferred:OvernightAutomationConfig={
      ...config,automation_enabled:true,universe_enabled:true,
      ai_veto_enabled:false,monitor_stops:true,
      swing:{...config.swing,enabled:true},
      positional:{...config.positional,enabled:true}
    };
    setBusy(true);setMessage('');
    try{
      // Disable model calls FIRST. Partial failure never leaves the AI
      // committee unexpectedly enabled by this action.
      await saveSettings(token,'paper',{
        ...data.settings.paper,ai_debate_enabled:false});
      await saveSettings(token,'overnight',preferred);
      await saveEntrySwitches(preferred);
      setConfig(preferred);
      setMessage('Preferred profile saved: AI off; NIFTY 500 Swing and Positional research on. Paper account initialization remains an explicit separate step.');
    }catch(error){
      setMessage('Profile only partially applied or failed; inspect saved settings before running. '+(error instanceof Error?error.message:'API unavailable'));
    }finally{setBusy(false);}
  }
  async function initialize(mode:OvernightKind){
    setBusy(true);setMessage('');
    try{
      await initializeOvernight(token,mode,capital[mode]);
      setMessage(mode+' overnight paper account initialized; dashboard refreshes automatically.');
      setConfirm({...confirm,[mode]:false});
    }catch(error){setMessage(error instanceof Error?error.message:'Account creation rejected');}
    finally {setBusy(false);}
  }
  function change(strategy:OvernightKind,field:'enabled'|'symbols'|'review_weekday',
                  value:boolean|string[]|number){
    setConfig(current => current ? {...current,
      [strategy]:{...current[strategy],[field]:value}} : current);
  }
  return <section className="card panel settings-overnight">
    <div className="overnight-head">
      <div><span className="eyebrow">AUTOMATED STRATEGY LAB</span>
        <h2>Swing & Positional autopilot</h2>
        <p className="hint">Official NIFTY 500 historical research after market close, with separate risk-managed paper accounts.
          Rules-based review is the default. AI reviews are optional and off.</p></div>
      <div className="overnight-profile-chip"><span aria-hidden="true">◈</span>
        <div><strong>NO REAL ORDERS</strong><small>Paper simulation only</small></div></div>
    </div>
    <div className="overnight-profile-grid">
      <div><small>AFTER-MARKET AUTOMATION</small><strong>{config.automation_enabled ? 'Enabled' : 'Paused'}</strong>
        <span>Only after verified completed sessions</span></div>
      <div><small>STOCK UNIVERSE</small><strong>{config.universe_enabled ? 'NIFTY 500 members' : 'NIFTY 500 watchlist subset'}</strong>
        <span>Historical prices checked progressively</span></div>
      <div><small>AI REVIEWS</small><strong>{config.ai_veto_enabled ? 'Optional · On' : 'Disabled'}</strong>
        <span>Cannot authorize an unsafe entry</span></div>
    </div>
    <div className="profile-action"><button type="button" className="button primary"
      disabled={busy || !data.settings.paper} onClick={()=>void applyPreferredProfile()}>
      Apply my NIFTY 500 / AI-OFF profile</button>
      <small>Also updates previously saved local settings. Changes only paper preferences;
        never creates accounts or real orders.</small></div>
    {(['swing','positional'] as OvernightKind[]).some(mode =>
      data.overnight?.[mode]?.status !== 'ACTIVE') &&
      <div className="overnight-setup-warning" role="status">Research is enabled by default,
        but each strategy still requires one-time paper-account initialization below.
        Enabling these switches never creates funds, holdings or simulated fills.</div>}
    {message&&<div className="notice" role="status">{message}</div>}
    <label className="check-row"><input type="checkbox" checked={config.automation_enabled}
      onChange={e=>setConfig({...config,automation_enabled:e.target.checked})} />
      <span><strong>Enable automatic after-close research</strong>
        <small>ON permits future EOD scans. OFF prevents NEW scans only: it does not
          withdraw previously staged BUY/SELL batches or cancel already submitted paper orders.
          To stop existing BUY intentions, use the per-strategy Cancel pending paper BUYs control
          on the Swing/Positional desk or the global Stop new entries safety switch.
          Protective SELLs remain active.</small></span></label>
    <label className="check-row"><input type="checkbox" checked={config.universe_enabled}
      onChange={e=>setConfig({...config,universe_enabled:e.target.checked})} />
      <span><strong>Screen official NIFTY 500 constituents</strong>
        <small>Uses only the current verified official NIFTY 500 index. Completed historical candles are checked
          progressively with checkpoints, alongside a single-page Upstox Full-mode stream.</small></span></label>
    <label className="check-row"><input type="checkbox" checked={config.monitor_stops}
      onChange={e=>setConfig({...config,monitor_stops:e.target.checked})} />
      <span><strong>Check held stocks for exits after the market closes</strong>
        <small>Uses the closing price once a day. This cannot stop a loss during the trading day.</small></span></label>
    <label className="check-row"><input type="checkbox" checked={config.ai_veto_enabled}
      onChange={e=>setConfig({...config,ai_veto_enabled:e.target.checked})} />
      <span><strong>Optional AI veto (disabled by default)</strong>
        <small>AI may reject a buy, but cannot force one through safety checks. This can use your AI provider allowance.</small></span></label>
    <div className="overnight-strategy-grid">
    {modes.map(mode=><div className="overnight-strategy-card" key={mode}>
      <div className="strategy-card-head"><span className="overnight-strategy-glyph" aria-hidden="true">{mode==='swing'?'↗':'◈'}</span>
        <div><span className="eyebrow">{mode==='swing'?'MULTI-DAY MOMENTUM':'LONGER-HORIZON TREND'}</span>
          <h3>{mode==='swing'?'Swing':'Positional'}</h3></div>
        <span className="strategy-card-status">{config[mode].enabled ? 'ENABLED' : 'PAUSED'}</span></div>
      <p className="hint">Account: <strong>{data.overnight?.[mode]?.status || 'Not initialized'}</strong>
        · Existing protective SELL monitoring is independent of research.</p>
      <label className="check-row"><input type="checkbox" checked={config[mode].enabled}
        onChange={e=>change(mode,'enabled',e.target.checked)} />
        <span><strong>Look for {mode} ideas</strong><small>Turning this OFF stops future scans only.
          Existing staged batch BUYs and pending BUY orders remain eligible until you explicitly
          cancel those BUYs or use the global emergency halt. SELL protection still runs.</small></span></label>
      {!config.universe_enabled && <label className="field"><span>Optional NIFTY 500-only research watchlist</span>
        <input value={config[mode].symbols.join(', ')}
          onChange={e=>change(mode,'symbols',e.target.value.split(',').map(s=>s.trim().toUpperCase()).filter(Boolean))} />
        <small className="field-help">Use canonical tickers, for example RELIANCE.NS. Ignored when whole-index NIFTY 500 research is enabled. Off-index entries are excluded.</small>
      </label>}
      {mode==='swing'&&<label className="field">
        <span>Paper entry execution model for future Swing batches</span>
        <select value={config.swing_entry_model||'NEXT_COMPLETED_SESSION_CLOSE'}
          onChange={e=>setConfig({...config,swing_entry_model:e.target.value as
            'NEXT_COMPLETED_SESSION_CLOSE'|'NEXT_SESSION_INTRADAY_PAPER'})}>
          <option value="NEXT_COMPLETED_SESSION_CLOSE">Legacy: next completed session close</option>
          <option value="NEXT_SESSION_INTRADAY_PAPER">Opt-in: next NSE session, validated intraday paper fills</option>
        </select>
        <small className="field-help">Only newly staged Swing signals use this selection.
          Existing batches do not switch. The new mode requires a running Swing monitor,
          fresh broker quotes, executable book depth and conservative risk checks.
          No real broker orders are sent.</small>
      </label>}
      {mode==='positional'&&<label className="field">
        <span>Paper execution model for future Positional weekly batches</span>
        <select value={config.positional_entry_model||'NEXT_COMPLETED_SESSION_CLOSE'}
          onChange={e=>setConfig({...config,positional_entry_model:e.target.value as
            'NEXT_COMPLETED_SESSION_CLOSE'|'NEXT_SESSION_INTRADAY_PAPER'})}>
          <option value="NEXT_COMPLETED_SESSION_CLOSE">Legacy: next completed session close</option>
          <option value="NEXT_SESSION_INTRADAY_PAPER">Opt-in: next eligible session, validated intraday paper rebalancing</option>
        </select>
        <small className="field-help">Only new Clenow weekly BUY, SELL and RESIZE batches use the
          selected model. The legacy model stays the default and existing batches never switch.
          Protection of held positions is independent of weekly ranking or AI.
          The synthetic 3R price is a research bracket, not an automatic sell target.
          This mode never places broker orders.</small>
      </label>}
      {mode==='positional'&&<label className="field"><span>Weekly review day</span>
        <select value={config.positional.review_weekday}
          onChange={e=>change('positional','review_weekday',Number(e.target.value))}>
          {['Monday','Tuesday','Wednesday','Thursday','Friday'].map((day,i)=>
            <option value={i} key={day}>{day}</option>)}
        </select></label>}
      {data.overnight?.[mode]?.status!=='ACTIVE'&&<div>
        <label className="field"><span>One-time paper account capital (INR)</span>
          <input type="number" min="1000" max="100000000" step="1000"
            value={capital[mode]} onChange={e=>setCapital({...capital,[mode]:Number(e.target.value)})} />
        </label>
        <label className="check-row"><input type="checkbox" checked={confirm[mode]}
          onChange={e=>setConfirm({...confirm,[mode]:e.target.checked})} />
          <span>I confirm creating this separate paper-only account</span></label>
        <button className="button" disabled={busy||!confirm[mode]}
          onClick={()=>void initialize(mode)}>Initialize {mode} paper account</button>
      </div>}
    </div>)}
    </div>
    {config.ai_veto_enabled && <label className="field"><span>Maximum ideas considered by optional AI veto (1–5)</span>
      <input type="number" min="1" max="5" step="1" value={config.max_report_candidates}
        onChange={e=>setConfig({...config,max_report_candidates:Number(e.target.value)})} />
    </label>}
    <p className="hint">AI is not required for rules-based Swing/Positional screening.
      Historical scans require completed, verified data. NSE holidays and weekends do not produce
      a new after-close review. Existing staged BUY intentions require their separate cancellation controls.</p>
    <button className="button primary" disabled={busy} onClick={()=>void save()}>
      Save overnight settings</button>
  </section>;
}
