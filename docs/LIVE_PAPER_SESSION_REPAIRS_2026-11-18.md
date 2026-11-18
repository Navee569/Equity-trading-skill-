# Genuine Windows paper session and live defect repairs — 2026-11-18

## Scope and verdict

PARTIAL operational validation. The requested 30-minute observation was actually recorded from **11:08:55.791788 to 11:38:57.874017 IST** (1,802.08 seconds; 61 samples). Repairs and live verification continued afterward. This was not an uninterrupted healthy session: startup, source-readiness, scanner and journal failures are retained in the evidence. It does not certify profitability, market-close settlement, or all five Gemini stages operationally.

Work occurred in the proper Windows Git checkout `C:\Users\prave\Documents\Codex\2026-11-15\new-chat\work\equity-trading-skill-stage5-checkout`, branch `fix/gemini-point5-f11-isolated-paper-workers-2026-11-15`, starting at clean HEAD `22600c93ccdfd0cffad355ffbe1c57db32116fc4`. That merge already includes the redesigned UI and Gemini stages. The separate Git-free source copy was preserved. No VM validation, live broker order connector, account reset, forced signal, volume deletion or factory reset was used.

## Genuine observations

- Docker Desktop was initially stopped. Restored the two existing isolated Compose projects, preserving the six account ledgers. Added the merged source's macro-source worker to each existing isolated override after backing up and checking its exact plan. Thirty paper/data workers are running; dashboard services were not newly exposed.
- All **366 sampled financial reconciliations passed** across six independent accounts. No new orders or fills occurred in the requested window. At 12:28 IST all six accounts reconciled again, with no new fills.
- Baseline Swing retained three existing holdings and **four staged BUY actions in one batch**. Its legacy model settles using the next completed session's EOD/close data, subject to cash, position and price gates. A midday BUY was not due; four staged actions do not promise four eventual fills. Gemini Swing had no staged BUY and its last completed EOD regime was RISK_OFF.
- Both full feeds subscribe to all **495 members in the actual published Nifty 500 file**. This is subscription coverage, not proof that every security has a currently executable quote. The protected/candidate depth cache is separate and can be empty in a flat account.
- Genuine authenticated read-only Upstox quotes and completed 1-minute/5-minute candles were saved for three securities around 11:12 and 12:05 IST. Series advanced from 117/23 to 170/34 bars, with completed timestamps, chronological unique bars and positive volumes. Seven held/staged Swing securities also had fresh direct quotes at a separate check. No Yahoo substitute was represented as Upstox.
- Gemini preselection recovered from DATA_INCOMPLETE (18 source failures) to READY: **495 checked, 469 excluded, 26 qualified, 25 selected, zero source failures**. Research selection is not staging or authorization. At 12:23 IST the next natural Gemini detail cycle verified both candidates and recorded MONITORING / ORB_NO_QUALIFIED_FRESH_BREAKOUT, with no new signal.
- Genuine official RBI HTML contains the 2026–27 annual schedule inline. Original response bytes and SHA256 were retained; the parser was corrected rather than inventing publication evidence.

## Defects repaired

1. ORB's valid shorter histories were blocked by a generic 260-session fetch minimum. Fetch genuine short histories and retain ORB's own strict 51-aligned-session and independent eligibility requirements. Live retry scheduling also uses the actual current clock while explicit replay clocks stay deterministic.
2. Official RBI inline annual schedule discovery required an anchor. Accept only the annual heading's immediately following complete meeting table and retain the complete original response fingerprint.
3. A trailing comma stored the READY scanner premarket report as a tuple/JSON list, causing repeated scanner crashes. Store a mapping; faithfully recover the exact existing one-report list. Unexpected shapes still fail.
4. Newly generated Gemini cycle summaries were acquiring legacy labels during migration. Stamp new cycles with the actual account contract before migration; historical records and financial values remain untouched.
5. Shared trailing-peak/journal locks contended between stream and protection workers. Add bounded journal-only waits; financial cycle locks remain nonblocking. Persistent contention remains a visible failure.
6. Windows bind-backed atomic replacement exposed check/stat/read races. Read bounded regular JSON files through a single handle and retry transient coherent reads. Retain malformed-state, identity, file-type, size and symlink protections. Retry only the same observed quote, never a fabricated tick or price.
7. Partial depth/stale quotes were confused with durable journal-write failures. Keep them unusable and distinguish source readiness from genuine latched durable failure. Preserve safe failure diagnostics and independent protection monitoring.
8. A verified Gemini candle series with no fresh qualifying breakout was labeled DATA_UNAVAILABLE. Only the exact `ORB_NO_QUALIFIED_FRESH_BREAKOUT` outcome now means MONITORING / NOT_TRIGGERED. Malformed feeds still fail and no signal/order is created.

Focused restart rollouts changed only affected local workers. Running worker source fingerprints were compared with the working copy. The original observation is not rewritten into a clean replay; repair and restart gaps cannot be recovered as genuine missed ticks.

## Windows validation

Interpreter: `C:\Users\prave\AppData\Local\Programs\Python\Python311\python.exe`. Commands run from the proper checkout above.

```powershell
$py = 'C:\Users\prave\AppData\Local\Programs\Python\Python311\python.exe'
& $py -m pytest -q tests/test_market_engine.py tests/test_intraday_orb_universe_stage4.py tests/test_orb_gemini_stage4.py tests/test_orb_gemini_stage4_time_exit.py tests/test_paper_lifecycle.py tests/test_strategy_contracts.py tests/test_f02_policy_contract_migration.py tests/test_r10_trailing_peak_restart.py tests/test_audit_stream_journal_hardening.py tests/test_partial_01_03_fee_macro_buy_proofs.py
& $py -m unittest discover -s tests -v
& $py -m compileall -q india_trader
& $py -m india_trader --help
& $py -m india_trader market-engine --help
& $py -m india_trader paper-lifecycle --help
git diff --check
```

Focused final result: **145 passed, 4 skipped, 17 subtests passed**, 20.24 seconds. Full-suite final result: **1,717 tests run, no failures, 19 skipped (633.503 seconds)**. Compilation, CLI help and diff whitespace checks passed. Skipped checks are Windows symlink-privilege checks and the optional local async-runtime check; they remain skipped. synthetic fixtures are not real trading or performance evidence. Earlier full runs passed but are not substituted for the final post-change run. The frontend was not changed by these repairs; the integrated UI validation remains documented in `GEMINI_STAGES_1_5_UI_INTEGRATION_2026-11-18.md`.

Private genuine source payloads, original paper-account snapshots, decisions, journal references, hashes, installer/build logs and final runtime receipts remain outside Git under `C:\Users\prave\Documents\Equity-Trading-Stage5-ForwardStudy-20261116\observations\live-monitor-20261118-a`. No credentials or original financial records are included in this commit.

## Remaining limits

Per-security stale/missing quotes and live exchange-status outages must still block execution and remain visible. Full-feed occupancy and a passing source sample do not prove all 495 securities simultaneously fresh. The observation contained genuine intraday defects, so zero fills cannot be described solely as strategy rejection. EOD staged-order settlement was not observed. Missing original historic SELL/fill records, independently dated historical constituents and adjusted prices, real special-session evidence, account-specific contract notes/IPFT evidence, and completed positional monthly cycles remain open. These cannot be supplied by this session or synthetic tests. Workers remain running; this report does not imply continued assistant monitoring after delivery.
