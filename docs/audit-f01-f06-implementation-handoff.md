# Audit remediation F-01 through F-06 — Codex handoff

Base commit: `07f7ac8654fd614e19c4e042b8706a53ae411e5c`

**Status: IMPLEMENTED IN SOURCE; NOT QA ACCEPTED.** The user expressly deferred
application and runtime validation until Codex usage resets. Do not describe
this branch as production-ready, merge it, deploy it, or enable real orders.

## Scope (NSE equity cash; isolated PAPER ONLY accounts)

- **F-01:** Cancel partial and staged BUY remainders when a terminal protective
  SELL intent is created, persist signal/order tombstones, prevent re-entry
  after a restart, and preserve nonterminal Swing T1.
- **F-02:** Capture authenticated provider quote threshold crossings in a
  bounded persistent trigger journal; survive monitor polling gaps and restarts.
  Historical event detection is never sufficient to simulate an actual fill:
  current broker depth, valid quote, and completed candle remain mandatory.
- **F-03:** Distinguish process liveness from protective risk readiness for
  Swing and Positional; monitor Docker services use the readiness check.
- **F-04:** Review verified EOD stops even with a staged entry batch; preserve
  that batch and create pending paper SELL intentions only; fail closed on
  missing EOD evidence and avoid fictitious retroactive stop fills.
- **F-05:** Hide stale/future/unverified live prices and unrealized P&L in the
  backend and browser while retaining labeled historical EOD valuations.
- **F-06:** Turning future EOD research scans OFF does not cancel prior
  intentions. Explicit authenticated, auditable cancellation of existing
  staged or pending overnight BUYs and a separate global emergency halt revoke
  outstanding BUYs while leaving existing positions and SELL protections intact.

## Deferred validation requirements

Codex must run and repair regressions **without weakening the intended
safety gates**:

```bash
python -m unittest -v tests.test_f01_entry_invalidation tests.test_f02_transient_crossing tests.test_f02_positional_crossing tests.test_f02_journal_isolation tests.test_f03_monitor_readiness tests.test_f04_eod_staged_fallback tests.test_f05_live_mark_freshness tests.test_f06_automation_off_controls
python -m unittest discover -s tests -v
python -m compileall -q india_trader
cd frontend && npm ci && npm run build
docker compose -f compose.yaml config -q
docker compose -f compose.yaml -f compose.postgres.yaml config -q
```

Also inspect all changes to ensure startup/import safety, cross-process locking,
per-account ledger reconciliation, authenticated cancellation, event deduplication,
timezone/age handling, REST and WebSocket outage behavior, and no unintended
modification to the Intraday strategy or real broker execution. Perform final
live paper-only Upstox/FYERS and Google Cloud VM checks later.

This is the actual modified source and authored regression tests, not merely
an instruction-only patch. Do not cherry-pick into the frozen baseline until
Codex's consolidated validation and explicit user approval.
