# Dynamic NSE cash-session monitoring and PAPER-only execution

## Scope

The session watcher can recognize a verified **regular** or **special**
continuous-trading NSE cash session. Paper engines may evaluate eligible
positions and simulated BUY/SELL orders during the window only when fresh
authenticated exchange status and separate per-ticker execution data exist.

**This project has NO real-money order endpoint or brokerage order routing.**
It does not authorize or simulate closing-auction, block-deal or pre-open fills.

## Data sources and fail-closed conditions

- Upstox `GET /v2/market/timings/YYYY-MM-DD` provides exact-date NSE hours.
- The existing annual Upstox holiday calendar and NSE official RSS crosscheck
  provide calendar confidence. Any disagreement or source outage degrades the
  schedule, blocking the runtime's verified execution window.
- Upstox `GET /v2/market/status/NSE` requires a valid Upstox Analytics token
  and must return `NORMAL_OPEN`. The watcher checks NSE identity, market-date
  and market-status transition timestamps. PRE_OPEN, CLOSE and CAS auction
  phases never grant a continuous-trading window.
- The watcher polls every 15 seconds; proof is discarded if older than 40
  seconds. The scan, entry, broker fill and protective monitors independently
  re-evaluate the proof and local market-hour boundaries.
- A *scheduled* special session is not enough. If Upstox is unreachable, an
  expected Sunday opening is **blocked**, even if the dashboard knows the
  official Muhurat timing.
- An exchange-wide open status does not verify an individual security's
  tradability. Fresh broker-specific quote, valid orderbook depth, completed
  candles, account/risk checks and volume caps remain mandatory. Auction and
  instrument-specific eligibility require a separate future extension.
- Continuous paper trades end conservatively before CAS: 15:15 IST on
  ordinary sessions and the pinned 2026 Muhurat; date-specific future
  special sessions without an instrument-specific CAS clock reserve the final
  15 minutes and cannot simulate fills then.

## Operation

`python -m india_trader session-runtime run --interval 15` runs the independent
session watcher. Docker Compose includes the `session_runtime` service, sharing
the trader state volume. It must run even when the AI committee is down.

`python -m india_trader session-runtime status` displays the last watcher
result. A missing/expired proof is a normal nonzero result outside the market
or during an outage; do not interpret it as approval.

`GET /api/market/next-session` remains calendar **display only**.
`GET /api/market/execution-status` is an authenticated read-only status
display. A VERIFIED label means the **exchange-wide continuous paper-check
window**, not approval for a specific stock or a guarantee of execution.

## Validation

Synthetic fixtures test: regular hours, weekend Muhurat, future-year weekend
opening, unexpected closures, wrong exchange responses, stale proof, CAS
phases, missing token, network outage, EOD handoff, Swing and Positional
paper protective SELLs. Original Intraday, Swing, Positional and accounting
regression suites must also pass. **Live Upstox/FYERS and Google Cloud VM
integration tests remain required before production reliance**.

The session gate intentionally preserves historical deterministic paper
replays with injected clocks. The real current market date requires an
authenticated, fresh exchange-status proof; a historical fixture clock is
not interpreted as the actual current market.

Conservative implementation note: Intraday ORB/entry strategy configurations
and individual instrument CAS rules may restrict executions on very short
or unusually late special sessions. Such sessions must show no permission,
not fabricate a trade. Calendar discovery and instrument fill eligibility
are different claims.

## Additional acceptance: broker data adapter and ORB alignment

A verified market-open watcher is not enough if the real broker-data adapter
still assumes every NSE session begins at 09:15 IST. The adapter now derives
the watcher state root from the shared market-stream cache (or an explicit root),
and validates live NSE broker quotes and 1-/5-minute candles against that
session's verified start/end. The opening completed bar must match the verified
session opening. Five-minute bar alignment is relative to the session opening,
including unusual minute offsets, rather than assuming 09:15.

The ORB scanner now anchors its first bar, gap checks and completed opening
range to the actual verified NSE cash session. Cached broker market-open
results cannot outlive an expired watcher proof or the approved continuous
closing instant. The browser also expires its LIVE label at the verified
continuous close, independent of its polling and SSE freshness.

**Evidence scope:** deterministic synthetic-data acceptance is tested in
`tests/test_live_special_session_data_integration.py`. Production readiness
still requires authenticated live Upstox NSE market-status/timing checks, live
per-ticker quote/candle/depth integration, special-session calendar amendments,
and a supervised Google Cloud VM paper-only dry run. Exchange-wide proof never
proves instrument-specific CAS eligibility or guarantees any paper fill.

## Independent watcher liveness and protective readiness

The container watcher healthcheck uses `session-runtime health`, which checks
that the read-only watcher has written a well-formed, current heartbeat within
75 seconds. This is **not** proof that any market is open. The existing
`session-runtime status` command still fails whenever exchange permission is
missing. Docker therefore treats an actively polling watcher as healthy on
holidays, during auctions and after the close, without claiming any trade
permission.

Swing and Positional protective-monitor readiness now marks an expected NSE
session as DEGRADED if exchange evidence is missing. It consults the watcher's
verified calendar window for special days and conservative weekday reference
hours for ordinary dates. A `MARKET_CLOSED` monitor heartbeat during an
announced session must not become `READY_OFF_SESSION` because the exchange
proof expired. These are alert/health checks only, never alternate order gates.

Future special sessions unknown to *all* connected sources cannot be promised
or inferred. Upstox and the NSE RSS checker remain external dependencies;
automatically interpreting every circular amendment and verifying individual
security-level CAS eligibility are **not supported**, and such uncertainty
must continue to block unsafe paper execution.
