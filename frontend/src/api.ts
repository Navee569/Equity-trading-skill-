import type { Snapshot, NseNextSession, NseLiveExecutionStatus, StrategyComparisonReview } from './types';

export async function currentNseExecutionStatus(token: string): Promise<NseLiveExecutionStatus> {
  const response = await fetch('/api/market/execution-status', {
    headers: { Authorization: `Bearer ${token}` }, cache: 'no-store',
  });
  if (!response.ok) throw new Error('Exchange execution status is unavailable');
  return response.json() as Promise<NseLiveExecutionStatus>;
}


export async function nextNseSession(token: string, refresh = false): Promise<NseNextSession> {
  const response = await fetch('/api/market/next-session' + (refresh ? '?refresh=true' : ''), {
    headers: { Authorization: `Bearer ${token}` }, cache: 'no-store',
  });
  if (!response.ok) throw new Error(response.status === 401
    ? 'Dashboard access required' : 'Exchange calendar source unavailable');
  return response.json() as Promise<NseNextSession>;
}


function headers(token: string): HeadersInit {
  return { Authorization: `Bearer ${token}` };
}

export async function changeDashboardKey(token: string, newKey: string): Promise<void> {
  const response = await fetch('/api/dashboard/access-key', {
    method: 'PUT', headers: { ...headers(token), 'Content-Type': 'application/json' },
    body: JSON.stringify({ new_key: newKey }),
  });
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    throw new Error(body.detail || 'Could not change dashboard key');
  }
}

export async function dashboardKeyStatus(token: string): Promise<{ editable: boolean; source: string }> {
  const response = await fetch('/api/dashboard/access-key', { headers: headers(token), cache: 'no-store' });
  if (!response.ok) throw new Error('Could not check dashboard key settings');
  return response.json();
}

export async function strategyComparison(token: string, signal?: AbortSignal): Promise<StrategyComparisonReview> {
  const response = await fetch('/api/strategy-comparison', {
    headers: headers(token), cache: 'no-store', signal,
  });
  if (!response.ok) throw new Error(response.status === 401
    ? 'Dashboard access required' : 'Comparison observation unavailable');
  return response.json() as Promise<StrategyComparisonReview>;
}

export async function overview(token: string): Promise<Snapshot> {
  const response = await fetch('/api/overview', { headers: headers(token), cache: 'no-store' });
  if (!response.ok) throw new Error(response.status === 401 ? 'Access key not accepted' : 'Dashboard unavailable');
  return response.json() as Promise<Snapshot>;
}

