# Point 6 — Additional audit defects, not an invented sixth Gemini stage

**Branch:** `fix/gemini-point6-special-session-and-nifty500-coverage-2026-11-15`  
**Parent:** `fix/gemini-point5-f11-isolated-paper-workers-2026-11-15`, commit `8a19c9a2aaa680931e210e1270e94caf1dfe66d7`.  
**Source specification:** `Gemini_Strategy_Comparison_and_Change_Plan(3).md`, 14 November 2026, **five** implementation stages. Point 6 here refers to two specifically identified **additional source-audit defects**, not a document-defined Stage 6.

**Scope:** Fix Stage 4's verified NORMAL/SPECIAL session time-exit logic; fix Stage 2's insufficient 400-member Nifty 500 full-history gate. No other trading strategy changes, merging, migration or worker deployment.

## 6A — Gemini intraday ORB time exits on verified special cash sessions

### Defect

Earlier `intraday_orb_execution._flat` returned:

```python
min(time(15, 5), verified_continuous_cash_end_minus_5_minutes)
```

That is correct for regular cash sessions but **incorrect for verified special sessions occurring later in the day** (for example, a Muhurat continuous-cash session). It could submit a premature paper SELL before the actual special-session continuous trading had even begun.

### Fix

- A new `_observed_cash_window` consumes the dated `market_session_runtime.current_window` proof, which checks actual verified exchange status, special-session kind, session time and freshness.
- If the exchange is now closed or the watcher later reports a market-status outage, a previously **observed OPEN_VERIFIED** continuous window is recovered from the same day's immutable watcher record. Reuse requires the date, paper-only flags, real schedule-source identity, ordered same-day start/end and non-future watcher timestamp. This preserves a previously created time-exit obligation without pretending an order could fill after close.
- For a **NORMAL** session, retain 15:05 or five minutes before an earlier verified continuous close.
- For a **SPECIAL** session, use **its verified continuous end minus five minutes**, with no default 15:05 clamp.
- If the actual special cash window is not independently verified, do **not** invent a regular-session 15:05 exit. Emit `ORB_TIME_EXIT_SPECIAL_SESSION_NOT_INDEPENDENTLY_VERIFIED`; still evaluate existing broker bid-price stop/trailing/2R reasons separately and preserve already pending SELLs.
- A verified regular/earlier end from the existing market-session gate still permits a conservative time exit if the watcher is temporarily missing. A calendar-only late special session does not silently become an ordinary trading day.
- Time-exit rows distinguish `ORB_GEMINI_TIME_1505`, `ORB_GEMINI_TIME_VERIFIED_EARLY_CLOSE` and `ORB_GEMINI_TIME_VERIFIED_SPECIAL`. The change does not alter initial stops, target calculations, position quantities, original historical fills or actual broker routing.

**Limitation:** Recording a local paper SELL intent is not proof it executed at a marketable quote. If the broker quote/candle source is unavailable, the order remains pending and the outage is reported. Unvalidated market phases cannot authorize a fabricated simulated fill. The live deployment still needs continuous NSE clock and quote-source validation.

## 6B — Nifty 500 monthly positional signal and order-stage full-universe gate

### Defect

Earlier `positional_momentum_stage.admit` considered a complete universe with any `total >= 400` enough, even though the authoritative `nifty500_universe` source itself requires **495–510 eligible cash-EQ constituent rows**, and the strategy promises one cross-sectional monthly ranking over the actual Nifty 500 universe. A false `complete=True` flag with only surviving liquid names could distort both the ranks and capital allocations.

### Fix

- `positional_momentum_scan.screen` now explicitly obtains the **official current** Nifty 500 constituent master. It refuses a supplied 400-stock survivor subset, duplicates or a 500-stock list with names different from the official set, **before** fetching quote/history data or creating a candidate ranking.
- The resulting `universe_coverage` contains `universe_sha256`, a digest of the official sorted member ticker list with the same newline canonicalization as the already existing overnight-universe checkpoint.
- `overnight_universe.once` carries its authoritative `universe_sha256` into the staged report, so a resumed overnight worker and the final order stage refer to the same source membership.
- `positional_momentum_stage.admit` requires: `complete=True`, `paper_staging_eligible=True`, exact valid count equal to total, zero exclusions, an official count in the source's **495–510** permitted range, and a new independently loaded official master whose length and digest match the saved research report.
- An old incomplete or un-fingerprinted report fails closed rather than being silently promoted to a Gemini BUY; already open positions retain their versioned exit policies, original ledger contents, cash, stop and fee snapshots.

**Important point-in-time distinction:** Current official membership verification for a *live paper monthly scan* is not retroactive historical proof that those tickers constituted the index five or twenty years ago. The independent F10 historical constituent archives remain necessary for all source-to-source backtests and replay results. A recovered last-month scan must not silently assert present constituents were historical; provenance needs Codex review at the relevant date.

## Files changed

- `india_trader/intraday_orb_execution.py` — verified special-session timeout, original observed-session reuse, unresolved clock warning, existing stop/target priority.
- `tests/test_orb_gemini_stage4_time_exit.py` — late-special no-premature-SELL, verified special time exit with missing quotes, after-close proof, no special clock, independent stop SELL.
- `india_trader/positional_momentum_scan.py` — canonical exact official universe check and fingerprint in monthly report.
- `india_trader/overnight_universe.py` — propagates canonical official source membership SHA through night-worker staging.
- `india_trader/positional_momentum_stage.py` — final official full-Nifty500 coverage and digest verification before monthly proposal staging.
- `tests/test_positional_momentum_stage2.py` — 400-member forged completeness, wrong 500-stock SHA, exact-source success path to calendar validation, missing-member rejection and screen subset blocking.

## Codex validation delegated — not executed in this implementation session

```bash
python -m compileall -q india_trader tests
python -m pytest -q tests/test_orb_gemini_stage4_time_exit.py
python -m pytest -q tests/test_orb_gemini_stage4.py
python -m pytest -q tests/test_orb_gemini_stage4_broker_ledger.py
python -m pytest -q tests/test_positional_momentum_stage2.py
python -m pytest -q tests/test_positional_momentum_eligibility_stage2.py
python -m pytest -q tests/test_gemini_stage5_capture.py
python -m pytest -q tests/test_point5_f11_parallel_workers.py
python -m pytest -q
docker compose config -q
```

Before any VM deployment, independently test with authentic NSE cash-session calendar and actual broker witness receipts:

1. Regular session end 15:15 -> normal 15:05 policy.
2. Earlier verified continuous end 15:00 -> 14:55 deadline.
3. Verified 16:00–18:45 special cash session -> 18:40 deadline, no 15:05 false SELL.
4. Verified late special 18:40 due time with quote outage -> existing SELL intent persists, no invented fill; after session close the old original verified window remains retrievable.
5. Unknown special session kind/clock -> explicit missing-proof warning and continued broker-quote stop/target SELL protection.
6. Full current Nifty 500 roster with exactly matching digest, histories, eligibility and official month end -> admissible under normal risk/sector/cash gate; 400-stock survivor subsets and arbitrary 500-stock rosters rejected.
7. Universe checkpoint change during research, missing one historical daily stock, missing source SHA or ambiguous point-in-time index membership -> no new positional BUY.
8. No changes to old legacy holdings, capital, paper-order IDs, fee models, deploy settings or non-strategy features.

**Acceptance:** The source implementation and regression tests are committed. Codex test execution, real market-session replay and complete point-in-time historical evidence are pending. Profit improvement is not asserted. No additional source-defined sixth strategy stage exists. No Docker worker was started and no existing paper account changed.
