import { useCallback, useEffect, useState } from 'react';
import { nextNseSession } from './api';
import type { NseNextSession } from './types';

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
    const clockTimer = window.setInterval(() => setNow(Date.now()), 30 * 1000);
    return () => { window.clearInterval(refreshTimer); window.clearInterval(clockTimer); };
  }, [reload]);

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
  const label = ongoing ? 'NSE CASH SESSION IN PROGRESS' : 'NEXT NSE CASH TRADING SESSION';
  const verified = result?.status === 'VERIFIED';
  const sourceTime = result?.calendar_retrieved_at;

  return <section className="card next-session-card" aria-label="Next NSE cash market session">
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
          {verified ? 'Exchange schedule verified' : result?.status === 'PROVISIONAL' ? 'Provisional schedule'
            : 'Not verified'}
        </span>
        {session && <strong className="next-session-countdown">{ongoing
          ? 'Scheduled close in ' + until(session.end_at, now)
          : 'Starts in ' + until(session.start_at, now)}</strong>}
        <button className="button" type="button" disabled={loading}
          onClick={() => { void reload(true); }}>{loading ? 'Checking…' : 'Refresh calendar'}</button>
      </div>
    </div>
    <div className="next-session-source">
      {session && <span>Source: <a href={session.source_url} target="_blank"
        rel="noreferrer noopener">{session.source}</a></span>}
      <span>{sourceTime ? 'Calendar fetched ' + clock(sourceTime)
        : 'No recent broker-calendar fetch'}</span>
      <span>{result?.calendar_health || (error ? 'FETCH_ERROR' : 'CHECKING')}</span>
      <span>Calendar display only · paper-trading eligibility remains unchanged</span>
    </div>
    {error && <p className="next-session-warning" role="status">{error}</p>}
    {result?.warning && <p className="next-session-smallprint">{result.warning}</p>}
  </section>;
}
