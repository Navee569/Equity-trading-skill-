# Gemini Stages 1–5 and UI redesign: combined Windows integration

## What this integration contains

This is a real two-parent Git merge of the validated checkout at `de4a4f006322ebf1a101406fd3bc92b89720b440` and the redesign branch at `dc2165bcf2e0f1adc1bf1cd81702fe8243355640`. It preserves both histories, including individual stage implementation commits and the prior source-audit fixes. It does not squash or replace the validated branch with the older redesign checkout.

Checkout: `C:\Users\prave\Documents\Codex\2026-11-15\new-chat\work\equity-trading-skill-stage5-checkout`.
Branch: `fix/gemini-point5-f11-isolated-paper-workers-2026-11-15`.

The redesign's parent history also contains the Compare workspace, read-only evidence APIs, operational audits, source-bound historical comparison tools, stage safety corrections and their tests. The final styling commit alone depended on those missing features. The merge includes those prerequisites as well as the responsive styling and moved live-P&L strip.

## All five stage integrations

| Stage | Concrete implementation and integration retained | Local gate |
| --- | --- | --- |
| 1: Versioned contracts | `strategy_contracts`, policy registry/migration, baseline snapshot and explicit offline restore; original position-specific SELL contracts, legacy and restart tests | PASS — integrated source and combined local regression gate |
| 2: Positional momentum | Monthly ranking, dated eligibility, staged/entry/EOD modules, order-level reservations and fill caps; overnight worker dispatch and legacy isolation | PASS — integrated source and combined local regression gate |
| 3: Swing Donchian | Completed daily signals, circuit/events/corporate-action proof, next-session admission, risk/fill caps, EOD/catastrophe exits and original SELL provenance | PASS — integrated source and combined local regression gate |
| 4: Intraday ORB | Full-index preselection, first completed-bar trigger, source clocks and official macro refresh, expiry before quote checks, partial-fill risk, trailing and special-session exits | PASS — integrated source and combined local regression gate |
| 5: Costs/replay/comparison | Versioned fee bridge, dated tariffs and chronological replay, source BUY/SELL/reservation audits, six-account observation and private outputs; authenticated Compare workspace, operational and risk-adjusted panels | PASS — integrated source and combined local regression gate |

These are source integration and test statements, not evidence that every original-data or live-observation requirement is complete.

## Preservation and conflict decisions

- Preserve `de4a4f0` fee chronology/idempotence fixes, backup/restore fixes, quantity validation, rejection-without-cash-mutation behavior, Windows atomic-write retries, auxiliary persistence and unverified-status colour fix. Their source files remain unchanged by this merge where no incoming prerequisite touched them.
- Preserve F02 migration's existing `migrate=False` interface and original historical-row preservation; retain account policy registry validation.
- Combine incoming ranked top-25 Swing evidence with the current RISK_OFF watchlist preservation, rather than dropping either feature.
- Keep the Windows private-output ACL assertions and explicit Compose source directory checks. Accept the new `macro_source` worker in both actual Compose/status code and test expectations.
- Retain all current tests; integrate incoming tests too. Conflicting fixtures were resolved to keep existing assertions and correct source/evidence setup.
- The incoming comparison endpoint test used the actual wall clock with a fixed 15-November fixture. Pin its test clock rather than weakening the production 48-hour staleness rule.
- The stale-source-copy worker test lacked the newly required macro worker. Add that worker to the mock, retaining the production requirement and stale-container filtering.
- No original ledger, original source journal, account credential, cash allocation or deployed worker was changed. Browser checks use an isolated synthetic data directory and ephemeral nonlogged authentication key.
- The Git-free source copy stays separate and was not initialized as Git. No VM substitute, live order, capital reset, or deployment is part of this merge.

## Final Windows validation

