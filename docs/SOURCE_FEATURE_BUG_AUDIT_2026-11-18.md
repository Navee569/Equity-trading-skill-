# Feature-by-feature source bug audit — 2026-11-18

## Checkout and scope

- Windows checkout: `C:\Users\prave\Documents\Codex\2026-11-15\new-chat\work\equity-trading-skill-stage5-checkout`.
- Branch: `fix/gemini-point5-f11-isolated-paper-workers-2026-11-15`.
- Starting HEAD: `c17ffd75404cecb620eaf7b78a9329b3583e8c04`; starting worktree clean.
- The separate Git-free source copy was preserved. Git was neither initialized there nor used through the parent user-profile repository.
- This is a targeted source and failure-path audit with Windows regression validation, not a claim that every line is formally verified or that all possible defects have been eliminated.
- All reproducers use synthetic in-memory or temporary accounts. No original account was migrated, split, reset, or traded by this audit. PAPER_ONLY and all strategy thresholds/policies remain unchanged.

## Confirmed defects and fixes

| Feature | Reproduced defect | Fix and regression evidence |
| --- | --- | --- |
| Versioned Gemini fees | An earlier delivery SELL appended after a later SELL could reuse the later event's DP charge and incorrectly charge zero DP. | Reject nonchronological history and new fills before calculation. Keep identical fill retries idempotent; same-time separate fills remain valid. `test_earlier_fill_cannot_use_a_future_delivery_dp_charge`. |
| Fee retry semantics | `counterfactual=True` on a post-effective fill stamped the wrong scenario; its identical retry then failed policy validation. | Date selects the persisted scenario; the flag only permits pre-effective examples. `test_post_effective_counterfactual_option_is_retryable`. |
| Backup account coverage | Supported deployment backups omitted the swing and positional ledgers, overnight settings, automation checkpoint, and durable trailing peaks. | Include and validate these optional files; financial ledgers are checked by the existing horizon-specific loader. Restore test proves byte-identical overnight ledgers and preserved cash/settings. |
| Backup portability | Restore eagerly read a default template even when the archive already contained settings, failing on an empty destination. Defaults were also not frozen in archives when no override existed. | Read defaults only when actually needed; archive effective default settings alongside existing accounts. Fresh-destination restore succeeds without an `examples` directory. `test_backup_restores_all_horizons_and_settings_into_fresh_data_root`. |
| Dashboard readiness | Substring matching rendered `UNVERIFIED`, including running-but-unverified workers, green. | Explicit negative/missing-proof statuses precede positive matches, with case normalization. Actual TypeScript classifier is tested through Node; production frontend builds. |
| Explicit paper quantities | The older ticket tool silently truncated fractional simulated-fill/flatten quantities and accepted boolean values. | Reuse whole-number validation before mutation. `test_fractional_or_boolean_fill_quantity_is_rejected_without_mutation`. |
| Risk input handling | Infinite quantities raised raw `OverflowError` instead of a domain validation error. | Reject nonfinite/unrepresentable counts through `RiskError`; preserves the existing whole-number rule. `test_nonfinite_or_unrepresentable_counts_raise_domain_error`. |
| Legacy simulated SELL | Invalid realized P&L could change cash before rejection; malformed text leaked `decimal.InvalidOperation`. | Validate and calculate realized P&L before changing cash, positions or journal state; convert malformed decimal errors to `BrokerError`. Reproduced with invalid text, NaN and Infinity; `test_invalid_realized_pnl_cannot_partially_apply_a_sell` verifies no mutation. |
| Auxiliary persistence | Insider/monitor/cache/latency writers used shared fixed scratch filenames, allowing concurrent replacement collisions. | Unique exclusive scratch files, flush/fsync and atomic replacement through the existing shared helper. Concurrent regression writes preserve an unrelated legacy scratch file. |
| Windows atomic replacement | The concurrent reproducer exposed transient Windows target-sharing errors even with unique scratch files. | Bounded Windows-only retries for `PermissionError`; persistent errors still propagate. No silent success or unbounded retries. |

## Feature review matrix

