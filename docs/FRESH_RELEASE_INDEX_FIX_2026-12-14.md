# Clean release: Nifty 500 index entry fix — 14 December 2026

## Confirmed production defect and fix

The live Upstox V3 Nifty 500 response has a valid last_price, net_change and last_trade_time, but prev_close_price is null. The previous adapter attempted float(None), causing UPSTOX_NIFTY500_LIVE_INDEX_NOT_VERIFIED; the entry journal reduced that to the generic DataError class. This is a source-schema integration failure, not a strategy rejection.

When the previous-close field is absent/null, the adapter now derives the previous close as last_price minus net_change. Upstox documents net_change as the absolute change from yesterday's close to last traded price:
https://upstox.com/developer/api-documentation/get-full-market-quote-v3/

An explicitly present invalid previous close is still rejected. Missing, boolean, nonfinite or invalid net_change fails closed. The original exact index identity, 10-second trade-time requirement, positive prices, independent dated prior-close reconciliation and -1.5% index new-entry brake remain unchanged. Equity quote freshness and every account/risk policy remain unchanged.

The decision journal now records only the four allowlisted static index-data failure codes. Arbitrary provider exception text is still replaced by its class, so credentials/payloads cannot enter decision history.

## Fresh-account policy integration fix

A clean schema-2 Four-Stock Swing account failed to save/reload with ACTIVE_POLICY_VERSION_MISMATCH. The active-policy helper supported Four-Stock, but migrate_ledger and dashboard summary duplicated a Gemini-only condition. Both now use the existing canonical active_contract_for_ledger helper. No fee rates, risk rules, historical record stamps or financial values change.

New regression coverage round-trips all seven profiles and verifies that a tampered Four-Stock fee identity still fails closed. Supported initialization of the requested three fresh paper accounts passed locally: each BALANCED at INR 100,000 with no trades or positions.

## Genuine live checks

At 14:51:07 IST the corrected adapter, run in a separate read-only process, accepted a genuine Upstox index quote with age 0.29 seconds, last_price 24,164.25 and derived previous close 24,227.25.

At 14:53:23 IST the full existing index entry brake accepted a genuine index value of 24,160.15 against the dated watchlist's independently verified previous close of 24,227.25. No orders were submitted or expired signals re-entered. This demonstrates that the identified schema blocker is fixed; it does not prove that any particular expired morning signal would have passed every later execution gate.

## Windows validation

Interpreter: C:/Users/prave/AppData/Local/Programs/Python/Python311/python.exe

    python -m unittest tests.test_index_quote_null_close tests.test_orb_gemini_stage4 tests.test_orb_gemini_stage4_broker_ledger tests.test_orb_gemini_stage4_time_exit tests.test_intraday_orb_universe_stage4 -v

Result: initial 45-test ORB group passed. After the fresh-account policy fix, the expanded 94-test group (including tests.test_fresh_profile_contracts and tests.test_participation_and_strategy_controls) passed. The superseded full-suite run was deliberately stopped and restarted after that source fix. The first attempted focused command referenced a nonexistent test_orb_gemini module; that command failed and was corrected to the actual Stage 4 modules above. The failure was not a product regression.

    python -m unittest discover -s tests -v
    python -m compileall -q india_trader

Final result: 1,948 tests run in 606.129 seconds, OK (20 skipped). Compilation passed. Nineteen skips require symlink privileges unavailable on Windows; one optional route test requires the Linux async runtime. Skips are not passing checks.

Frontend:

    npm ci --no-audit --no-fund
    npm test
    npm run build

Result: installation succeeded, 2 tests passed, production build succeeded. No frontend source changes were needed.

    docker compose -f compose.yaml -f compose.upstox.yaml config --quiet

Result: passed on Windows.

## Authorized clean deployment

The user explicitly requested deletion of all VM data, no VM filesystem inventory and no backups. The planned operation replaces the single 40 GB boot disk of equity-trading-server in project project-4b10daaf-f5f8-4f01-86b, zone asia-south1-c, with clean Ubuntu 24.04. The old boot disk is deleted; no old ledger, journal, cache, history, Docker volume or operating-system files are restored.

The committed source is checked out at its exact SHA, both images are built from it with org.opencontainers.image.revision labels, and fresh paper accounts use Gemini Intraday, Four-Stock Participation Swing and Gemini Positional. Existing authorized read-only data access may be configured privately; no token belongs in this document, source code, image or logs.

Runtime verification must establish the actual checkout SHA/image labels, Compose health, selected profiles, account reconciliation, provider access, fresh-source readiness and authenticated dashboard access. Starting a new empty account is not evidence of a real stop/target SELL.

## Limits that an OS reset cannot certify

- A natural live protective SELL and full-session observations require actual conditions and sufficient observation time; no trade will be forced to produce them.
- A fresh broker response/book can accompany an old last trade. The existing freshness requirement is retained, and source gaps remain visible.
- Historical corporate-action adjustment proofs, insufficient post-listing history, original account records and contract notes cannot be manufactured by reinstalling the application.
- Deleting old research archives discards their local provenance. New research must acquire genuine evidence again before it can authorize entries.
