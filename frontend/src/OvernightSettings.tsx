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
  function change<T extends OvernightKind>(strategy:T,field:'enabled'|'symbols'|'review_weekday',
                                            value:boolean|string[]|number){
    const part={...config[strategy],[field]:value};
    setConfig({...config,[strategy]:part});
  }
  return <section className="card panel">
    <span className="eyebrow">EOD PAPER AUTOMATION</span>
    <h2>Swing &amp; positional automation settings</h2>
    <p className="hint">Strategies reuse the existing provider, AI configuration, paper broker
      and orchestrator. No live trades; EOD AI is opt-in and invoked only after deterministic screening.</p>
    {message&&<div className="notice" role="status">{message}</div>}
    <label className="check-row"><input type="checkbox" checked={config.automation_enabled}
      onChange={e=>setConfig({...config,automation_enabled:e.target.checked})} />
      <span><strong>Automatically scan completed EOD sessions</strong>
        <small>Off by default. A running overnight worker and initialized accounts are required.</small></span></label>
    <label className="check-row"><input type="checkbox" checked={config.monitor_stops}
      onChange={e=>setConfig({...config,monitor_stops:e.target.checked})} />
      <span><strong>Monitor overnight stop levels at EOD, without AI</strong>
        <small>Only completed close checks; not real-time protective stop orders.</small></span></label>
    <label className="check-row"><input type="checkbox" checked={config.ai_veto_enabled}
      onChange={e=>setConfig({...config,ai_veto_enabled:e.target.checked})} />
      <span><strong>AI1–AI4 EOD veto on new research buys</strong>
        <small>May consume configured API calls after market close. Models cannot override risk gates.</small></span></label>
    {modes.map(mode=><div className="cost-settings" key={mode}>
      <h3>{mode==='swing'?'Swing':'Positional'} trading</h3>
      <label className="check-row"><input type="checkbox" checked={config[mode].enabled}
        onChange={e=>change(mode,'enabled',e.target.checked)} />
        <span>Enable scheduled {mode} screening</span></label>
      <label className="field"><span>Canonical NSE symbols (comma-separated)</span>
        <input value={config[mode].symbols.join(', ')}
          onChange={e=>change(mode,'symbols',e.target.value.split(',').map(s=>s.trim().toUpperCase()).filter(Boolean))} />
      </label>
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
    <label className="field"><span>Maximum candidate count for AI EOD batch (1–5)</span>
      <input type="number" min="1" max="5" step="1" value={config.max_report_candidates}
        onChange={e=>setConfig({...config,max_report_candidates:Number(e.target.value)})} />
    </label>
    <p className="hint">Uses the existing AI settings page for model/provider configuration.
      Weekends and NSE holidays do not trigger AI. Disabled portfolios keep intraday data independent.</p>
    <button className="button primary" disabled={busy} onClick={()=>void save()}>
      Save overnight settings</button>
  </section>;
}
