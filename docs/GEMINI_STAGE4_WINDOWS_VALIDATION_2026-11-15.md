# Gemini Stage 4 Windows Validation — 2026-11-15

## Result

**Stage 4 source and deterministic local test gate: PASS. Live/source evidence gate: PARTIAL.**

The versioned Gemini ORB flow passed its targeted and integration tests on Windows after fixing an expired-order handling defect and correcting two stale assertions. No Stage 4 failures remained in the full repository run. Actual Upstox/NSE data, local paper-account history and Docker Compose validation were unavailable in this environment. Stage 5 has not started.

## Baseline and working copy

- Preserved source folder: `C:\Users\prave\Documents\Codex\2026-11-15\new-chat\work\equity-trading-skill`; it remains `.git`-free and unchanged by Stage 4 work.
- Separate checkout: `C:\Users\prave\AppData\Local\Temp\vscode-agent-codex-sandbox-h6ibDU\equity-trading-commit5e165`.
- Stage 4 branch: `codex/gemini-stage4-intraday-orb-2026-11-15`.
- Baseline commit: Stage 3 `dba766926033e2b994e3670ee9c6b7de5a40f23a`; working tree was clean at Stage 4 start.
- Environment: Windows PowerShell, Python 3.11.2 at `C:\Users\prave\AppData\Local\Programs\Python\Python311\python.exe`; `TEMP` and `TMP` pointed into the checkout's `test-tmp` directory.
- `PAPER_ONLY` remains enabled. The candidate profile was not activated; no live order path, paper account mutation, or deployment was used.

## Defects and regressions repaired

- `india_trader/auto_paper_broker.py`: check the original Gemini ORB order expiry before validating quote freshness. Previously an expired pending BUY with the expected now-stale quote raised `ValueError` before it could be cancelled, leaving the expired BUY pending. It now records `CANCELLED` with `ORB_SIGNAL_EXPIRED_BEFORE_FILL` before quote checks. A naive fill clock is rejected without mutating the order or writing a naive journal timestamp.
- `tests/test_orb_gemini_stage4.py`: update the cost-aware breakeven assertion. With ₹5 entry fees over 10 shares and ₹0.30 expected exit fee/share, the breakeven is ₹100.80; the two-bar low cannot lower that stop.
- `tests/test_orb_gemini_stage4_broker_ledger.py`: assert ₹12.65 Stage 5 marked execution fees for this 100-share fill and the resulting ₹89,837.35 cash. The prior ₹89,850 expectation ignored the active fee marker and contradicted the fee engine used by the broker.

## Local validation

| Check | Result |
|---|---|
| Stage 4 focused unittest command: ORB math, top-25 source, macro blackout, broker ledger, time exits, intraday decisions, execution safety, and data sources | Passed: 70 tests. Log: `C:\Users\prave\AppData\Local\Temp\vscode-agent-codex-sandbox-h6ibDU\stage1-validation-logs\stage4-focused-final.log`. |
| Integration tests: market engine, AI committee, paper lifecycle compatibility, dynamic sessions, entry invalidation, and Stage 5 fee bridge integration | Passed: 144 tests. Log: `C:\Users\prave\AppData\Local\Temp\vscode-agent-codex-sandbox-h6ibDU\stage1-validation-logs\stage4-integration-final.log`. |
| `python -m compileall -q india_trader tests` | Passed. |
| `git diff --check` | Passed before commit. |
| `python -m india_trader market-engine --help`, `python -m india_trader ai-committee --help`, and `python -m india_trader.intraday_orb_universe --help` | Passed. |
| `python -m india_trader.intraday_orb_universe status --root .` | Correctly returned `ORB_RESEARCH_UNAVAILABLE` (exit 2); no current verified preselection artifact is present, so no new signal authorization is inferred. |
| `docker compose config -q` | Not run to completion: `docker` is not installed or available on PATH in this Windows environment. No service was started. |
| Full `python -m unittest discover -s tests -v` | 1,689 tests; 2 failures, 19 skipped. No Stage 4 failures remained. The two failures are outside Stage 4: Stage 6 responsive mobile tabs and Stage 7 Compose loopback-port binding. Log: `C:\Users\prave\AppData\Local\Temp\vscode-agent-codex-sandbox-h6ibDU\stage1-validation-logs\stage4-full-suite-final.log`. |

The deterministic tests cover top-25 membership/source freshness, VIX/index regime, first volume-qualified three-bar ORB, ATR warmup, opening gap, spread and quote age, signal expiry, fill-time risk and fees, 1.2R fee-aware stop, 1.5R two-bar trail, special-session rejection and exits, macro/calendar evidence, durable time-exit intent, and journal/cash reconciliation.

## Account and exchange evidence limits

No representative local intraday paper ledger, settings, current official Nifty 500 preselection, Upstox Analytics token, verified live VIX/index feed, or genuine NSE event/session proof was available. The preserved source copy has no `trader/state`, `trader/settings`, or `.env`. Therefore provider payload compatibility, current 500-member coverage, current event/holiday proof, actual session timing, broker-specific cost reconciliation and local before/after ledger comparison are **blocked by unavailable evidence**. Tests mock external source readers and verify fail-closed behavior; they do not establish live feed completeness, profitability, or an account contract-note fee match. No ledger was migrated or altered.

## Requirement status

| Requirement | Status |
|---|---|
| Version-isolated legacy and Gemini ORB paths; completed opening bars and first qualified breakout | Implemented / Passed locally with deterministic tests |
| Full-universe research gates, top-25 admission, dated event and macro proof | Implemented / Passed locally with fixtures; live source coverage unavailable |
| Fresh quote, gap/spread, 5-minute expiry and final fill-time risk controls | Implemented / Passed locally |
| Actual-fill stop/2R target, cumulative fee-aware trailing, protective and time exits | Implemented / Passed locally |
| Canonical order, fill journal, fee and cash reconciliation | Implemented / Passed locally using the configured paper fee model; actual contract-note reconciliation unavailable |
| Compose configuration parse | Blocked because Docker CLI is unavailable |
| Full repository green status | Failed outside Stage 4; see full-suite result above |

**Stage 5 has not started.** Profile activation, live provider validation, deployment and profitability claims remain out of scope.