| Feature / source paths reviewed | Review focus | Outcome |
| --- | --- | --- |
| `strategy_contracts.py`, migration/snapshot integration | Legacy identities, version provenance, retained SELL policy | No additional confirmed defect in reviewed paths; existing contract tests included in full suites. |
| `core.py`, `market_data_manager.py`, market session/calendar and stream paths | Completed candles, timezone/session bounds, quote freshness, explicit unavailable states | No additional confirmed defect in reviewed paths. No new live-session certification. |
| `positional_momentum*`, positional session/EOD integration | Ranking inputs, monthly gates, exposure and pending reservations, risk-off, legacy separation | No additional confirmed defect in reviewed paths; existing positional tests included. |
| `swing_donchian*`, swing session/EOD integration | Next-session admission, gap/ATR/risk limits, existing protection and SELL provenance | No additional confirmed defect in reviewed paths; existing swing tests included. |
| `orb_gemini.py`, `intraday_orb_execution.py`, ORB universe integration | Dated selection, expiry, index/event gates, protective trails and special-session flat-by | No additional confirmed defect in reviewed paths; existing ORB tests included. |
| `auto_paper_broker.py`, `paper_execution.py`, `paper_accounting.py`, fee bridge | Reservations, partial fills, accounting boundaries | Shared fee defects fixed as above; no tariff-rate or original-ledger rewrite. |
| `paper_broker.py`, `risk_manager.py`, entry/budget workflows | Exact-ticket quantities, rejection without mutation, fail-closed inputs | Quantity, overflow and SELL rejection defects fixed. |
| `gemini_costs_stage5.py`, chronological replay integration | Source-to-fill chronology, DP aggregation, retries and persisted fee scenario | Fee chronology and scenario defects fixed; replay tests included. |
| `paper_lifecycle.py`, `overnight_trigger_journal.py` | Exits before entry gates, AI independence, unavailable feed reporting, durable trigger replay | Reviewed code keeps protection independent of new-entry/AI checks and does not manufacture outage fills. |
| `orchestrator.py`, deployment backup | Leases, bounded retries, offline restore and account coverage | Backup defects fixed; worker lease tests included. Backups/restores remain explicitly offline operations. |
| `ai_provider.py`, provider/committee integration | Local ChatGPT login, read-only execution, expiry and unavailable outcomes | No additional confirmed defect in reviewed paths. No live model selection requested. |
| `web_api.py`, settings, frontend status/API integration | Authenticated routes, secret handling, truthfulness of readiness display | Status presentation defect fixed; API/auth tests included. No live UI worker rollout performed. |
| Insider/news/earnings, sector, monitor and latency paths | Public-source parsing and persistence/error boundaries | Shared auxiliary persistence defects fixed; respective existing tests included. |

## Windows validation

Final suites ran after the last source fix, on native Windows:

| Command | Final result |
| --- | --- |
| `python -m unittest discover -s tests -v` | 1,676 run: 1,657 passed, 19 skipped, zero failures/errors; 258.011 seconds. |
| Full `pytest.main(["-q"], plugins=[ScopedDataCredential()])` | 1,810 passed, 20 skipped, 350 subtests passed, 3 warnings; 273.33 seconds. |

Skipped checks are recorded as skipped, not passed. Windows lacks symbolic-link creation privilege for the symlink cases; the optional web-route test explicitly skips this local Windows async runtime. The existing three pytest warnings are Starlette/httpx deprecation, a test helper returning a TemporaryDirectory instead of None, and the vendor Clenow module's runpy import-order warning. None is reported as a newly introduced regression, and no unrelated feature was changed to suppress them.

Full logs: `%TEMP%\source-audit-20261118-final-unittest.log` and `%TEMP%\source-audit-20261118-final-pytest.log`.

Verdict: **PASS for the implemented source fixes and local regression gate**, with the explicit platform skips above. Operational observations and profitability remain outside this source-only gate.

Focused checks during implementation:

- `python -m pytest -q tests/test_gemini_costs_stage5.py tests/test_f01_gemini_paper_fee_integration.py`: 27 passed.
- `python -m unittest tests.test_deployment tests.test_a7_infrastructure tests.test_orchestrator -q`: 21 passed.
- Final affected broker/risk/persistence/stream check: `python -m unittest tests.test_paper_broker tests.test_risk_manager tests.test_auxiliary_atomic_writes tests.test_stream_integration -q`: 29 passed.
- `npm --prefix frontend test`: 2 passed.
- `npm --prefix frontend run build`: passed, 37 modules transformed.
- `python -m compileall -q india_trader`: passed.
- `python -m india_trader --help`, `deploy --help`, `paper-lifecycle --help`: passed.
- `python -m india_trader orb --csv examples/SYNTHETIC_TEST_BARS.csv --as-of 2026-10-28T10:00:00+05:30`: returned `TRIGGERED_LONG` on the repository's explicitly synthetic fixture; this is not market evidence.
- `python -m india_trader plan --entry 1500 --stop 1485 --capital 100000 --tick 0.10 --slippage-bps 10 --fee-buffer 50`: passed paper calculation, 13 shares with explicit unverified tick/cost assumptions; no account event.
- `git diff --check`: passed.

Commands use `C:\Users\prave\AppData\Local\Programs\Python\Python311\python.exe` from the checkout above. Full pytest is invoked through `pytest.main(["-q"], plugins=[...])`: the existing private read-only data credential is injected only for `RuntimeTraceTests::test_full_paper_cycle_calls_original_skill_implementations` and restored immediately afterward. Its value is never printed, committed, or exported to other tests. Unittest runs without this injection.

## Limits and remaining evidence

- Source fixes and local regression tests do not certify fresh feed readiness, current running worker images, authenticated visual layout, or a genuine trading session. No running paper-worker rollout or VM deployment was performed by this source audit.
- Original missing BUY/SELL events, dated point-in-time membership and adjusted prices, special-session observations, actual account contract notes/IPFT evidence, and completed positional months remain open. None was invented or replaced by a synthetic fixture.
- This review does not establish strategy profitability. Existing paper accounts and legacy strategy policies remain intact.
