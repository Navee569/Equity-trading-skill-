# Step 10 — strict QA and Codex Windows handoff

**Rules**: complete only the current step; do not advance unless every requirement is genuinely implemented and accepted; delegate Windows local validation to Codex (not counted passed by GitHub CI).

## GitHub CI acceptance checklist

- Final `development/source-reuse-integration` HEAD exactly matches successful GitHub Actions HEAD SHA; all existing and Step 10 Python tests green; React `tsc -b && vite build` and SQLite + PostgreSQL Compose configurations green.
- Original `main` and `Navee569/Day-Trader-INDIA` untouched. Source vendor strategy files unchanged. All new code sits within the existing private repo, not an invented second trading application.
- Step 10 tests: archive hash tamper, malformed/future/duplicate bars, minute-aware observation timestamps, source-specific membership before decision, no trading API use, broker/fee parity, next-session fill proof, target exit staging, no future bars, deterministic results, data misses cause REPLAY_BLOCKED, no reports asserting ACCEPTED.
- Historical input and report file permissions: write only `.tape.json` and `.backtest.json`, or exact `backtests/swing.json` or `backtests/positional.json`. Never overwrite an existing paper ledger or unverified report schema.
- Report UI is read-only through the existing bearer-token/API, correctly labels `NOT_ACCEPTED` and shows source digest, uncertainty, each fold, Nifty reference, fees and optional equity curve. No secret strings from user input or AI providers.
- Test sample uses synthetic daily bars and trades; green regression tests do not prove historical profitability, survivorship-free universe coverage or broker fills.

## Windows-local validation for Codex — not yet run

1. Checkout exact final Step 10 commit. Confirm the public strategy pins and original main branches unchanged.
2. Execute full `python -m unittest discover -s tests -v`, React `npm ci && npm run build` and both Compose configuration checks. Record versions, exact SHA and sanitized logs.
3. Generate a small synthetic source tape; reject malformed OHLCV, nonsensical NSE symbols, future candles, stale membership, unknown extra fields and nonfinite prices. Confirm same inputs/same SHA lead byte-identical metrics.
4. Convert the exact original Step 7 content-addressed receipts (do not invent input snapshots), audit archive SHA matches content; refuse changing or overwriting the source archive.
5. Run both swing and positional fixed-rule walk-forward simulations, 3 folds/20 sessions, review default Friday, ordinary and stressed fees. Inspect full broker order/fill logs in isolated test environment and correlate each signal session with strictly subsequent close-fill session.
6. Simulate an EOD stop and an EOD target. Ensure a future-session sell is STAGED without any fabricated same-close sell or cash movement. Test no data / gaps / market closure.
7. Open existing UI authenticated, inspect uncertified equity chart, cost summaries, distinct fold windows and comparison to Nifty. Try report forged `ACCEPTED`, `orders_possible=true`, NaN and malformed fold payloads; must be rejected.
8. Test there is no network/API activity in replay, no AI tokens spent, no broker order routed, no writes to original intraday or live overnight ledgers.
9. Keep **data integrity / regulatory and historical provenance checks NOT_TESTED** without independent official membership, exchange calendars, raw/adjusted split/dividend provenance, historical broker fills and actual Indian delivery charges. Green software CI is not certification.
10. Return PASS / FAIL / NOT_TESTED matrix with exact git SHA and sanitized screenshots or failure logs. Do not mark Windows-specific tests passed until Codex runs them.

## Final release decision

**Software acceptance:** conditional on a final GitHub CI pass at final HEAD.

**Independent strategy/data acceptance:** BLOCKED, unless genuine point-in-time records and corporate-action provenance are independently verified; never inferred from a local SHA or generated profit curve.

**Step 11:** prohibited while Step 10 evidence acceptance is open.
