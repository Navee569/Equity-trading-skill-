# Point 6 and accumulated repair validation — 24 December 2026

Follow-up: the six test-fixture failures recorded below are repaired in
[SIX_TEST_FIXTURE_REPAIR_2026-12-24.md](SIX_TEST_FIXTURE_REPAIR_2026-12-24.md).
The results here describe the earlier Point 6 release, not the latest suite.

## Scope and verdict

Point 6 is the false RBI meeting-calendar revision warning from the 23 December
VM audit, not a strategy change. HTML navigation/content changes previously
compared unequal even when all 18 published meeting dates were unchanged.
The repair compares validated fiscal-year meeting facts, retains original HTML
and immutable prior-cache/candidate provenance, and requires an exact explicit
one-shot review fingerprint for an actual date change. A persistent pending
review also blocks consumers of the old cache. Invalid/missing/tampered evidence
still blocks new entries. Protective exits do not depend on calendar refresh.

The bounded original-source writer uses a short temporary basename so long
Windows checkout paths do not exceed the legacy path limit during atomic saves.

All accumulated Points 1–5 code repairs are included in this release. Their
historical implementation notes describe earlier deferred tests accurately;
the validation results below supersede those earlier NOT RUN statements.
Point 5 remains PARTIAL: provider-issued valuation evidence is still missing
for NATCOPHARM, OLAELEC, HEGAM and VEDL. The reviewed-record registry remains
empty. Passing synthetic tests does not clear those four production exclusions.

## Genuine RBI replay

Fetched the official RBI AnnualPolicy HTML through the existing VM reader and
replayed the original bytes against an isolated copy of its existing cache.
No production state was changed during this check.

- Previous source SHA-256: b5816fa84bb68a8101e3691a7c1ec12eec04a373cfc24c0f70a2186b4a1da1ac
- Fresh original source SHA-256: fa946155b35c0b2658b868f6d673ecbbc437aee5f2a9c2e0a9e086758cf6b593
- All 18 meeting dates identical: PASS.
- Refresh result: OFFICIAL_PAPER_MACRO_CACHE_UPDATED.
- Semantic fingerprint: 069d62fe8943b2663fdaa520b927b54f6a55640f49064beec69da5b8269422a1.
- Original HTML and prior cache retained in the ignored local simulation folder.

## Windows validation

Checkout: C:\Users\prave\Documents\Equity-Trading-Integrated
Branch: codex/gemini-integrated-all-features
Starting HEAD: 49be06cc351fe39c81805281b2ff92d50b77340e.
Commands use C:\Users\prave\AppData\Local\Programs\Python\Python311\python.exe.

1. `python -m pytest -q tests/test_macro_schedule_revision.py tests/test_orb_macro_stage4.py tests/test_partial_01_03_fee_macro_buy_proofs.py`
   — 36 passed, including original-source tamper, changed-date pending review,
   exact fingerprint approval, no silent reversion, and Windows long-path save.
2. `python -m pytest -q tests/test_kotak_peak_entry_boundary.py tests/test_swing_preopen_credentials.py tests/test_intraday_preselection_recovery.py tests/test_quote_protection_gaps.py tests/test_price_adjustment_gap_repair.py tests/test_valuation_record_recovery.py`
   — 129 passed, 1 skipped, 51 subtests passed. The skipped check requires Windows
   symlink privilege. These tests do not certify missing genuine adjustments.
3. `python -m compileall -q india_trader` — PASS.
4. `python -m india_trader.orb_macro_official_sync --help` — PASS.
5. `docker compose -f compose.yaml -f compose.upstox.yaml config --quiet` — PASS
   on Windows; existing VM configuration also validated without printing secrets.
6. `git -c core.autocrlf=false diff --check` — PASS.
7. First full `python -m unittest discover -s tests -v`:
   2,100 tests; 5 failures, 1 error, 21 skipped; 351.520 seconds.
8. First full `python -m pytest tests -q`:
   2,298 passed, 6 failed, 23 skipped, 501 subtests passed; 361.67 seconds.
   Final full runs after the Windows temporary-name repair are recorded below
   when completed. Full logs are retained under ignored
   trader/simulations/release-validation-20261224/.

## Six existing full-suite failures — independently reproduced

The same six failures reproduce from `git archive HEAD` in a separate local
baseline source copy: 6 failed, 27 passed, 1 skipped, 32 subtests passed.
The release source gives the identical six failing cases:

- test_a2_runtime_trace: test_full_paper_cycle_calls_original_skill_implementations
- test_a5_failure_drills: test_duplicate_worker_state_events_and_paper_decision_are_once_only
- test_a5_failure_drills: test_restart_during_partial_order_does_not_duplicate_fill
- test_a6_autonomous_replay: test_three_saved_sessions_apply_as_of_gate_and_reconcile_net_pnl
- test_ai_api_portfolios: test_closed_trade_history_and_charges_are_archived
- test_ai_api_portfolios: test_open_position_refuses_and_failed_transition_rolls_back

Cause: these fixtures consume examples/paper_lifecycle_config.json with
ai_debate_enabled=false while expecting committee-approved simulated fills.
The direct path instead requests its own historical replay, whose data is not
supplied by these fixtures, yielding MachineError / no BUY. Later assertions
then find no partial fill, closed trade or open position. This is not evidence
that the portfolio reset bypasses a real open position.

As a diagnosis only, changing that flag to true in the isolated baseline copy
makes all four files pass: 33 passed, 1 skipped, 32 subtests passed. Its source
was restored afterward. No application default or unrelated feature was changed
to make this release appear green. The full repository suite is NOT green.

## Deployment constraints

Deploy only the committed source, preserving the persistent trader_data and
codex_home volumes, paper ledgers, histories, settings and staged batches.
A private account checkpoint was saved on the VM before deployment; never
restore it automatically or overwrite active account state. No forced orders,
expired batch restoration, live broker execution, or whole-stack/VM restart.
Only services executing changed quote/protection, evidence, preselection or
macro code need replacement; healthy infrastructure remains running.

## Genuine account-copy checks before deployment

Read-only replay of the private VM checkpoint with the new source reconciled all
three existing ledgers BALANCED. Intraday: cash 199178.16, 0 positions, 26 orders,
39 fill events. Swing: cash 136653.36, 2 positions, 7 orders, 3 fill events.
Positional: cash 167897.81, 6 positions, 11 orders, 8 fill events. Reservations
were zero in each. No file was restored into production.

The positional monitor was already unhealthy before deployment. Its actual
failure was the known Point 1 KOTAKBANK entry-baseline peak artifact. The new
source successfully recovered the genuine copied position's authoritative peak
520.07, without inventing a later timestamp or larger pre-entry high.

## Final complete-suite rerun after the final source repair

- `python -m unittest discover -s tests -v`: 2,100 tests in 418.386 seconds;
  5 failures, 1 error, 21 skipped — exactly the six baseline cases above.
- `python -m pytest tests -q`: 2,299 passed, 6 failed, 23 skipped,
  501 subtests passed, 3 warnings in 427.95 seconds — the same baseline cases.
- No additional regression failure was found. Full suite verdict remains
  NOT GREEN because the existing fixture failures were preserved and disclosed.
- Original-data valuation certification remains OPEN; no safety bypass or
  synthetic evidence was registered to clear any production stock.
