# Gemini Stage 2 Windows Validation — 2026-11-15

## Result

**Stage 2 source and fixture gate: PASS. End-to-end evidence gate: PARTIAL.**

The monthly target-free `POS_MOMENTUM` implementation passed its focused and
positional integration tests on Windows after fixing the defects below. The
full repository suite still reports unrelated failures in Stages 3, 4, 6 and
7. No Stage 3 work, account activation, paper fills, deployment or live
orders were performed.

## Baseline and working copy

- Preserved source folder: `C:\Users\prave\Documents\Codex\2026-11-15\new-chat\work\equity-trading-skill` (no `.git`; unchanged by this Stage 2 work).
- Separate Git checkout: `C:\Users\prave\AppData\Local\Temp\vscode-agent-codex-sandbox-h6ibDU\equity-trading-commit5e165`.
- Stage 2 branch: `codex/gemini-stage2-positional-monthly-2026-11-15`.
- Baseline commit: Stage 1 `5e165dadb505ce707df330354b20c3f0cf4abdd6`; working tree was clean before Stage 2 edits.
- Environment: Windows PowerShell, Python 3.11.2 at `C:\Users\prave\AppData\Local\Programs\Python\Python311\python.exe`; `TEMP` and `TMP` pointed to the checkout's `test-tmp` directory for test compatibility.
- `PAPER_ONLY` remains enabled. The positional profile remains inactive.

## Changes and defects repaired

- `india_trader/positional_momentum_entry.py`: version-stamp durable Stage 2 protective SELL intents with `positional-momentum-gemini-v1`. Previously the Stage 2 version was checked against pending SELLs but omitted from newly submitted ones, so subsequent EOD recovery rejected its own intents as cross-version conflicts.
- `india_trader/positional_nse_circuits.py`: accept compact valid CSV reports and let header/row validation establish validity instead of rejecting all inputs under an arbitrary 100-byte minimum. This rejected the valid `No Band` report before parsing and prevented the required unknown-circuit result.
- `india_trader/positional_momentum_control.py`: make read-only `--status` return a safe `NOT_INITIALIZED` paper-only result when no positional account exists, instead of raising an uncaught exception. Other ledger errors still fail visibly.
- `tests/test_positional_momentum_stage2_recovery.py`: adjust the post-midnight recovery fixture to provide the exact official member set required by the new full-Nifty-500 authorization gate; also assert the emitted SELL's source strategy and version.
- `tests/test_positional_momentum_stage2.py`: add regression coverage for status with no initialized account, without creating an account ledger.

The implementation remains consistent with the Stage 2 contract: 6/12-month skip-month ranking with volatility normalization, current official Nifty 500 membership, eligibility evidence, inactive-by-default profile, target-free orders, sector/capital limits, risk-off reductions, and EOD-only structural exits. Existing Clenow positions retain their old policy. Focused tests exercise these contracts with deterministic fixtures.

## Local validation

Commands ran from the separate checkout. The Stage 2 integration suite is the combined focused Stage 2, positional, Nifty 500 and overnight compatibility set.

