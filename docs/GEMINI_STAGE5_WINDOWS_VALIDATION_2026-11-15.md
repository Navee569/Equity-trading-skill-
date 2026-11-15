# Gemini Stage 5 Windows Validation — 2026-11-15

## Result

**Stage 5 source and deterministic local test gate: PASS. Independent account/data evidence gate: PARTIAL.**

The fee, historical audit, chronological replay, observation and parallel-paper workflow tests pass on Windows. The final full pytest run reports 1,875 passed, 20 skipped, and 1 failed. The remaining failure is the Stage 1 symlink-parent test, which cannot create a symlink here because Windows returned `WinError 1314` (the required symlink privilege is unavailable). Actual contract notes, point-in-time market history and six running paper ledgers were not available, so no account tariff match or performance conclusion is certified. Stage 6 has not started.

## Baseline and working copy

- Preserved source folder: `C:\Users\prave\Documents\Codex\2026-11-15\new-chat\work\equity-trading-skill`; it remains `.git`-free and unchanged during Stage 5.
- Separate checkout: `C:\Users\prave\AppData\Local\Temp\vscode-agent-codex-sandbox-h6ibDU\equity-trading-commit5e165`.
- Stage 5 branch: `codex/gemini-stage5-costs-replay-2026-11-15`.
- Baseline commit: Stage 4 `54b240896c88f629b9c4744593b4174833f2763c`; worktree was clean at Stage 5 start.
- Environment: Windows PowerShell, Python 3.11.2 at `C:\Users\prave\AppData\Local\Programs\Python\Python311\python.exe`; `TEMP` and `TMP` pointed into the checkout's `test-tmp` directory.
- `PAPER_ONLY` remains enabled. No actual ledger was migrated or written, no isolated comparison sandboxes were created, and no worker or Docker project was started.

## Defects repaired

- `india_trader/private_files.py` (new): centralize exclusive private-output creation. POSIX files receive mode `0600`; on Windows, the writer removes inherited file ACLs and grants full access only to the current SID, SYSTEM and local Administrators. Newly created parallel-study roots receive corresponding inherited directory ACLs. Failed ACL application removes the incomplete output.
- Stage 5 capture, replay, fee-audit, evidence-builder, observer, parallel-preparation and F11 observer outputs now use that writer. The ordinary read-only observer also refuses to overwrite an existing report; previously its `write_text` call could replace an existing file.
- `india_trader/gemini_historical_archive_coverage.py`: a structurally incomplete archive object now records the missing signed closure source instead of raising `AttributeError`.
- `india_trader/gemini_risk_adjusted_comparison.py`: missing historical exposure remains `None` with `exposure_history_complete: false`; it no longer crashes or implies zero exposure.
- `india_trader/gemini_historical_net_acceptance.py`: separate mismatched observation dates from invalid equity/benchmark data, and leave benchmark-excess metrics undefined when the preceding Nifty 500 TRI is unavailable instead of subtracting `None`.
- `india_trader/gemini_operational_review.py`: invalid or incomplete intraday funnel reports keep a stable schema with unknown counts represented as `None`.
- The F03 fixture now includes the required signal session. Other tests now exercise a valid original-cash reservation before reaching the shared-sleeve cash gate, distinguish fully missing history from a missing as-of bar, and correctly expect an unknown source count rather than an omitted field.
- F11's Docker mock now distinguishes `docker volume inspect` from `docker compose` commands. Its Windows output-permission assertion checks that the file has no inherited ACLs; POSIX continues to verify mode `0600`.
- Cross-stage integration assertions now include the four intended Stage 2–4 paper research workers in Compose's service inventory while retaining the frontend-only loopback port checks. The responsive More-menu contract includes the Stage 5 Compare workspace, as required by Point 7.

The Stage 5 fee schedule, existing source ledgers, active strategies and historical fills were not repriced or migrated.

## Local validation

