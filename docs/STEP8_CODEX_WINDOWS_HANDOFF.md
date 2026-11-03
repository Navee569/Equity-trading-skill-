# Step 8 — Codex Windows/Real Provider QA Handoff (deferred)

User Rule 3: only Windows-local and credentialed market-data acceptance is delegated to Codex. These checks are **not counted as passed** by GitHub CI and must never trigger a real broker order.

1. Check out the exact final `development/source-reuse-integration` SHA. Verify `main` and original `Day-Trader-INDIA` remain unchanged and the new repo is private.
2. Install the existing Python/React requirements. Run `python -m unittest discover -s tests -v`; expect at least 635 regression tests. Run normal frontend and Compose configuration checks.
3. With paper-only credentials and a disposable project directory, initialize Swing and Positional overnight portfolios separately using appropriate test capital. Verify neither creates/writes `trader/state/paper-lifecycle.json` or the original intraday archive.
4. After a valid NSE EOD (>=18:00 IST), run both original strategy scanners with `--overnight-root .`. Save clean source JSON and stage it. Do not manually edit any date or source flag to force acceptance.
5. Before next-session EOD, invoke `overnight-paper settle`; it must fail closed and leave the staged ledger byte-for-byte unchanged.
6. After a subsequent completed NSE trading session and availability of a verified Upstox/FYERS/NSE daily feed, settle. If data missing, record BLOCKED and do not claim success. If available, inspect paper-only events, charges, quantities, 20%/60% exposure caps, 10% buffer, 1% risk cap, simulated partials and settlement dates. Confirm no real broker orders.
7. Repeat settle: no second fill or charge. Restart the program and check persisted account and `snapshot --strategy positional` holdings/week_count. Inspect broker/Vite original app and intraday ledger for noninterference.
8. Test wrong provider (Yahoo), late signal, no broker credentials, corrupted copy of ledger, duplicate stage and cancelled staged batch. Never test via real broker order placement.
9. Compare cost assumptions with current regulator/exchange/broker disclosures outside the code. Keep rates marked unverified until confirmed; any differences are a separate tracked change, never a silent edit.
10. Return PASS/FAIL/NOT_TESTED matrix, sanitized logs and full commit SHA. Do not paste tokens or account credentials.

**Deferred**: Windows-specific file-lock race testing, permission faults, exchange holiday calendars, split/bonus EOD adjustment, live-account broker order integration, broker-consistent cost schedules, actual next-session auction fill quality and dashboard access.