| Check | Result |
|---|---|
| `python -m unittest tests.test_positional_momentum_stage2 tests.test_positional_momentum_stage2_recovery tests.test_positional_momentum_stage2_fill_caps tests.test_stage2_official_source_evidence tests.test_positional_market_hours tests.test_positional_intraday_entry tests.test_nifty500_upstox_only tests.test_nifty500_daily_refresh tests.test_nifty500_all_strategy_policy tests.test_source_audit_nifty500_sync tests.test_step6_positional tests.test_step8_overnight tests.test_step9_overnight_automation -v` | Passed: 250 tests, 1 skipped. Log: `C:\Users\prave\AppData\Local\Temp\vscode-agent-codex-sandbox-h6ibDU\stage1-validation-logs\stage2-positional-integration-final.log`. |
| `python -m unittest tests.test_strategy_contracts -v` | Passed: 12 tests. |
| `python -m compileall -q india_trader tests` | Passed. |
| `git diff --check` | Passed. |
| `python -m india_trader.positional_momentum_control --help` and `python -m india_trader.positional_eligibility_auto --help` | Passed. |
| `python -m india_trader.positional_momentum_control --root . --readiness` | Exit 0; correctly reported `BLOCKED`, `ready: false`, `profile_activated: false`, missing verified Nifty 500 and eligibility evidence, and `orders_possible: false`. |
| `python -m india_trader.positional_momentum_control --root <empty-test-root> --status` | Exit 0; returned `NOT_INITIALIZED`, paper-only, and `orders_possible: false`. |
| `python -m india_trader.positional_eligibility_auto status --root .` | Correctly returned `BLOCKED` / `NIFTY500_CURRENT_MEMBERSHIP_UNAVAILABLE` with `orders_possible: false` (exit 2 indicates unavailable evidence). |
| Full `python -m unittest discover -s tests -v` | 1,688 tests; 7 failures, 2 errors, 19 skipped. No Stage 2 failures remained. The outstanding failures are outside Stage 2: Stage 3 swing blackout and universe expectations; Stage 4 ORB trail and broker-ledger behavior; Stage 6 mobile tabs; Stage 7 Compose loopback port. Log: `C:\Users\prave\AppData\Local\Temp\vscode-agent-codex-sandbox-h6ibDU\stage1-validation-logs\stage2-full-suite-final.log`. |

The final full-repository run includes the missing-account status guard and its regression test. No trading logic changed after the run.

## Account and source evidence limits

No representative local paper ledger, account settings, current official Nifty 500 artifact, dated full-universe eligibility artifact, or authenticated Upstox read-only token was available in the checkout. Consequently, real ledger before/after reconciliation, actual historical-constituent replay, exchange archive coverage, provider payload compatibility, and live-session behavior are **blocked by unavailable evidence**. The deterministic fixtures do not establish genuine market coverage, profitability, or current source freshness. The readiness command remains blocked and the strategy was not activated. No ledger was migrated or changed.

## Requirement status

| Requirement | Status |
|---|---|
| Monthly skip-month momentum and volatility-normalized cross-sectional ranking | Implemented / Passed locally with deterministic tests |
| Official current Nifty 500 membership and no survivor-subset ranking | Implemented / Passed locally with authorization-gate tests; current local artifact unavailable |
| Target-free Stage 2 orders and position policy provenance | Implemented / Passed locally |
| Risk-off cap, sectors, exposure, reservations, post-fee fill limits, partial fills | Implemented / Passed locally with regression fixtures |
| EOD-only exits, retry/restart intents and legacy-position policy isolation | Implemented / Passed locally with regression fixtures |
| Genuine historical constituents, exchange archives, provider data and local account replay | Blocked by unavailable evidence |
| Full repository green status | Failed outside Stage 2; see the full-suite result above |

**Stage 3 has not started.** Strategy activation, deployment and live trading remain out of scope.

## Windows filesystem follow-up — 2026-11-16

The Stage 3 integration run exposed a Windows publication defect in the shared
immutable eligibility writer: `os.link` returned `WinError 5` in this checkout.
The writer now uses same-directory `os.rename` on Windows, which atomically
publishes the complete file and refuses to replace an existing target. POSIX
continues to use the exclusive hard-link publication path.

After the fix, the exact Stage 2 positional integration matrix above was rerun
from the Stage 3 descendant branch: **250 tests passed, 1 skipped**. The
previously failing full audit test now publishes and reloads its complete
artifact. `python -m compileall -q india_trader tests` and `git diff --check`
also passed. The fix is included in the Stage 2 follow-up commit on
`codex/gemini-stage2-positional-monthly-2026-11-15`.

The present checkout's full-suite attempt remains unresolved outside this gate:
the Stage 5 runtime trace test fails because its paper entry replay raises
`MachineError`, and the next dashboard test hangs while Windows
`TestClient` starts an asyncio socket pair. Historical membership, external
provider evidence, and live operational observation remain unavailable; the
positional account stays inactive and readiness remains fail-closed.