| Check | Result |
|---|---|
| Focused cost, fee audit, replay, evidence builder, capture, observer and parallel preparation tests plus F03/F10, F04–F06, F07–F09, F10–F13, point 3 and F11 tests | Passed: 121 tests. Log: `C:\Users\prave\AppData\Local\Temp\vscode-agent-codex-sandbox-h6ibDU\stage1-validation-logs\stage5-partial-focused-final.log`. |
| Current-head Stage 1 focused suite | Passed: 27 tests. Log: `C:\Users\prave\AppData\Local\Temp\vscode-agent-codex-sandbox-h6ibDU\stage1-validation-logs\stages1-5-final-s1.log`. |
| Current-head Stage 2 positional integration suite | Passed: 262 tests, 1 skipped. Log: `C:\Users\prave\AppData\Local\Temp\vscode-agent-codex-sandbox-h6ibDU\stage1-validation-logs\stages1-5-final-s2.log`. |
| Current-head Stage 3 swing integration suite | Passed: 222 tests, 1 skipped. Log: `C:\Users\prave\AppData\Local\Temp\vscode-agent-codex-sandbox-h6ibDU\stage1-validation-logs\stages1-5-final-s3.log`. |
| Current-head Stage 4 ORB focused suite | Passed: 70 tests. Log: `C:\Users\prave\AppData\Local\Temp\vscode-agent-codex-sandbox-h6ibDU\stage1-validation-logs\stages1-5-final-s4.log`. |
| `python -m compileall -q india_trader tests` | Passed after the final code changes. |
| CLI help for Stage 5 replay, capture, observer, fee audit, evidence builder and parallel preparation | Passed; no account data was read and no output file or worker was created. |
| `git diff --check` | Passed after the final code changes. |
| Full `python -m pytest -q` | 1,875 passed, 20 skipped, 1 failed, 338 subtests passed. The remaining failure is the Stage 1 symlink test blocked by Windows `WinError 1314` privilege. Stage 2–4 Compose service and Stage 5 mobile Compare integration assertions pass. Log: `C:\Users\prave\AppData\Local\Temp\vscode-agent-codex-sandbox-h6ibDU\stage1-validation-logs\stage5-full-pytest-consolidated-final.log`. |
| `docker compose -f compose.yaml config -q` | Not run: Docker CLI is unavailable on this Windows machine. No containers were started. |

The focused tests use synthetic fixtures and temporary paper ledgers. They cover itemized fee arithmetic, same-day delivery DP behavior, partial-fill idempotence, original-note/hash rejection, shared capital, reservations, fee stresses, source gaps, point-in-time membership checks, owner-private outputs, no-overwrite behavior and separate worker projects. They do not represent actual broker notes or exchange history.

## External evidence and account limits

No original Upstox contract note, independently reviewed itemization, authenticated historical Nifty 500 archive, source-bound Level-1 quote tape, complete broker/order journal, or six distinct baseline/Gemini paper ledgers was available. No live provider credentials were used. Therefore the account-specific charge/IPFT match, genuine historical coverage, chronological source-to-fill reconciliation, and independent baseline-versus-candidate observation are **blocked by unavailable evidence**. The 2026 tariff remains a model; `ipft_bps="0"` is an explicit unresolved assumption. Replay outputs remain `REPLAYED_PAPER_ACTIONS_NOT_STRATEGY_EDGE_VALIDATED`; synthetic tests cannot certify edge or profitability.

No Stage 5 fee schedule was activated for new orders, no prior fill or policy snapshot was changed, and no capital allocation was applied to a real account. The illustrative 100,000 INR/sleeve figures in source examples are not actual account balances.

## Requirement status

| Requirement | Status |
|---|---|
| Versioned fee model, itemized components, partial-fill fees and DP-per-scrip/day logic | Implemented / Passed locally with deterministic tests; actual note reconciliation blocked |
| Chronological shared-capital replay, source reservations, matched dates and adverse slippage handling | Implemented / Passed locally with deterministic tests; authentic historical tape unavailable |
| Read-only capture/observer and six-ledger separation | Implemented / Passed locally; no real six-account observations available |
| F11 parallel setup and Windows-private reports | Implemented / Passed locally in mocked/temp tests; Docker unavailable, workers not started |
| Full repository green status | Failed outside Stage 5; see the full pytest result above |

**Stage 6 has not started.** Deployment, account migration, actual tariff certification and profitability claims remain out of scope.
