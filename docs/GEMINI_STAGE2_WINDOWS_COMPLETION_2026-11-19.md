# Gemini Stage 2: Windows completion recheck, 19 November 2026

Checkout: `C:\Users\prave\Documents\Codex\2026-11-15\new-chat\work\equity-trading-skill-stage5-checkout`. Publication branch: `codex/gemini-integrated-all-features`, created from the prior integrated branch. Starting HEAD: `2f775a64572aa808c6a4e3e59d588b3752d627d5`; existing uncommitted work was preserved. The separate Git-free source copy was not initialized or changed. All execution remains PAPER_ONLY; no live broker orders, VM deployment, capital reset or ledger restoration occurred.

Python: `C:\Users\prave\AppData\Local\Programs\Python\Python311\python.exe`. Final Windows tests ran with separate temporary directories:

| Gate | Actual result |
| --- | --- |
| `python -m unittest discover -s tests -v` | 1,739 run; 19 skipped; no failures/errors; 804.031 seconds |
| `python -u -m trader.stages123_final_pytest` | 1,935 passed; 21 skipped; 373 passing subtests; 3 existing warnings; 879.59 seconds |
| `python -m compileall -q india_trader` and `git diff --check` | Passed |
| Final authenticated responsive browser checks | 16 passed: baseline and Gemini, each at 320/375/430/768/820/1024/1280/1920px |

The ignored local pytest runner calls `pytest.main(["-q"], plugins=[ScopedDataCredential()])`. Only the existing runtime-trace integration case receives the private read-only data credential in memory; its environment is restored afterward. Synthetic test fills remain synthetic evidence. Logs: `%TEMP%/stages123-final-unittest-20261119.log`, `%TEMP%/stages123-final-pytest-20261119.log`, `%TEMP%/stages123-ui-final-20261119.log`. The three existing warnings concern Starlette/httpx deprecation, a TemporaryDirectory-returning test helper and vendor runpy import order; they were not suppressed. Platform/symlink privilege skips remain skips.

These final complete runs supersede interrupted attempts on 18 November and earlier 19-November test attempts. All Stage 1–3 fixes were present together in the tested working tree; the user subsequently requested one integrated commit on the new branch. The existing Gemini stages and redesign history remain integrated.

Private originals, hashes, source responses and receipts remain outside Git at `C:\Users\prave\Documents\Equity-Trading-Stage5-ForwardStudy-20261116\observations\stages123-revalidation-20261119T072213`. No credential or original account journal is included in the commits.

## Verdict

**Source/local gate: PASS. Overall historical/forward evidence: PARTIAL.**

## Repairs and coverage

`positional_momentum.allocate` accepted negative reserved cash and zero/negative legacy holding marks. Both were reproduced before correction. A negative holding value could create false concentration room. The planner now rejects invalid reservations, nonpositive marks and malformed holding identifiers before proposals. Existing legacy records and exit policies are unchanged.

The Stage 2 focused matrix on 18 November passed **193 tests, 1 skip and 37 subtests** after the two regressions were added; log `%TEMP%/stages123-stage2-final-20261118.log`. All those unchanged strategy tests passed again inside today's complete final suites. Coverage includes skip-month ranking, dated full-universe admission, month-end/holiday/three-session retry, restart, risk-off reductions, sector/capital/fee limits, reservations, partial fills, EOD-only structural exits and legacy isolation.

## Genuine dated-input checks

Both projects completed all 495 stock histories for **18 November 2026**, with zero collector exclusions. Independent recomputation used all 495 saved provider histories and the dated eligibility artifact. **148 stocks ranked** after explicit eligibility/history exclusions. Every admitted stock's 6/12-month skip-month return, 252-session annualized volatility and weighted cross-sectional z-score matched independent calculations. This is a saved-date calculation, not a certified point-in-time historical performance tape.

All 126 dated circuit snapshots were reread without network. Their combined source fingerprint and all 495 securities' 126-, 120- and 5-session counts matched the eligibility artifact. The 229 unverified dynamic/missing-band cases remain ineligible; a numeric partial count is never treated as verified zero hits. Raw CSVs were not retained alongside these derived snapshots; their original source hashes are preserved. Actual circuit CSV re-download/reparse of all 126 dates is not claimed.

The six account copies reconciled and their native account-report paths passed. No monthly rebalance was forced. The observed November dates are not a completed month-end observation. Current source/control preflights remain conservative; complete membership/history alone does not clear unknown safety evidence.

## Evidence still required

- An independent point-in-time historical membership, adjusted-price, sector/surveillance/corporate-action tape with original publication/as-of evidence for historical comparison.
- Completed real positional monthly observations; the current count is zero, not a synthetic replacement for the required months.
- A qualifying scheduled paper-entry/rebalance session and source-to-fill reconciliation when the actual rules admit one.

These are evidence/time limits, not a claim that source code remains absent. No current member list or fabricated bar is substituted for historical evidence, and no profitability claim is made.

## Applied local runtime and final evidence boundary

The validated backend image was applied to both existing isolated local paper projects, with bounded restarts and no volume reset. Exact tested source hashes match all 28 running non-database workers. All six ledgers reconciled after the update. Genuine read-only Upstox completed-daily requests for 18 November succeeded inside each project, wrote new provider segments and left each original audit JSONL byte-for-byte unchanged. These are completed daily bars, not fresh intraday quotes; current live-session readiness is not certified before the market opens.

The optional frontend image retains the mobile wrapping fix; UI services remain disabled unless explicitly started. No port was exposed remotely. The final native UI run passed all 16 baseline/Gemini viewport cases. The earlier notification-status SQLite opening error during replacement was not reproduced after the workers settled; no permanent resilience fix for that unrelated transient is claimed.

Final validation time (IST): 2026-11-19T07:59:03.149611+05:30. See the private release receipt and final chat for integrated commit/push identity.

## Exact primary Windows gate commands

```powershell
& 'C:\Users\prave\AppData\Local\Programs\Python\Python311\python.exe' -m unittest discover -s tests -v
& 'C:\Users\prave\AppData\Local\Programs\Python\Python311\python.exe' -u -m trader.stages123_final_pytest
& 'C:\Users\prave\AppData\Local\Programs\Python\Python311\python.exe' -m compileall -q india_trader
node trader/ui-integration-runner/full-session-run.mjs
git diff --check
```

The two complete suites used separate TEMP/TMP directories; the private pytest helper and evidence scripts remain in the ignored local `trader` directory.
