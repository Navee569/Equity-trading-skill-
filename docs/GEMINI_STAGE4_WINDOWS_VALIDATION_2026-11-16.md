# Gemini Stage 4 Windows Validation — 2026-11-16

## Result

**Stage 4 source and deterministic local gate: PASS. Operational evidence: PARTIAL.**
The versioned ORB rule set, full-universe selection fixtures, macro/event
blackouts, paper fill rechecks, expiry, trailing exits and durable time exits
passed focused Windows tests. No Stage 4 focused failure reproduced. The full
repository suite did not complete; see below.

## Checkout

- Windows checkout: `C:\Users\prave\AppData\Local\Temp\vscode-agent-codex-sandbox-h6ibDU\equity-trading-commit5e165`.
- Stage 4 branch: `codex/gemini-stage4-intraday-orb-2026-11-15`.
- Stage 4 source commit before this validation record: `54b240896c88f629b9c4744593b4174833f2763c`.
- Stage 3 and Stage 2 Windows audit-publisher fix were merged into the Stage 4 branch before running tests.
- `PAPER_ONLY` remains enabled. No strategy profile was activated, and no order or deployment was performed.

## Windows checks

| Command | Result |
|---|---|
| `python -m pytest -q tests/test_orb_gemini_stage4.py tests/test_intraday_orb_universe_stage4.py tests/test_orb_macro_stage4.py tests/test_orb_gemini_stage4_broker_ledger.py tests/test_orb_gemini_stage4_time_exit.py` | **37 passed**. |
| Stage 4 cross-stage matrix: `python -m unittest tests.test_market_engine tests.test_paper_lifecycle tests.test_ai_special_session_runtime tests.test_f07_special_session_authorization tests.test_live_special_session_data_integration tests.test_full_rotation_1000_fifo_latency tests.test_nifty500_upstox_only tests.test_nifty500_daily_refresh tests.test_nifty500_all_strategy_policy tests.test_source_audit_nifty500_sync tests.test_strategy_contracts -v` | **167 passed, 1 skipped**. |
| `python -m unittest tests.test_intraday_execution_safety tests.test_intraday_sources tests.test_intraday_decisions -v` | **33 passed**. |
| `python -m compileall -q india_trader tests` | Passed. |
| `python -m india_trader --help` | Passed. |
| `git diff --check` | Passed. |
| `docker compose config -q` | Not run: Docker is not installed in this Windows environment. |
| `python -m unittest discover -s tests -v` | **Not completed.** `test_a2_runtime_trace` failed because the paper entry replay returned `MachineError`, so no simulated BUY fill was produced. The next test, `test_a4_full_day`, stalled while Starlette `TestClient` initialized a Windows asyncio socket pair; the run was interrupted. These are outside Stage 4's focused paths. |

## Coverage and limits

The deterministic matrix covers all-500 input handling and top-25 ranking,
NSE session gates, stale or wide quote blocks, gap and volume rules, macro/event
blackouts, partial fills, risk and sector caps, actual-fill R targets, cumulative
breakeven and two-bar trails, pending-order expiry, 15:05 exits, missing-depth
SELL intents, and legacy contract/account isolation. The broader matrix covers
the shared scanner, market engine, simulated paper lifecycle, special sessions,
stream rotation and Nifty 500 policy.

The local official Nifty 500 cache contains 495 eligible EQ constituents and
Industry labels, retrieved from the official NSE archive on 2026-11-16 at
10:43 IST. Authenticated Upstox Nifty 500 and India VIX histories each returned
518 daily bars through 2026-11-13. Those records do not demonstrate current-day
five-minute coverage, same-session quote freshness, or successful full-500
nightly screening. A current-session end-of-day research run is not available
before the close. No original Gemini intraday account journal was available for
reconciliation, and no live market observation was performed.

**Stage 4 verdict:** local implementation and fixture gate **PASS**; operational
observation **PARTIAL**. This does not establish profitability or a live
trading edge. Stage 5 was not started.
