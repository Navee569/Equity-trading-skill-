# Upstox V3 Full-only NSE Universe Rotation and Latency (PAPER-ONLY)

## Operational design

One independent `market_stream` Docker service owns **one Upstox Full-mode
WebSocket**, with at most **2,000 concurrently requested instrument keys**.
It uses the existing official NSE EQ universe file (`trader/universe.txt`,
each row `TICKER.NS|Company|INXXXXXXXXXX`). A separate
`universe_refresh` service downloads the complete exchange EQ master
daily, validates every ticker and ISIN, and atomically replaces the file
on success. Both the scanner and Full stream use the same shared volume.
The stream reloads the verified master after a file change and recalculates
the entire rotating plan. It rotates through the **actual complete**
universe in deterministic Full-mode pages. If the official universe
has 5,000 names and there are zero permanent watches, pages are
2,000 + 2,000 + 1,000. A smaller or larger verified NSE universe produces
the matching number of pages without truncating to 5,000.

For an open position, the earliest **paper BUY fill / position opened_at**
across Intraday, Swing and Positional paper ledgers controls FIFO protection.
Duplicate tickers shared by more than one strategy consume **one** slot.
Up to **1,000 distinct held/pending-SELL tickers** are pinned across every
page. Once fully closed and no protective SELL remains, the freed slot goes
to the oldest waiting held ticker. If holdings exceed 1,000, excess
positions are explicitly labeled **UNPROTECTED_ROTATIONAL** in the dashboard.
This is an important risk; no fill or protection guarantee is implied.

Verified pending BUYs, staged next-session Swing/Positional BUYs and
scanner-qualified Intraday candidate tickers also receive a bounded
entry-watch priority (64 at most) without evicting FIFO protected positions.
These watches use additional Full-mode slots and reduce the rotating width.
Every received Full-mode quote can be used as an advisory price-event
screen. The existing scanner still requires independently verified,
completed broker candles, depth and risk checks before paper-entry
consideration. Swing and Positional historical screening remain separate
and unchanged.

The executor and protective monitors are **paper-only**. No live order
endpoint is ever called. All live executions in this document are modeled
simulated fills, not actual broker trades.

### Automatic session and reliability rules

- A stream runs **only in a fresh, date-specific, Upstox-verified continuous
  NSE cash session** (including a verified special session).
- When market closed / proof stale / credentials invalid / ledger invalid,
  streaming fails closed, rather than pretending live data exists.
- Unsubscribe obsolete rotating keys before subscribing new keys.
  All changes are made on the socket-owning loop. Protected keys remain
  subscribed. Reconnects replay the current first page with protected
  priorities.
- A failed subscription command invalidates the current page and
  disconnects/retries. A successful SDK method return is only a **request
  sent**; it is not an Upstox acknowledgement.
- Rotating stocks are blind between visits; even a 5-second dwell cannot
  guarantee no breakout is missed. Broker timestamps, partial updates
  and network conditions must be measured during real NSE hours.
- More than 1,000 open held tickers is a **protection capacity warning**,
  not normal uninterrupted risk monitoring. The project’s separate
  risk limits and historical-data requirements are not weakened.

### Latency dashboard (Dashboard and Scanner)

Live read-only files in the shared trader volume:

- `trader/state/market-stream-latency.json` (bounded rolling 256 samples)
- `trader/state/market-full-rotation.json` (bounded advisory Full observations)
- `trader/state/market-stream-quotes.json` (up to 1,064 pinned/watch quotes)

Display metrics in **milliseconds**: latest, P50, P95, P99 for:

1. `trade_to_callback_ms` — exchange last-trade timestamp to local callback
   clock. Includes quote publication delay, network, and clock skew. **Not
   pure network RTT.**
2. `mode_command_ms` — elapsed local time to send unsubscribe and subscribe
   commands. SDK method return is **not a broker confirmation**.
3. `switch_to_first_full_quote_ms` — time from subscription request start
   until the first validated Full depth quote for each new ticker. **Not
   guaranteed time until the entire page is ready.**

The dashboard also shows active page, number requested, actually observed,
total universe, FIFO protected slots, rotational capacity and overflow.
No observed tick means **unavailable**, not zero latency. Closed markets
and stale telemetry blank the metrics. Never display a synthetic quote as
a live measurement.

### Deployment

Bootstrap the full EQ master using the existing NSE scanner tool:

```sh
python -m india_trader scanner universe
```

Verify `trader/universe.txt` contains ticker + name + valid ISIN rows.
The `universe_refresh` service regularly retrieves the current NSE EQ master
independently of trading-session status. Its state records the actual count,
fetch source, and last successful refresh at
`trader/state/nse-universe-refresh.json`. Failures or suspiciously truncated
downloads preserve the last verified file, and appear as STALE/FETCH_FAILED in
the dashboard; no static universe count is silently substituted.
Set the existing Upstox Analytics credential via dashboard or securely
mounted Docker secret; do not commit tokens. Full-only stream never needs
a FYERS account.

```sh
docker compose -f compose.yaml config -q
docker compose up -d --build universe_refresh session_runtime scanner market_stream
docker compose logs -f market_stream
docker compose exec market_stream python -m india_trader.full_rotation_bridge status
```

The scanner worker no longer starts a competing socket. Historical Swing and
Positional monitors continue in their existing independent containers.

### Tests and release gates

Run `python -m unittest discover -s tests -v`, the frontend
TypeScript build, both SQLite/PostgreSQL Compose checks, and replay/preflight
tests through GitHub Actions. Acceptance tests include full 5,000-symbol
paging, dynamic protected capacity 20/100/500/1,000, 1,001 FIFO overflow,
exit-driven slot release, pending entries, duplicated tickers across three
strategies, socket transition errors, special market-session gating and
measured/fresh/stale latency handling.

**Live broker acceptance remains separate**: measure switching P50/P95/P99,
per-page first/full quote readiness, socket rejects, reconnection recovery,
stale/cross-session quotes, missed Intraday strategy signals, and volume
of quote processing using your real Upstox token. An offline CI pass is NOT
proof of live 2,000-key broker performance or guaranteed stop execution.

References:
- https://upstox.com/developer/api-documentation/v3/get-market-data-feed/
- https://upstox.com/developer/api-documentation/streamer-function/
