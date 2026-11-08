# Final paper-trading safety audit — 2026-11-08

Scope: paper-only Indian NSE equity system, no live order routing or credential-based trading. This audit is limited to code evidence plus deterministic CI replays. A passing offline test suite does **not** prove that live Upstox/FYERS data remains available, that the stock is liquid, that an exit will fill, or that future NSE special sessions are supported.

## Changes and rationale

- **Quote session provenance** (`market_data_manager.fetch_quote`): fresh Upstox/FYERS REST and WebSocket quotes are now required to have their **source trade timestamp within the verified continuous cash session**, not merely their receipt timestamp. This prevents recent pre-open/auction prices from becoming entry-ready just after the open. The paper fill gate already enforced this; screening and protective monitoring now match it.
- **Quote age after slow status verification**: a quote can be 29 seconds old before a broker market-status check but older than the 30-second tolerance afterward. Both REST and WebSocket paths now recheck quote age and continuous-session boundaries after status verification. WebSocket quote-used audit and provider-success telemetry are recorded only after those checks succeed.
- **Paper order validation** (`auto_paper_broker.LocalPaperBroker`): reject non-whole-share quantities, booleans, negative/nonfinite reservations, and combined pending SELL remainders greater than an actual holding. This prevents overnight multi-intent overcommit and cash-reservation inflation.
- **Atomic validation before paper BUY mutation**: a malformed source Swing T1 is now rejected before changing cash/positions; previously the exception could occur after those in-memory fields changed but before the SIMULATED_FILL journal event.
- **Malformed decimal recovery**: bad quote/ledger decimal input is normalized into a `ValueError` caught by existing fail-closed validation handlers, instead of leaking `decimal.InvalidOperation` and potentially aborting a monitoring cycle.

## Adversarial acceptance tests

- `tests/test_final_trade_quote_provenance.py`: pre-open REST/WebSocket source timestamps, stream failover to usable REST, no authorization when both are unusable, real-time status-verification TTL races, stale stream audit, session-close boundary, legitimate in-session control, and verified special-session source-time boundary.
- `tests/test_final_paper_order_adversarial.py`: malformed fractional/boolean order sizes, negative or nonfinite reservation, malformed quote decimal, invalid Swing T1 atomicity, duplicate SELL IDs and double fill rejection, pending SELL overcommit, and 70 consecutive paper BUY/SELL cycles with full accounting reconciliation.
- Existing integrated Linux/Windows Python suites, authenticated Chromium responsive UI smoke, runtime preflight, and both Compose variants remain mandatory CI gates.

## Essential remaining live validation

Authenticated 2,000-instrument Upstox socket subscriptions, quote update frequency/rate limits, FYERS outage failover, actual NSE special-session API semantics, broker timestamp behavior and slippage, local Windows multiworker race conditions, and any futures or real-money execution are **not validated** by offline CI. Paper SELL protection depends on fresh broker quote+book+candle evidence; outages can prevent simulated fills. The system does not provide guaranteed execution or profit.

Do not merge/deploy or switch to real-money order routing based solely on this audit. Compare current local Git HEAD to CI, verify Windows worker liveness, and exercise authenticated market-data observability during a real exchange session before trusting live paper run results.
