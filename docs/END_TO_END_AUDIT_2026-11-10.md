# End-to-end paper-trading audit — 10 November 2026

## Baseline and boundaries

- Audited source baseline: \`3d83a44387177624da14d266df6e4b72d90347b2\` (\`fix/upstox-nifty500-single-full-feed\`).
- Isolated review branch: \`audit/end-to-end-validation-2026-11-10\`. No merge to \`main\` or \`development/source-reuse-integration\`, and no Google Cloud VM or personal Windows host deployment, has been performed.
- Entire application remains **PAPER_ONLY**, with no real-money broker order implementation.
- The audit covers source-level behavior, source-derived invariants, synthetic/adversarial Python regressions, Linux/Windows compatibility, React build, Compose configuration, and authenticated Chromium desktop/mobile smoke tests. It does not claim live brokerage market-data validation, profitable historical performance, or real order execution.

## Verified corrections

| ID | Finding and impact | Fix and verification |
|---|---|---|
| A01 | \`ubuntu-latest\` resolved to Ubuntu 26.04; Playwright 1.57 could not install Chromium, leaving the browser smoke gate unexecuted | Pin only the Chromium job to \`ubuntu-24.04\`; authenticated desktop/mobile smoke now runs and passes |
| A02 | Dashboard claimed a rotating whole-NSE Full-mode feed after the NIFTY 500-only socket change; NSE historical universe could be confused with actual live coverage | Rewrite the affected UI labels and explanatory text; add source-level NIFTY 500 display assertions |
| A03 | One legacy/off-index holding or protective SELL caused \`priority_from_portfolios\` to reject the *entire* NIFTY 500 subscription | Keep in-index paper holdings subscribed without subscribing excluded names; explicitly report distinct off-index holdings/pending SELLs as unprotected/degraded. The independent protective broker checks remain unchanged |
| A04 | A protection count could be published before the corresponding pinned identities. Readers rejected the inconsistent transient snapshot, hiding safety telemetry before a first quote | Publish protected identities, count, and degraded flags in one atomic cache update; verify the persisted snapshot |
| A05 | Windows one-click launcher guarded only dashboard port 8765. A crashed dashboard could allow a second scanner/socket/worker stack while old minimized workers were running | Add an early best-effort check for surviving \`Equity - *\` command windows and refuse a new stack; retain port guard |
| A06 | On a one-page 500-name feed, a change in protected-slot priority generated a phantom subscription event and reset previously observed quote-coverage counters despite no changed instrument identities | Suppress no-op subscription events and keep observed coverage/latency evidence intact; verify no subscribe/unsubscribe call occurs |
| A07 | Cross-strategy index membership and shared subscription identity needed explicit post-change coverage | Add a synthetic Intraday + Swing + Positional test showing in-index holdings deduplicate to one Full subscription and an off-index holding is counted once as unprotected |

## Automated acceptance evidence

Audit CI run for code through commit \`3157d11cac8ff68e3ec54904245056b7c618d1d3\`:

- **Workflow:** https://github.com/Navee569/Equity-trading-skill-/actions/runs/42861734274
- **Linux Python:** 1,461 tests, 0 reported failures.
- **Windows Python:** 1,461 tests, Windows compatibility job successful.
- **Chromium:** authenticated desktop and mobile smoke job successful.
- **Frontend:** React/TypeScript builds successful on Linux and Windows.
- **Deployment:** SQLite and PostgreSQL Docker Compose configuration checks successful.
- **Step 11:** read-only preflight passes as \`SAFE_NOT_CONFIGURED\` on the CI fixture, not as a live-configured paper portfolio.
- All test-market bars, index constituents, connection tokens and simulated fills in the new tests are **synthetic**. They do not demonstrate market-time correctness or realizable trade performance.

Relevant existing suites cover session proofs, corrupted/stale quotes, feed-source provenance, paper risk/order accounting, stop/target and pending exits, single-signal replay protection, cross-strategy P&L, delayed/stale live marks, off-session behavior, source failures, portfolio isolation, responsive UI and deployment. The audit did not alter strategy BUY/SELL rules, trailing stops, account funding, AI preferences, or paper ledgers.

## Important observed limitations / release blockers

1. **Full NSE research is not daily-exhaustive by default.** The independent market-engine broad scanner defaults to 10 candle-research instruments per five-minute slot, versus an NSE EQ universe that can exceed 2,000 names. Approximately 670–680 broad attempts in a normal session cannot prove per-day candle verification for the entire research universe. Upstox NIFTY 500 tick pre-screening and broad research are different processes. Changing request budgets without verified broker throughput/rate limits would be unsafe.
2. **Live Upstox feed not exercised.** There is no authenticated evidence from the deployment of an actual official NIFTY 500 CSV download, exactly one stable Full-mode subscription, timely quotes for its constituents, broker reconnect behavior, session changeovers, live p95/p99 latency, or Upstox SDK load/CPU behavior. A 500-key request is within Upstox's published Full-only limit but is not a successful 500-key acceptance acknowledgment.
3. **Outside-index holdings need explicit attention.** The Full feed is deliberately NIFTY 500-only; any paper holding outside the index is not continuously covered by it. The app publishes degraded coverage and the independent Swing/Positional REST-backed protective checks still need current authenticated broker quotes/candles. A fresh depth quote never guarantees a simulated SELL fill.
4. **Windows single-instance check is not process-level acceptance.** Static script regressions pass, but actual Windows command-window title enumeration, double-click races, worker relaunch, restart cleanup and session isolation need a local host test. The guard is best-effort.
5. **Historical strategy acceptance remains pending.** CI deliberately checks \`step10_historical_acceptance=DELEGATED_TO_CODEX_EXCEPTION_NOT_PASSED\`. Synthetic replay assertions are not point-in-time certified NSE data, a profitable backtest, or independent strategy acceptance.
6. **Runtime deployment and trading session still unverified.** A real server paper-only dry run should test configured credentials, exchange schedule and special sessions, position protection, end-to-end signal-to-simulated fill audit trail, dashboard parity, failed-data behavior, restart recovery and cloud resource usage. No deployment, VM connection, live trade, real order or credential retrieval was performed during this audit.

## Suggested live paper-only acceptance

Before merging or deploying, verify the expected commit and run the exact CI suite. On an actual verified NSE continuous session, inspect:

\`\`\`text
python -m india_trader session-runtime health
python -m india_trader.full_rotation_bridge health
python -m india_trader.nse_universe_refresh status
python -m india_trader deploy status
python -m india_trader swing-protection health
python -m india_trader positional-protection health
\`\`\`

Inspect actual \`market-full-rotation.json\` for \`pages=1\`, no more than the current official index members, \`unprotected_outside_index\`, \`observed_current_page\` and recent real source timestamps. Compare quote identity/age with the official broker feed, independently verify session authority, and test controlled paper-only BUY/SELL lifecycles with positive and adversarial outcomes.

Use [VALIDATION_CHECKLIST.md](../VALIDATION_CHECKLIST.md) to record all 15 linked paper-acceptance steps; do not mark unobserved steps PASS. Keep separate validation records for real Windows process management, actual Upstox coverage and future NSE session announcements.

**Acceptance status:** code/CI validated; live paper deployment, authenticated broker data, point-in-time strategy performance and complete production acceptance remain **NOT VERIFIED**. No profit or order-fill guarantee.
