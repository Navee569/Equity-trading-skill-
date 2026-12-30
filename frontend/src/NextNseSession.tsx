import { useCallback, useEffect, useState } from 'react';
import { nextNseSession, currentNseExecutionStatus } from './api';
import type { NseNextSession, NseLiveExecutionStatus } from './types';

const clock = (value: string) => new Intl.DateTimeFormat('en-IN', {
  weekday: 'long', day: 'numeric', month: 'short', year: 'numeric',
  hour: 'numeric', minute: '2-digit', hour12: true,
  timeZone: 'Asia/Kolkata',
}).format(new Date(value));

const shortClock = (value: string) => new Intl.DateTimeFormat('en-IN', {
  hour: 'numeric', minute: '2-digit', hour12: true, timeZone: 'Asia/Kolkata',
}).format(new Date(value));

function until(value: string, now: number) {
  const seconds = Math.max(0, Math.ceil((new Date(value).getTime() - now) / 1000));
  const days = Math.floor(seconds / 86400);
  const hours = Math.floor((seconds % 86400) / 3600);
  const minutes = Math.ceil((seconds % 3600) / 60);
  return [days && (days + 'd'), hours && (hours + 'h'), minutes + 'm'].filter(Boolean).join(' ');
}

export default function NextNseSession({ token }: { token: string }) {
  const [result, setResult] = useState<NseNextSession | null>(null);
  const [runtime, setRuntime] = useState<NseLiveExecutionStatus | null>(null);
  const [runtimeCheckUnavailable, setRuntimeCheckUnavailable] = useState(false);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);
  const [now, setNow] = useState(() => Date.now());

  const reload = useCallback(async (force = false) => {
    setLoading(true);
    try {
      const next = await nextNseSession(token, force);
      setResult(next);
      setError('');
    } catch {
      setResult(null);
      setError('Session lookup unavailable. No unverified time will be shown.');
    } finally {
      setLoading(false);
    }
  }, [token]);

  useEffect(() => {
    void reload();
    const refreshTimer = window.setInterval(() => { void reload(); }, 15 * 60 * 1000);
    const clockTimer = window.setInterval(() => setNow(Date.now()), 5 * 1000);
    return () => { window.clearInterval(refreshTimer); window.clearInterval(clockTimer); };
  }, [reload]);

  // The session watcher is independent of the much slower published-calendar
  // refresh. Never present a stale network response as live authorization.
  useEffect(() => {
    let mounted = true;
    let checking = false;
    const check = async () => {
      // Avoid overlapping polls: a slow old response must not overwrite a
      // newer live-session proof and make the status chip flicker.
      if (checking) return;
      checking = true;
      try {
        const next = await currentNseExecutionStatus(token);
        if (mounted) {
          setRuntime(next);
          setRuntimeCheckUnavailable(false);
        }
      } catch {
        // Keep the last proof only for its existing 40-second validity window.
        // A failed poll is a transport problem, not proof the market closed.
        if (mounted) setRuntimeCheckUnavailable(true);
      } finally {
        checking = false;
      }
    };
    void check();
    const id = window.setInterval(() => { void check(); }, 15000);
    return () => { mounted = false; window.clearInterval(id); };
  }, [token]);

  // Re-query promptly at the end of a session instead of showing a past
  // session for the next 15-minute calendar refresh cycle.
  useEffect(() => {
    if (!result?.session) return;
    const end = new Date(result.session.end_at).getTime();
    if (now >= end && now - end < 65_000) void reload();
  }, [now, result?.session?.end_at, reload]);

  const session = result?.session;
  const ongoing = Boolean(session && new Date(session.start_at).getTime() <= now &&
    now < new Date(session.end_at).getTime());
  const label = ongoing ? 'NSE CASH · IN SESSION' : 'NEXT NSE CASH SESSION';
  const verified = result?.status === 'VERIFIED';
  const special = session?.kind === 'SPECIAL';
  const execution = result?.execution_authorization;
  // A 15-second polling loop can stall in a background tab. The browser must
  // independently revoke stale "LIVE" display claims, just like the backend.
  const proofMs = runtime?.observed_at ? Date.parse(runtime.observed_at) : NaN;
  const proofAgeMs = now - proofMs;
  const openMs = runtime?.continuous_start_at ? Date.parse(runtime.continuous_start_at) : NaN;
  const closeMs = runtime?.continuous_end_at ? Date.parse(runtime.continuous_end_at) : NaN;
  // Revoke the visible LIVE label at the exchange-approved closing instant,
  // even if the last API/SSE response has not yet expired.
  const liveVerified = runtime?.status === 'VERIFIED_CONTINUOUS_CASH_WINDOW' &&
    runtime.market_status === 'NORMAL_OPEN' &&
    Number.isFinite(proofMs) && proofAgeMs >= 0 && proofAgeMs <= 40000 &&
    Number.isFinite(openMs) && Number.isFinite(closeMs) &&
    now >= openMs && now < closeMs;
  const proofStale = Boolean(runtime?.observed_at &&
    (!Number.isFinite(proofMs) || proofAgeMs < 0 || proofAgeMs > 40000));
  const liveStatusLabel = liveVerified ? 'Live window verified'
    : runtimeCheckUnavailable ? 'Live status check unavailable'
      : proofStale ? 'Live status proof stale'
        : runtime ? 'Live window not verified / closed' : 'Checking live status';
  const sourceTime = result?.calendar_retrieved_at;

  return <section className="card next-session-card compact-session" aria-label="NSE cash market timing">
    <div className="next-session-main">
      <div>
        <span className="eyebrow">{label}</span>
        <h2>{session ? clock(session.start_at) : (loading ? 'Checking official market calendar…' : 'Schedule unavailable')}</h2>
        <p className="hint">{session
          ? shortClock(session.start_at) + ' – ' + shortClock(session.end_at) +
            ' IST · ' + (session.kind === 'SPECIAL' ? 'SPECIAL SESSION' : 'Regular NSE cash session') +
            (ongoing ? ' · Currently within scheduled trading hours' : '')
          : 'No authoritative upcoming session could be established. Do not assume the next weekday is open.'}</p>
        {session?.notice && <p className="next-session-note">{session.notice}</p>}
        {session?.source_conflict && <p className="next-session-warning">
          Calendar sources disagree on this date. Confirm the exchange circular before relying on this time.
        </p>}
      </div>
      <div className="next-session-actions">
        <span className={'pill ' + (verified ? 'positive' : 'muted')}>
          {verified ? 'Schedule cross-checked (display only)' : result?.status === 'PROVISIONAL' ? 'Provisional schedule'
            : 'Not verified'}
        </span>
        <span className={'next-session-live-chip ' + (liveVerified ? 'verified' : 'unverified')}
          role="status" aria-label="Current NSE continuous market status">
          {liveStatusLabel}</span>
        {session && <strong className="next-session-countdown">{ongoing
          ? 'Scheduled close in ' + until(session.end_at, now)
          : 'Starts in ' + until(session.start_at, now)}</strong>}
        <button className="button" type="button" disabled={loading}
          onClick={() => { void reload(true); }}>{loading ? 'Checking…' : 'Refresh calendar'}</button>
      </div>
    </div>
    <p className="next-session-safetyline">Calendar timing is display-only; paper execution requires separately verified live exchange status and stock checks.</p>
    <details className="next-session-details">
      <summary>Exchange verification, sources and circulars{result?.crosscheck?.nse_circulars.notices?.length ? ` · ${result.crosscheck.nse_circulars.notices.length} notices` : ''}</summary>
    <div className={'next-session-live ' + (
      liveVerified ? 'verified' : 'unverified')}
      role="status" aria-label="Live NSE exchange session verification">
      <strong>{liveVerified
        ? 'NSE CONTINUOUS CASH SESSION — LIVE STATUS VERIFIED'
        : runtimeCheckUnavailable
          ? 'NSE LIVE STATUS CHECK TEMPORARILY UNAVAILABLE'
          : proofStale
            ? 'NSE LIVE SESSION PROOF STALE'
            : 'NSE LIVE EXECUTION WINDOW — NOT VERIFIED / CLOSED'}</strong>
      <span>{liveVerified
        ? 'Paper trading may be evaluated inside the verified continuous window. Individual stock eligibility, fresh broker quotes, completed candles and book depth are still required for simulated fills.'
        : runtimeCheckUnavailable
          ? 'The latest status request failed. The last proof remains usable only until it reaches the 40-second freshness limit; no paper fill is authorized after that.'
          : proofStale
            ? 'The exchange proof is older than 40 seconds or has an invalid timestamp. Paper fill authorization stays unavailable until a fresh check succeeds.'
        : 'No paper fill is authorized by the current exchange-status proof. Missing status, closure, API failures and auction periods are blocked.'}</span>
      {runtime?.observed_at && <small>Exchange proof checked: {clock(runtime.observed_at)}
        {runtime.session_kind ? ' · ' + runtime.session_kind + ' session' : ''}
      </small>}
    </div>
    <div className={'next-session-execution ' + (special ? 'special' : '')}
      role={special ? 'alert' : 'status'} aria-label="NSE execution authorization status">
      <strong>{special
        ? 'SPECIAL SESSION — EXECUTION NOT AUTHORIZED BY CALENDAR'
        : 'CALENDAR DISPLAY ONLY — EXECUTION NOT AUTHORIZED'}</strong>
      <span>{execution?.message ||
        'Session lookup is unavailable. This calendar does not authorize paper or live orders.'}</span>
      {special && <small>
        Exchange timing is not security-specific approval.
        {session?.security_timing_scope === 'NON_CAS_REFERENCE'
          ? ' NSE 2026 Muhurat non-CAS continuous trading ends at 3:30 PM IST, while CAS securities end at 3:15 PM IST.'
          : ' Individual securities and trading phases may have different hours.'}
        {' '}Special-session paper execution remains subject to separate exchange
        and instrument checks.
      </small>}
    </div>
    <div className="next-session-source">
      {session && <span>Annual source: <a href={session.source_url} target="_blank"
        rel="noreferrer noopener">{session.source}</a></span>}
      <span>{sourceTime ? 'Annual calendar fetched ' + clock(sourceTime)
        : 'No recent annual-calendar fetch'}</span>
      <span>Annual: {result?.calendar_health || (error ? 'FETCH_ERROR' : 'CHECKING')}</span>
      <span>Calendar display only · paper-trading eligibility remains unchanged</span>
    </div>
    <div className="next-session-verifications">
      <div>
        <strong>Upstox date-specific NSE timing</strong>
        <span>{result?.crosscheck
          ? result.crosscheck.date_timings.state + ' · ' + result.crosscheck.date_timings.health
          : 'NOT_CHECKED'}</span>
        {result?.crosscheck?.date_timings.checked_at &&
          <small>Checked: {clock(result.crosscheck.date_timings.checked_at)}</small>}
        {result?.crosscheck?.date_timings.source_url && <a
          href={result.crosscheck.date_timings.source_url} target="_blank"
          rel="noopener noreferrer">View source</a>}
      </div>
      <div>
        <strong>Official NSE circulars monitor</strong>
        <span>{result?.crosscheck
          ? result.crosscheck.nse_circulars.state + ' · ' + result.crosscheck.nse_circulars.health
          : 'NOT_CHECKED'}</span>
        {result?.crosscheck?.nse_circulars.checked_at &&
          <small>Checked: {clock(result.crosscheck.nse_circulars.checked_at)}</small>}
        {result?.crosscheck?.nse_circulars.source_url && <a
          href={result.crosscheck.nse_circulars.source_url} target="_blank"
          rel="noopener noreferrer">NSE announcements</a>}
      </div>
    </div>
    {!!result?.crosscheck?.date_timings.revisions?.length &&
      <p className="next-session-warning" role="status">
        NSE date-specific timings changed or disagreed with the annual calendar:
        {result.crosscheck.date_timings.revisions.map(x => ' ' + x.date + ': ' + x.reason).join('; ')}
      </p>}
    {!!result?.crosscheck?.nse_circulars.notices?.length && <div
      className="next-session-circular-alert" role="status">
      <strong>NSE circulars that may affect upcoming sessions — review the full circular</strong>
      <ul>{result.crosscheck.nse_circulars.notices.map(x =>
        <li key={x.url}><a href={x.url} target="_blank"
          rel="noreferrer noopener">{x.title}</a> <small>Published {clock(x.published_at)}</small></li>)}</ul>
      <small>Headlines alone do not establish approved session times.</small>
    </div>}
    {error && <p className="next-session-warning" role="status">{error}</p>}
    {result?.warning && <p className="next-session-smallprint">{result.warning}</p>}
    </details>
  </section>;
}
