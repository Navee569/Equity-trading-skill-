# Step 11 — Integrated paper runtime quality, safety, and acceptance

## User's step-by-step policy and one-step exception

1. Finish all of the current step before advancing.
2. Advance only after evidence-backed completion; never mark unrun verification passed.
3. Windows-local, credentialed provider and operating-system validation are delegated to Codex.
4. **One-time Step 10 exception only (authorized November 3, 2026):** Step 10's outstanding real historical data, independent point-in-time membership, split/dividend, calendar, contract-note friction, and out-of-sample performance verification are **DELEGATED to Codex, NOT passed**. The user explicitly authorized beginning Step 11 despite those outstanding Step 10 requirements. **This exception does not waive Step 11 acceptance gates, grant real-money execution, or approve the strategy.**

## Scope of Step 11

Step 11 is the integration-quality and fail-closed operations acceptance step corresponding to the original specification's "11. QUALITY AND TESTING". It reuses original Step 4–10 components without rebuilding strategy formulas, research archive, risk manager, ledger, React dashboard, or AI committee.

Implemented now:
- `india_trader.step11_audit.inspect(root)`: local, network-free, read-only integrity inspection of existing overnight settings, coordination state, entry control, swing and positional paper ledgers, stored EOD research reports and historical report claims.
- `python -m india_trader step11-preflight --root .`: machine-readable, sanitized preflight with explicit failure status and exit 2 if attention required; a safe default installation without configured accounts is `SAFE_NOT_CONFIGURED`, not "the app is deployed."
- Read-only evidence classification: accounts may reconcile and runtime preflight may pass without implying historical PIT source verification, strategy profitability, executable stop orders, live NSE feed availability, broker contract-note costs, or Windows acceptance.
- Existing full Python regression suite, frontend build, and SQLite/Postgres Compose validation remain authoritative CI gates. New Step 11 tests check report integrity, corrupt ledger fail-closed, disabled stop monitor on held positions, separate portfolio capital, stale/forged "ACCEPTED" reports, no secrets, no provider or AI calls, CLI exit codes and no state writes.
- Step 10 importer and research replay may continue to display `NOT_ACCEPTED`. Do NOT convert that to accepted in Step 11.

## Gate A: non-negotiable source and execution isolation

- The original `Navee569/Day-Trader-INDIA` main remains unchanged.
- The separate new repository's `main` remains identical to pinned source commit `fafa3548f607df01ef90622afd7fef79cd669aef` tree `43e220a9a6ebe9803ab1a49cced11109851c816b`.
- Both vendor strategies remain pinned, with MIT license notices and parity tests intact.
- No live order submission path, raw API keys in reports, paper account resets, or implicit state repairs.
- Verify independent swing and positional ledgers and the pre-existing intraday ledger are not replaced.

## Gate B: complete integrated software checks

- Run `python -m unittest discover -s tests -v` against final Step 11 HEAD (not an earlier commit).
- Run React `npm ci && npm run build` against that same SHA.
- Run `docker compose -f compose.yaml config -q` and with `compose.postgres.yaml`.
- Verify the CLI has no network, AI or broker calls and writes no account, settings, or research files.
- Check Step 9 cross-session EOD, stops, staging, and paper-fill tests continue passing.
- Verify source and destination main branch Git trees independently at final acceptance; preserve source manifests.
- New Step11 tests and CI must be green; a failure means Step 11 remains open until fixed.

## Gate C: operational and source-evidence limits

The preflight means only **paper state integrity**. It is deliberately distinct from signal-source trustworthiness and strategy profitability. It reports no account cash, position, ticker, credential or file body. The system is paper-only with retrospective next completed-session close fills; no exchange-order or guaranteed protective stop can be assumed.

Unexpected missing/stale or malformed data must block simulated settlement or new buys without fabricating fills. Historical backtest acceptance remains a Step10 Codex handoff. There is no automatic upgrade based on positive simulated P&L, a green CI test or a successful preflight.

## Using preflight

```powershell
python -m india_trader step11-preflight --root .
```

Interpretation:
- `SAFE_NOT_CONFIGURED`: no enabled overnight strategy, no initialized accounts and no corrupted local state. This does not mean automated paper trading is running.
- `PAPER_RUNTIME_INTEGRITY_PASSED`: local paper state, controls and stored reports passed the inspected invariants; it is **not** a guarantee the feeds, strategy or fills are valid.
- `ATTENTION_REQUIRED`: one or more checked areas failed; do not continue unattended. Review the sanitized `failed_areas` and inspect the underlying local artifacts safely; do not auto-repair them.

## Codex Windows handoff — NOT TESTED

On Windows checkout the exact final Step 11 commit and independently:
1. Run the entire Python suite, React build and both Compose configuration checks.
2. Verify safe first-run preflight and correctly persisted UI settings with no credentials in output.
3. Exercise two separately funded paper accounts through EOD screening, AI-on/off, next-session settlement, partial and protective exits, restart and duplicate work.
4. Simulate provider downtime, missing candles, corrupted account or stale batch and verify protection against fabricated orders or P&L.
5. Confirm existing intraday account, both overnight ledgers and dashboard remain independent; inspect no unauthorized network or trade API calls.
6. Review the separate Step10 data-quality, corporate-action, point-in-time history and strategy-performance acceptance, **without converting unverified backtests into approved results**.
7. Record machine/version, exact SHA, full output logs and any defects as a separate Codex acceptance receipt.

**Step 11 acceptance** requires the final-head GitHub gates and all Step 11 functional tests to be green, with genuine evidence and no remaining known defects within this step's source-testing scope. Windows validation stays delegated; Step 10 market-data evidence stays delegated under its one-time exception. Do not advance to Step 12 while Step11 software gates are unresolved.