| Combined gate | Result |
| --- | --- |
| `python -m unittest discover -s tests -v` | 1,705 run: 1,686 passed, 19 skipped, no failures/errors; 386.044 seconds. |
| Full pytest via `pytest.main(["-q"], plugins=[ScopedDataCredential()])` | 1,897 passed, 21 skipped, 350 passing subtests, 3 existing warnings; 415.86 seconds. |
| Authenticated Playwright on the integrated production build | 8 passed, 44.7 seconds; seven workspaces exercised where enabled. |
| TypeScript/Vite production build and status unit tests | Passed; 42 modules, 2 status tests. |
| Compile, CLI smoke, Compose configuration, whitespace/conflict checks | Passed. |

No new full-suite regression remains. Platform skips remain skips, primarily Windows symbolic-link privilege and the declared optional Windows async limitation. The three existing pytest warnings concern Starlette/httpx deprecation, the TemporaryDirectory-returning test helper, and vendor runpy import order. They were not suppressed. Full pytest scopes the existing private read-only data token to the one original runtime trace integration test, restoring its environment afterward; no token values are logged or committed.

The interrupted pre-merge and styling-only runs are not counted as completed validation. These results belong to the final combined working tree, after conflict and test-fixture fixes. Operational/evidence-dependent acceptance remains open as listed below.

Commands use the known interpreter `C:\Users\prave\AppData\Local\Programs\Python\Python311\python.exe` from the checkout above.

- `npm --prefix frontend ci`: restore exactly the committed dependency lock after temporary tooling installation; no dependency or lockfile changes committed.
- `npm --prefix frontend test`: 2 status-colour tests passed.
- `npm --prefix frontend run build`: TypeScript and Vite production build passed; locked Vite 7.3.7, 42 modules.
- `python -m compileall -q india_trader`: passed.
- `python -m india_trader --help`, `python -m india_trader.gemini_dashboard_review --help`, and `python -m india_trader.strategy_baseline_restore --help`: passed.
- `docker compose config --quiet`: passed; syntax/config validation only, no worker start.
- Focused corrected comparison/API/worker checks: 30 passed, 1 platform skip. The authenticated endpoint retains its 401 check and secret/journal sanitization assertions.
- Authenticated Playwright: 8 passed at 320, 375, 430, 768, 820, 1024, 1280 and 1920 pixels. Covers Dashboard, Trading, Swing, Positional, Compare, Settings, optional AI Studio, keyboard Escape, mobile More navigation, no horizontal page overflow and no uncaught browser errors.
- Browser test tooling is isolated under ignored `trader/ui-integration-runner`; it runs the committed `frontend/tests/viewport.spec.mjs` against a loopback server on 18765 with synthetic state. It does not read the original study's accounts or credential values. Screenshots are new local test evidence, not real-session evidence. Imported `artifacts/after-*.png` files are historical screenshots from the redesign commit and are not presented as newly captured evidence.

Full-suite logs are in `%TEMP%/gemini-ui-merged-final-unittest-20261118.log` and `%TEMP%/gemini-ui-merged-final-pytest-20261118.log`; browser log is `%TEMP%/gemini-ui-browser-final-20261118.log`.

## Prior validation remains recorded

The earlier source-audit result remains attached to `de4a4f0`: 1,810 pytest passes, 20 skips, 350 passing subtests; unittest 1,676 run with 19 skips and no failures. It remains an ancestor and its report is retained at `docs/SOURCE_FEATURE_BUG_AUDIT_2026-11-18.md`. The original redesign and historical stage validation documents describe their own earlier revisions and dates; statements such as later stages not started, unavailable credentials, or prior unrelated suite failures in those historical documents are not this merged checkout's current test result. The final combined result is recorded above, without erasing the old evidence.

Because the full merge brings backend prerequisites, both full suites are rerun on the combined code; the styling-only assumption was not used to skip regression validation.

## Evidence still open

This merge does not certify live feed readiness, a new genuine market session, current deployed worker images, the actual six-account observation sample, completed positional months, original missing fill/SELL events, authenticated point-in-time adjusted historical data, genuine special-session evidence, or account-specific contract-note/IPFT certification. Those require original evidence and remain open. Browser fixtures and synthetic regressions do not establish profitability or independent strategy edge.
