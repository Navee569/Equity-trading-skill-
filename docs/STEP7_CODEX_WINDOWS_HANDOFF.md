# Step 7 — Codex Windows and Credentialed Validation Handoff

**Deferred by user's Rule 3.** These checks are assigned to Codex; do not mark them passed until Codex supplies logs and evidence. Run in read-only/paper-only mode, use the existing development branch and never alter the original Day Trader INDIA repository.

1. Checkout `development/source-reuse-integration` and record its full SHA. Install the project's pinned Python 3.11 dependencies, including `requirements-swing.txt` and `requirements-positional.txt`.
2. Run `python -m unittest discover -s tests -v`. Confirm at least 572 tests with no errors, failures or unexpected skips. Run the standard frontend build and Compose config checks.
3. Set an **empty throwaway archive directory** in a writable user-local path; do not store broker secrets in it.
4. After 18:00 IST on a completed NSE session, run swing and positional scans for two liquid NSE cash tickers using `--archive-dir <path>`. Confirm `orders_possible=false`, `backtest_ready=false`, no AI calls, and each screen's result includes 64-character stock/index/universe archive identifiers.
5. Check Upstox/FYERS/NSE read-only daily priority where credentials exist, exact session dates, history length, Yahoo backfill, source cross-checks and the Nifty regime. Missing feeds must cause a safe, documented BLOCKED or skipped candidate verdict.
6. Use `python -m india_trader research-archive --archive-dir <path> --snapshot-id <id>` to verify hash and metadata. Tamper with a **copy** of a snapshot and verify it is rejected. Do not tamper with the source archive.
7. Verify that present-day static memberships cannot be consumed for earlier decisions, no archive claims independently verified corporate actions, and backtest readiness remains false.
8. Confirm original paper lifecycle/ledger, broker credentials, AI committee, and React UI are not changed by archive creation.
9. Provide sanitized log excerpts, Python test count, build outcomes, archive IDs (not credentials), any provider warnings, and a PASS/FAIL/NOT TESTED matrix. Any failure remains open; do not mark Windows validation passed based on simulated CI data.

Windows validation is explicitly excluded from Step 7's GitHub source/CI acceptance gate and remains a tracked future acceptance dependency.