export async function saveSettings(token: string, section: string, payload: unknown): Promise<string> {
  const response = await fetch(`/api/settings/${section}`, {
    method: 'PUT',
    headers: { ...headers(token), 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  const result = await response.json() as { detail?: string; restart_workers?: boolean };
  if (!response.ok) throw new Error(result.detail || 'Could not save settings');
  return result.restart_workers ? 'Saved. Restart the affected background worker to apply it.' : 'Saved.';
}

export async function setEntryHalt(token: string, halted: boolean): Promise<string> {
  const response = await fetch('/api/controls/entry-halt', {
    method: 'PUT',
    headers: { ...headers(token), 'Content-Type': 'application/json' },
    body: JSON.stringify({ halted, reason: halted ? 'Dashboard emergency stop' : 'Dashboard resumed entries' }),
  });
  const result = await response.json() as {
    detail?: string; status?: string;
    entry_revocation?: { unresolved_ledger_errors?: string[] };
  };
  if (!response.ok) throw new Error(result.detail || 'Could not update entry stop');
  if (result.status === 'REVOCATION_INCOMPLETE') return (
    'Entry HALT persisted, but some BUY cancellations could not be confirmed (' +
    (result.entry_revocation?.unresolved_ledger_errors||[]).join(', ') +
    '). Review ledger status; no new BUYs should be allowed while halted.');
  return halted
    ? 'New paper BUYs halted. Outstanding Intraday, Swing and Positional BUY remainders revoked; protective SELLs stay active.'
    : 'New paper BUYs resumed; previously cancelled batches and orders are NOT restored.';
}

export interface CredentialState {
  configured: boolean;
  source: string;
  ui_managed: boolean;
  status: string;
  expiry_at: string | null;
  expiry_known: boolean;
  eligible_for_probe: boolean;
  warning: boolean;
  auth_status: string;
  last_auth_check_at: string | null;
}

export async function credentialStatus(token: string): Promise<Record<'upstox' | 'fyers', CredentialState>> {
  const response = await fetch('/api/credentials', { headers: headers(token), cache: 'no-store' });
  if (!response.ok) throw new Error('Credential status unavailable');
  const result = await response.json() as { providers: Record<'upstox' | 'fyers', CredentialState> };
  return result.providers;
}

export async function saveCredential(token: string, provider: 'upstox' | 'fyers', payload: unknown): Promise<CredentialState> {
  const response = await fetch(`/api/credentials/${provider}`, {
    method: 'PUT', headers: { ...headers(token), 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  const result = await response.json() as { detail?: string; effective?: CredentialState };
  if (!response.ok || !result.effective) throw new Error(result.detail || 'Could not save credential');
  return result.effective;
}

export async function removeCredential(token: string, provider: 'upstox' | 'fyers'): Promise<CredentialState> {
  const response = await fetch(`/api/credentials/${provider}`, { method: 'DELETE', headers: headers(token) });
  const result = await response.json() as { detail?: string; effective?: CredentialState };
  if (!response.ok || !result.effective) throw new Error(result.detail || 'Could not remove credential');
  return result.effective;
}

export type AIProviderName = 'gemini' | 'groq' | 'mistral';
export interface AIKeyStatus { configured: boolean; source: string; ui_managed: boolean; status: string;
  last_success_at: string | null; last_error_category: string | null }
export interface AIModel { id: string; context: number | null; structured_output: string;
  free_tier: string; reasoning_options: string[] }

export async function aiKeyStatus(token: string): Promise<Record<AIProviderName, AIKeyStatus>> {
  const response = await fetch('/api/ai-providers', { headers: headers(token), cache: 'no-store' });
  if (!response.ok) throw new Error('AI provider status unavailable');
  return (await response.json() as { providers: Record<AIProviderName, AIKeyStatus> }).providers;
}
export async function saveAIKey(token: string, provider: AIProviderName, key: string): Promise<AIKeyStatus> {
  const response = await fetch(`/api/ai-providers/${provider}/key`, { method: 'PUT',
    headers: { ...headers(token), 'Content-Type': 'application/json' }, body: JSON.stringify({ key }) });
  const result = await response.json() as { status?: AIKeyStatus; detail?: string };
  if (!response.ok || !result.status) throw new Error(result.detail || 'AI key could not be saved');
  return result.status;
}
export async function removeAIKey(token: string, provider: AIProviderName): Promise<AIKeyStatus> {
  const response = await fetch(`/api/ai-providers/${provider}/key`, { method: 'DELETE', headers: headers(token) });
  const result = await response.json() as { status?: AIKeyStatus; detail?: string };
  if (!response.ok || !result.status) throw new Error(result.detail || 'AI key could not be removed');
  return result.status;
}
export async function aiModels(token: string, provider: AIProviderName): Promise<AIModel[]> {
  const response = await fetch(`/api/ai-providers/${provider}/models`, { headers: headers(token), cache: 'no-store' });
  const result = await response.json() as { models?: AIModel[]; detail?: string };
  if (!response.ok || !result.models) throw new Error(result.detail || 'Model list unavailable');
  return result.models;
}
export async function testAIModel(token: string, provider: AIProviderName, model: string,
  reasoning: string, free_tier_confirmed: boolean): Promise<void> {
  const response = await fetch(`/api/ai-providers/${provider}/test`, { method: 'POST',
    headers: { ...headers(token), 'Content-Type': 'application/json' },
    body: JSON.stringify({ model, reasoning, free_tier_confirmed }) });
  if (!response.ok) throw new Error((await response.json() as { detail?: string }).detail || 'AI model test failed');
}
export async function startPaperPortfolio(token: string, capital: number): Promise<string> {
  const response = await fetch('/api/paper-portfolios', { method: 'POST',
    headers: { ...headers(token), 'Content-Type': 'application/json' },
    body: JSON.stringify({ initial_capital_inr: capital, confirmation: 'START NEW PAPER PORTFOLIO',
      request_id: crypto.randomUUID() }) });
  const result = await response.json() as { id?: string; detail?: string };
  if (!response.ok || !result.id) throw new Error(result.detail || 'Could not start a new paper portfolio');
  return result.id;
}
export async function archivedPaperPortfolio(token: string, id: string): Promise<{ manifest: {id: string; order_count: number;
  trade_count: number}; report: { balance: {cash_inr: number}; realized_pnl_inr: number;
    trade_history: { ticker: string; closed_at: string; net_pnl_inr: number; quantity: number }[];
    order_statuses: Record<string, number>; daily: { date: string; total_modeled_charges_inr: number }[] } }> {
  const response = await fetch(`/api/paper-portfolios/${encodeURIComponent(id)}`, { headers: headers(token) });
  if (!response.ok) throw new Error('Archived portfolio unavailable');
  return response.json();
}

export async function pushPublicKey(token: string): Promise<string> {
  const response = await fetch('/api/push/key', { headers: headers(token), cache: 'no-store' });
  const result = await response.json() as { public_key?: string; detail?: string };
  if (!response.ok || !result.public_key) throw new Error(result.detail || 'Background alerts unavailable');
  return result.public_key;
}

export async function pushStatus(token: string): Promise<{ devices: number; available: boolean; worker_status: string }> {
  const response = await fetch('/api/push/status', { headers: headers(token), cache: 'no-store' });
  if (!response.ok) throw new Error('Background alert status unavailable');
  return response.json();
}

export async function registerPush(token: string, subscription: PushSubscription): Promise<void> {
  const response = await fetch('/api/push/subscriptions', {
    method: 'POST', headers: { ...headers(token), 'Content-Type': 'application/json' },
    body: JSON.stringify(subscription.toJSON()),
  });
  if (!response.ok) {
    const result = await response.json() as { detail?: string };
    throw new Error(result.detail || 'Could not register this browser');
  }
}

export async function unregisterPush(token: string, endpoint: string): Promise<void> {
  const response = await fetch('/api/push/subscriptions', {
    method: 'DELETE', headers: { ...headers(token), 'Content-Type': 'application/json' },
    body: JSON.stringify({ endpoint }),
  });
  if (!response.ok) throw new Error('Could not remove this browser');
}

export async function streamSnapshots(
  token: string,
  onSnapshot: (value: Snapshot) => void,
  signal: AbortSignal,
): Promise<void> {
  const response = await fetch('/api/stream', { headers: headers(token), signal, cache: 'no-store' });
  if (!response.ok || !response.body) throw new Error('Live updates unavailable');
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let boundary = buffer.indexOf('\n\n');
      while (boundary >= 0) {
        const event = buffer.slice(0, boundary);
        buffer = buffer.slice(boundary + 2);
        const data = event.split('\n').find((line) => line.startsWith('data: '));
        if (event.includes('event: snapshot') && data) {
          try { onSnapshot(JSON.parse(data.slice(6)) as Snapshot); } catch { /* one bad event is ignored */ }
        }
        boundary = buffer.indexOf('\n\n');
      }
    }
  } finally {
    reader.releaseLock();
  }
}


export async function initializeOvernight(
  token:string,strategy:'swing'|'positional',capital:number,
): Promise<void> {
  const response=await fetch('/api/overnight/'+strategy+'/init',{
    method:'POST',headers:{...headers(token),'Content-Type':'application/json'},
    body:JSON.stringify({confirmation:'CREATE OVERNIGHT PAPER ACCOUNT',
                         initial_capital_inr:capital}),
  });
  if(!response.ok){
    const result=await response.json() as {detail?:string};
    throw new Error(result.detail||'Overnight paper account unavailable');
  }
}
export async function cancelPendingOvernightBuys(
  token:string, strategy:'swing'|'positional',
): Promise<{status:string;cancelled_pending_buys:number;
  cancelled_remaining_shares:number;newly_blocked_entry_ids:number;
  staged_buy_actions_observed:number;audit_recorded:boolean}> {
  const response=await fetch('/api/overnight/'+strategy+'/cancel-buys',{
    method:'POST',headers:{...headers(token),'Content-Type':'application/json'},
    body:JSON.stringify({confirmation:'CANCEL PENDING PAPER BUYS'}),
  });
  const result=await response.json() as {detail?:string;status:string;
    cancelled_pending_buys:number;cancelled_remaining_shares:number;
    newly_blocked_entry_ids:number;staged_buy_actions_observed:number;
    audit_recorded:boolean};
  if(!response.ok) throw new Error(result.detail||'Paper BUY cancellation incomplete');
  return result;
}

export async function cancelOvernightBatch(
  token:string,strategy:'swing'|'positional',batchId:string,
): Promise<void> {
  const response=await fetch('/api/overnight/'+strategy+'/cancel',{
    method:'POST',headers:{...headers(token),'Content-Type':'application/json'},
    body:JSON.stringify({batch_id:batchId,reason:'USER_WITHDREW'}),
  });
  if(!response.ok){
    const result=await response.json() as {detail?:string};
    throw new Error(result.detail||'Cannot cancel staged batch');
  }
}
