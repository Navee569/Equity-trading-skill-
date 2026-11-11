# Source-code reliability audit — 11 November 2026

## Scope and evidence

- Source baseline: `59595f137b9ef9b55987a2ec6a50f01ab9d81827` on `fix/nifty500-only-all-strategies-2026-11-10`.
- Isolated fix branch: `audit/source-line-review-2026-11-11`.
- Repository source inventory: 92 Python modules in `india_trader/`, 110 Python test modules, React/TypeScript UI, batch launcher, Docker Compose configurations and GitHub CI.
- Review method: code-path tracing, source-level examination of the trading/data/session/portfolio/worker/UI boundaries, targeted adversarial regressions, Linux and Windows automated test suites, Chromium responsive browser smoke and Compose validation.
- This is **not** a claim that every statement in the entire repository has been manually examined or that every real trading condition has been simulated. GitHub cannot prove actual Upstox subscription delivery, current market data quality, profitable strategies, local Windows process safety, or the user's Google Cloud deployment.

## Demonstrated and addressed defects

| ID | Subsystem | Finding and fix |
|---|---|---|
| SRC-01 | Swing/Positional overnight history | Unhandled missing official index, checkpoint or broker source could exit the unattended pass. Worker reports sanitized `SOURCE_UNAVAILABLE` and retries with backoff; invalid symlinked manifest fails closed |
| SRC-02 | Overnight calendar | Unbounded lookback could rewind indefinitely when no verified session exists. Bound to recent completed sessions; never authorize staged entry from a fabricated old session |
| SRC-03 | NIFTY 500 stream | Same-day official index correction did not update a memoized subscription page. Revalidate current on-disk verified membership each sync, reconnecting if it changes |
| SRC-04 | Intraday scanner | Manually launched `market-engine run` could create a second Upstox watched-symbol socket. Remove the competing socket; reconcile NIFTY 500 membership and discard off-index candidates/signals |
| SRC-05 | Dashboard settings | Predictable `.json.tmp` permitted concurrent save collisions and local symlink redirection. Use exclusive UUID temporary files and atomic fsynced replacement |
| SRC-06 | Market orchestration | Fixed 09:15–15:30 session dispatch could label unsupported auction minutes OPEN or mislabel special sessions. Use the same verified NSE continuous-session window as paper execution |
| SRC-07 | Scanner state | Predictable shared `.tmp` and symlink-following reads could corrupt/tamper with research state. Reject redirected state, write unique fsynced atomic snapshots |
| SRC-08 | Calendar cache | Malformed cached exchange-day structures could raise errors during session checks; a predictable cache temporary file could be redirected. Validate cached holidays/timings before use; reject symlinks, use exclusive atomic writes |
| SRC-09 | Optional AI usage ledger | Predictable temporary pathname exposed state accounting to overlapping updates and symlink redirection. Apply exclusive atomic, nonredirectable writes |
| SRC-10 | Advisory company/sector context | Shared cache temporary paths risked collisions and redirected writes. Atomic unique file replacement and symlink rejection; advisory data cannot authorize trades |

Every defect above has a focused offline regression test. Trading strategy parameters, risk limits, AI choice/call budgets, paper ledgers and real-money routing remain unchanged.

## Critical remaining acceptance tasks

1. During a verified NSE trading session, test authentic Upstox NIFTY 500 Full-mode subscription acceptance, 500-symbol quote identities, staleness/failover, changeovers and p50/p95/p99 latency. Simulated tests do not substitute for this.
2. Verify actual historic-data throughput for 500 constituents and the point-in-time validity of Swing/Positional backtests; a green CI suite does not establish profitability or complete broker history.
3. Exercise the 15-step linked positive and negative paper-only lifecycle checklist on a running server. Prove fills, partial exits, protective-monitor operation independent of entry/AI, state restart/replay, fees and realized P&L.
4. Test Windows duplicated-process protection, Linux Docker restart, secrets mount and actual VM deployment. The one-click batch clones `development/source-reuse-integration` if a checkout is missing; that is **not** this audit branch.
5. Assess production recovery when upstream official calendar/index sources remain unavailable. The code fails closed and surfaces blocked work; no guarantee of an available market-data feed or fill.

**Release decision:** keep this branch isolated and paper-only. Do not merge, deploy to unattended operations or enable real broker orders based only on GitHub CI. Preserve the last passing tested commit and inspect the final per-commit CI before any integration.
