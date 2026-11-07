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
  async function save(){
    setBusy(true);setMessage('');
    try{
      const outcome=await saveSettings(token,'overnight',config);
      setMessage(outcome);
    } catch(error){setMessage(error instanceof Error?error.message:'Settings unavailable');}
    finally {setBusy(false);}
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
    <span className="eyebrow">AFTER-MARKET PLAN</span>
    <h2>Trades that may stay open overnight</h2>
    <p className="hint">Swing looks for shorter multi-day moves. Positional looks for longer holds.
      Both use completed daily prices and separate virtual accounts. No real broker orders are placed.</p>
    {message&&<div className="notice" role="status">{message}</div>}
    <label className="check-row"><input type="checkbox" checked={config.automation_enabled}
      onChange={e=>setConfig({...config,automation_enabled:e.target.checked})} />
      <span><strong>Check for ideas after each market day</strong>
        <small>ON permits future EOD scans. OFF prevents NEW scans only: it does not
          withdraw previously staged BUY/SELL batches or cancel already submitted paper orders.
          To stop existing BUY intentions, use the per-strategy Cancel pending paper BUYs control
          on the Swing/Positional desk or the global Stop new entries safety switch.
          Protective SELLs remain active.</small></span></label>
    <label className="check-row"><input type="checkbox" checked={config.universe_enabled}
      onChange={e=>setConfig({...config,universe_enabled:e.target.checked})} />
      <span><strong>Check every NSE stock after midnight</strong>
        <small>Downloads one stock at a time, remembers progress, and ranks ideas only after the complete pass.</small></span></label>
    <label className="check-row"><input type="checkbox" checked={config.monitor_stops}
      onChange={e=>setConfig({...config,monitor_stops:e.target.checked})} />
      <span><strong>Check held stocks for exits after the market closes</strong>
        <small>Uses the closing price once a day. This cannot stop a loss during the trading day.</small></span></label>
    <label className="check-row"><input type="checkbox" checked={config.ai_veto_enabled}
      onChange={e=>setConfig({...config,ai_veto_enabled:e.target.checked})} />
      <span><strong>Ask AI to review new overnight buys</strong>
        <small>AI may reject a buy, but cannot force one through safety checks. This can use your AI provider allowance.</small></span></label>
    {modes.map(mode=><div className="cost-settings" key={mode}>
      <h3>{mode==='swing'?'Swing':'Positional'} trading</h3>
      <label className="check-row"><input type="checkbox" checked={config[mode].enabled}
        onChange={e=>change(mode,'enabled',e.target.checked)} />
        <span><strong>Look for {mode} ideas</strong><small>Turning this OFF stops future scans only.
          Existing staged batch BUYs and pending BUY orders remain eligible until you explicitly
          cancel those BUYs or use the global emergency halt. SELL protection still runs.</small></span></label>
      <label className="field"><span>Stock names to check when full-market scanning is off</span>
        <input value={config[mode].symbols.join(', ')}
          onChange={e=>change(mode,'symbols',e.target.value.split(',').map(s=>s.trim().toUpperCase()).filter(Boolean))} />
        <small className="field-help">Use symbols like RELIANCE.NS. This list is ignored when “Check every NSE stock” is on.</small>
      </label>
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
    <label className="field"><span>Most ideas sent to AI per overnight review (1–5)</span>
      <input type="number" min="1" max="5" step="1" value={config.max_report_candidates}
        onChange={e=>setConfig({...config,max_report_candidates:Number(e.target.value)})} />
    </label>
    <p className="hint">Configure AI providers under “AI helpers.” Weekends and NSE holidays do not trigger a new market-day review.</p>
    <button className="button primary" disabled={busy} onClick={()=>void save()}>
      Save overnight settings</button>
  </section>;
}
