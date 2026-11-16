# Gemini Stage 5 Windows Validation — 2026-11-16

## Result

**Stage 5 local implementation and regression gate: PASS. Evidence-dependent
acceptance: PARTIAL.** Fee accounting, journal reconciliation, chronological
paper-action replay, isolated six-ledger tooling, observer logic and private
output safety passed deterministic tests. The full repository suite passed
under the authorized Windows execution context.

## Checkout

- Windows checkout: `C:\Users\prave\AppData\Local\Temp\vscode-agent-codex-sandbox-h6ibDU\equity-trading-commit5e165`.
- Stage 5 branch: `codex/gemini-stage5-costs-replay-2026-11-15`.
- Stage 5 implementation commit before this validation record: `cf84255eea27486fd0fc3254b7839502c01ae51f`.
- Stage 2 Windows audit-publisher and Stage 3/4 validation updates were merged before these checks.
- `PAPER_ONLY` remains enabled. No existing account was changed; no order or deployment was performed.

## Windows checks

| Command | Result |
|---|---|
| `python -m pytest -q tests/test_gemini_costs_stage5.py tests/test_gemini_stage5_fee_audit.py tests/test_gemini_stage5_replay.py tests/test_gemini_stage5_evidence_builder.py tests/test_gemini_stage5_capture.py tests/test_gemini_stage5_observer.py tests/test_gemini_stage5_parallel_prepare.py` | **43 passed**. |
| `python -m unittest discover -s tests -v` | **1,689 passed, 19 skipped**, 395.024 seconds. This run used the authorized Windows execution context so local hard-link, ACL and TestClient checks could run. |
| `python -m compileall -q india_trader tests` | Passed. |
| `python -m india_trader.gemini_stage5_replay --help`, `gemini_stage5_capture --help`, `gemini_stage5_observer --help`, `gemini_stage5_fee_audit --help`, `gemini_stage5_evidence_builder --help`, `gemini_stage5_parallel_prepare --help` | Passed. |
| `git diff --check` | Passed. |
| `docker compose config -q` | Not run: Docker is not installed in this Windows environment. |

The initial restricted-context focused run had two environment-specific
failures: the checkout denied hard-link creation and prevented `icacls` from
removing inherited ACEs. Rerunning those tests outside the restricted context
passed both, and the complete focused Stage 5 suite then passed. This did not
require a source-code change.

## Evidence-dependent limits

The local official NSE membership cache contains 495 eligible EQ constituents
retrieved on 2026-11-16; authenticated Upstox Nifty 500 and India VIX history
each returned 518 daily bars through 2026-11-13. These do not provide a
point-in-time historical constituency archive or execution-level quote tapes.

No genuine six-account baseline/Gemini paper ledgers, original execution
journals for all six profiles, actual Upstox contract notes, or multi-session
parallel observation records were available. IPFT therefore remains an
explicit zero estimate, not an account-verified charge. The fee calculator's
contract-note reconciliation, historical source-to-fill replay, six-ledger
comparison, observation progress and dashboard comparisons passed their
fixture tests only; no empirical performance result or profitability claim is
certified. Pre-March-2026 fees remain 2026-tariff counterfactuals.

**Stage 5 verdict:** source and local code/test gate **PASS**; operational
observation and profitability **NOT ESTABLISHED**; original-data acceptance
**PARTIAL**. The complete repository test suite passed. No VM state was read or
changed.
