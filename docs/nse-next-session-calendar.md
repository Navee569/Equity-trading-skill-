# NSE next-session dashboard calendar

Read-only feature. Does not change ORB, Swing, Positional, order eligibility,
trading_day(), exchange holidays in the execution engine, or paper fills.

## Reliable schedule inputs

1. Fetch the published Upstox `/v2/market/holidays` feed at most every
   two hours per active dashboard backend. Use an authorized read-only
   Upstox analytics credential when configured; no order credentials or
   transaction endpoints.
2. Parse its NSE equity `open_exchanges` session start/end timestamps and
   `closed_exchanges`, including `SPECIAL_TIMING` and weekend sessions.
   A per-exchange shutdown overrides an ordinary-weekday assumption.
3. For Sunday 8 November 2026 specifically, retain the published
   **NSE Capital Market circular NSE/CMTR/76941 (19 October 2026)**
   as an official backstop for the Muhurat continuous session:
   **14:20–15:30 IST**, with closing-auction securities leaving continuous
   trading at 15:15 IST. The circular itself is linked in the UI:
   https://nsearchives.nseindia.com/content/circulars/CMTR76941.pdf
4. When the Upstox calendar is unreachable, the already-published 2026 NSE
   holidays supply a provisional ordinary-weekday baseline. Never extend
   a 2026-only fallback into 2027, invent dates, or claim a fresh check.
   Conflicts with the official special circular are flagged as provisional
   and shown to the user.
5. Backend authenticated GET: `/api/market/next-session`.
   The query `?refresh=true` requests a throttled refresh. UI refreshes
   every 15 minutes plus on session end; no external network calls are
   performed by the 5-second snapshot/SSE stream.

## UX and constraints

- Banner on all authenticated dashboard tabs, including mobile.
- Full date, local start/end and countdown, NORMAL/SPECIAL, source link,
  last successful broker-calendar fetch and provisional/verified state.
- Special-session submarkets can have different timing (CAS, IPO, illiquid
  auction). Displayed cash continuous hours are **not** a guarantee that
  an individual symbol is continuously tradable.
- **Display only**. Existing scanner and paper monitoring conservatively
  reject special sessions. Operating special-session order execution would
  be a separate code/QA scope, never silently enabled by the banner.
- Exchange schedules can be amended/cancelled at short notice. The dashboard
  cannot guarantee notification of an NSE circular before its provider feed
  updates; if external information is unavailable it labels that limitation.

## CI

`python -m unittest discover -s tests -v`
`python -m compileall -q india_trader`
`cd frontend && npm run build`
`docker compose -f compose.yaml config -q`
`docker compose -f compose.yaml -f compose.postgres.yaml config -q`

Tests cover official 2026 Muhurat, special weekends, holiday override,
source disagreement, offline/outdated data, API authentication, caching and
calendar rollover. Live Upstox token and VM checks remain deferred.
