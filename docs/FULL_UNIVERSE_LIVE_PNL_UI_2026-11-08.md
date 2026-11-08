# Full-universe strategy profile and live paper valuation

## Current requested defaults (new installations)

- **Intraday**: One Upstox V3 **Full-mode-only** connection rotates through the entire verified, dynamically refreshed NSE EQ universe, pre-screening every received quote in each active slice. No user-specified stock count, no manual scanner-batch controls in Settings. **Important**: 2,000 Full subscriptions is the transport limit, so not all NSE equities are observable simultaneously. Historical candle confirmation remains individually rate-limited by available verified broker data and is mandatory for any paper BUY. No code may truthfully promise uninterrupted all-stock intraday observation under these limits.
- **Swing and Positional**: automatic after-close / weekly research enabled. The `overnight-universe run` worker walks **every ticker sequentially, one at a time**, maintaining per-ticker checkpoints. No fixed 50-stock batch in unattended mode. Per-strategy independent virtual account initialization is still explicit. Weekly Positional ranking, safety filters, and independent monitors remain unchanged.
- **Unverified overnight history**: a ticker that fails four retrieval attempts is reported as excluded, not counted as a successful history scan. If any member is excluded, the session remains `INCOMPLETE_UNIVERSE` and no new overnight paper batches are staged from a partial ranking. The unattended worker retries failed symbols at a bounded cadence while retaining successful per-ticker checkpoints; existing protective-exit monitors remain independent. Missing cached symbol artifacts are refetched rather than silently counted complete.
- **AI**: `ai_debate_enabled=false` for a new Intraday paper configuration; overnight `ai_veto_enabled=false`. The event orchestrator does not queue committee work when AI is off; the deployment worker also enforces this. Older user-saved settings take priority until the user changes the switches in Settings.
- **Paper only**: no actual brokerage order endpoints; no automatic account capitalization; global entry halt and protective exit safety controls stay unchanged.

## Live P&L projection

The authenticated dashboard reads one sanitized `market-stream-quotes.json` snapshot and
calculates independent Intraday, Swing, and Positional marked valuations from
verified Full quotes for **each open position**. A complete mark is available only
when EVERY position in that strategy has a fresh and correctly identified quote
within its safety age and the exchange session is verified OPEN.
Otherwise it publishes `PARTIAL_LIVE_COVERAGE`, `MARKET_CLOSED_NO_LIVE_MARK`,
`NO_VERIFIED_STREAM`, or `NOT_INITIALIZED` with **null**, never a fabricated 0
profit. Realized P&L is always read from the corresponding reconciled paper ledger.

The displayed unrealized mark is the difference between indicative market value
and the remaining entry cost basis. It is **not a guaranteed executable SELL
quote**, exit price, settlement amount or cash available; potential future sell
charges are excluded. The same symbol held in two paper strategies has a
separate cost basis in each ledger, though both reuse the same read-only feed.

The new Dashboard shows a command/coverage panel, three strategy shortcuts,
three live P&L cards, historic daily curve, stream latency, and compact
system readiness. Overnight pages show the same strategy-specific live P&L
alongside historical EOD equity, clearly distinguishing them.

## Tests / environmental gates

Automated tests validate the default configuration, existing saved setting
preservation, no automatic creation of accounts, unattended sequential universe
walk, all three P&L projections, missing/stale quote fail-closed handling,
browser TypeScript build and Python regression suite.

External proof still required: actual Upstox authenticated 2,000-key
subscriptions, exchange rate limits and reconnects, client CPU/memory, missed
opportunities between rotating pages, a running cloud or Windows backend,
and real data quality/profitability acceptance. Never reinterpret a successful
CI run as guaranteed 100% market or stop-loss coverage.
