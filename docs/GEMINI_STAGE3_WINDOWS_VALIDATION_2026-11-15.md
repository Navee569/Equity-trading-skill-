# Gemini Stage 3 Windows Validation — 2026-11-15

## Result

**Stage 3 source and deterministic local test gate: PASS. Original-account evidence gate: PARTIAL.**

The versioned `SWING_DONCHIAN` implementation, event blackout, corporate-action handling, fill admission, EOD protection and overnight integration passed the targeted Windows matrix. No Stage 3 failures remained in the full repository run. The previously reported two-minute sell behavior could not be investigated because original decision/position records are not present in the preserved source copy. Stage 4 has not started.

## Baseline and working copy

- Preserved source folder: `C:\Users\prave\Documents\Codex\2026-11-15\new-chat\work\equity-trading-skill`; it remains `.git`-free and unchanged by Stage 3 work.
- Separate checkout: `C:\Users\prave\AppData\Local\Temp\vscode-agent-codex-sandbox-h6ibDU\equity-trading-commit5e165`.
- Stage 3 branch: `codex/gemini-stage3-swing-donchian-2026-11-15`.
- Baseline commit: Stage 2 `dffb2b4fcbbb020864774f9aaf1982d765186b55`; worktree was clean at Stage 3 start.
- Environment: Windows PowerShell, Python 3.11.2 at `C:\Users\prave\AppData\Local\Programs\Python\Python311\python.exe`; `TEMP` and `TMP` pointed into the checkout's `test-tmp` directory.
- `PAPER_ONLY` remains enabled. No profile was activated, no orders were placed, and no deployment occurred.

## Defects and test corrections

The Stage 3 implementation was already present at the Stage 2 baseline. The first independent Stage 3 run exposed one invalid synthetic feed fixture and three stale report assertions; no production-code defect remained after checking the corresponding contracts.

- `tests/test_swing_nse_events_stage3.py`: the weekend test's mock returned unrelated event rows dated before the exact requested window. The fixture now dates neutral rows inside that requested interval while preserving the three-session Friday-to-Tuesday blackout assertions.
- `tests/test_overnight_universe.py`: three exact-dictionary assertions predated the additive `universe_sha256` membership provenance. They now verify the expected digest for the input membership set as well as coverage and staging fields.

The initial Stage 3 run reproduced these four fixture/test mismatches. After correction, the Stage 3 integration matrix and full repository suite were rerun.

## Local validation

| Check | Result |
|---|---|
| Stage 3/integration unittest matrix: Donchian, fill-safety, terminal invalidation, NSE event blackout, corporate adjustment, official previous close, market hours, intraday entry, recovery, overnight universe, source resilience, dynamic session, entry invalidation and adversarial broker tests | Passed: 222 tests, 1 skipped. Log: `C:\Users\prave\AppData\Local\Temp\vscode-agent-codex-sandbox-h6ibDU\stage1-validation-logs\stage3-integration-final.log`. |
| `python -m compileall -q india_trader tests` | Passed. |
| `git diff --check` | Passed. |
| `python -m india_trader swing-scan --help`, `python -m india_trader overnight-universe --help`, `python -m india_trader.swing_corporate_adjust --help` | Passed; CLI help only, no worker or network execution. |
| Full `python -m unittest discover -s tests -v` | 1,688 tests; 4 failures, 1 error, 19 skipped. No Stage 3 failures remained. Remaining failures are outside Stage 3: Stage 4 ORB order expiry, trailing math and broker ledger; Stage 6 mobile tabs; Stage 7 Compose port binding. Log: `C:\Users\prave\AppData\Local\Temp\vscode-agent-codex-sandbox-h6ibDU\stage1-validation-logs\stage3-full-suite-final.log`. |

The deterministic tests cover completed-bar breakout and no-lookahead, 120-session circuit evidence, VIX/regime and dated eligibility gates, five-position/two-sector/nominal-risk limits including pending and partial fills, stale marks, gap/spread restrictions, split/bonus ratios, raw versus adjusted candles, EOD ATR/10-day/15-session exits, catastrophe protection, durable SELL intent recovery, special-session rules, and legacy-policy isolation.

## Account and exchange evidence limits

No representative local swing paper ledger, settings, current Nifty 500 artifact, 120-session official circuit archive, dated Upstox/NSE event responses, or Upstox read-only token was available. The preserved source copy has no `trader/state`, `trader/settings`, or `.env`. Therefore account before/after reconciliation, genuine Nifty 500 coverage, actual NSE event-feed schema/access, authenticated split-action ratios, real session behavior, and the original sell-latency investigation are **blocked by unavailable evidence**. Synthetic fixtures establish code behavior only; they do not establish exchange completeness, source freshness, or profitability. No ledger was migrated or altered.

## Requirement status

| Requirement | Status |
|---|---|
| Completed-bar Donchian breakout, volume/ATR filters, VIX/index regime and independent 120-session circuit filter | Implemented / Passed locally with deterministic tests |
| Next verified NORMAL-session entry, gap/spread handling, fill-time exposure and risk limits | Implemented / Passed locally with deterministic tests |
| Structural EOD exits, catastrophe monitor, durable SELL intents and restart behavior | Implemented / Passed locally with deterministic tests |
| Split/bonus source corroboration, whole-account atomic adjustment and legacy policy isolation | Implemented / Passed locally with deterministic tests |
| Full live Nifty 500/source replay and original 1–2-minute sell attribution | Blocked by unavailable evidence |
| Full repository green status | Failed outside Stage 3; see test result above |

**Stage 4 has not started.** Activation, live provider access, paper-account mutation, deployment and profitability claims remain out of scope.

## Follow-up validation — 2026-11-16

Stage 3 integration exposed a Windows filesystem restriction in the shared
immutable eligibility publisher: `os.link` failed with `WinError 5`. Stage 2
now publishes the fully flushed same-directory temporary file with atomic
`os.rename` on Windows, while retaining the exclusive hard-link path on POSIX.
The Stage 2 fix was committed separately as
`9429a4cdc1382eed4ca1b90ac1a7394a320d0839` and merged into this branch without
combining its source change into a Stage 3 commit.

After that fix, the focused Stage 3 and cross-stage regression matrix ran **219
tests successfully, with 1 symlink test skipped**. It included the Donchian
signals, source-backed event blackout, corporate-action adjustment and
reconciliation, partial-fill limits, EOD/protective exits, recovery, legacy
isolation, broker behavior, and Stage 2 eligibility integration. The
authenticated execution-status API test was excluded because its Starlette
`TestClient` hangs during Windows asyncio socket-pair startup in this local
execution environment. Separately, the complete Stage 2 positional matrix ran
**250 tests successfully, with 1 skipped** after the publisher fix.

`python -m compileall -q india_trader tests`, the `swing-scan`,
`overnight-universe`, and `swing_corporate_adjust` help smoke checks, and
`git diff --check` passed.

The latest full-suite attempt did not complete. `test_a2_runtime_trace` failed
because its Stage 5 paper entry replay returned `MachineError`, so no test BUY
fill was produced. The following `test_a4_full_day` stalled at `TestClient`
startup in Windows asyncio socket-pair creation. These failures are outside
the Stage 3 code paths. No Stage 3 tests failed in the focused matrix.

No authentic Stage 3 market or account artifacts were found in the preserved
source copy: the current official Nifty 500 list, dated 120-session circuit
evidence, authenticated provider payloads, and a representative swing ledger
remain unavailable. This follow-up establishes the local implementation and
fixture gate; it does not establish live source compatibility, operational
observation, or profitability. The Stage 3 profile remains inactive and
paper-only.
