# Step 12 — Development-branch publication and QA report

## Approved scope and release boundary

The original source-reuse implementation order says: **“Step 12: Publish the completed implementation to the new repository's development branch and provide a QA report.”** This report records the published software integration and its verification. Step 13 is outside this release. No merge to `main`, original-repository edit, or real broker order is authorized here.

- Destination: `Navee569/Equity-trading-skill-` (private).
- Development branch: `development/source-reuse-integration`.
- Step 11 verified baseline: `a9a18fd997a5c33fe183da3426e290845589387a`.
- Frozen destination `main`: `32bfd22b748be90952197325d07061733aaac71b`, the independent import of original `Day-Trader-INDIA` commit `fafa3548f607df01ef90622afd7fef79cd669aef`. The baseline provenance record gives Git tree `43e220a9a6ebe9803ab1a49cced11109851c816b`.
- Final Step 12 HEAD and CI run must be taken from the branch after this report commit; an earlier green run cannot accept a later HEAD.

## Step 11 prerequisite independently checked for this release

The final Step 11 run at https://github.com/Navee569/Equity-trading-skill-/actions/runs/41687884605 checked out exactly `a9a18fd997a5c33fe183da3426e290845589387a`. Its job concluded success. The log says `Ran 798 tests` and `OK`. The read-only preflight, React production build, SQLite Compose configuration, and PostgreSQL Compose configuration each concluded success. This verifies the Step 11 software gate; it does not verify real history, strategy returns, local Windows deployment, or a live feed.

The development branch was 95 commits ahead of destination `main` and zero behind when compared before this report. Its existing implementation is already published. This report adds delivery evidence only.

## Source reuse and release inventory

The comparison of frozen `main` to the Step 11 baseline identifies the following release changes. This is a path inventory, not a claim that every line in an added integration file was copied unchanged.

| Class | Paths and purpose |
| --- | --- |
| Reused original application unchanged | Existing Day Trader INDIA backend, frontend, paper ledger, AI committee, data-provider and deployment files absent from the development diff remain at the frozen baseline. Existing intraday workflows are retained. |
| Reused third-party source | `vendor/momentum_swing_india/` and `vendor/clenow/` were imported with licenses and source manifests; see `docs/STEP4_SWING_SOURCE_MANIFEST.json` and `docs/STEP6_CLENOW_SOURCE_MANIFEST.json`. Their strategy algorithms are called through adapters. |
| Modified original integration points | `india_trader/__main__.py`, `deployment.py`, `orchestrator.py`, `paper_costs.py`, `web_api.py`, `web_dashboard.py`, `web_settings.py`; `frontend/src/App.tsx`, `api.ts`, `styles.css`, `types.ts`; `compose.yaml`, `compose.fyers.yaml`, `compose.upstox.yaml`, `compose.postgres.yaml`, `.github/workflows/ci.yml`, and `tests/test_deployment.py`. |
| New application adapters and safeguards | `india_trader/swing_scan.py`, `positional_scan.py`, `research_history.py`, `overnight_settings.py`, `overnight_paper.py`, `overnight_ai.py`, `overnight_automation.py`, `backtest_archive.py`, `overnight_backtest.py`, `nse_eod_archive.py`, `step11_audit.py`. These are integration or missing-capability files, not replacement strategy, ledger, or AI stacks. |
| New frontend views | `frontend/src/OvernightDesk.tsx` and `OvernightSettings.tsx` extend the existing React application. |
| New tests and supporting files | `tests/test_step4_swing_source.py`, `test_step5_swing_daily.py`, `test_step6_positional.py`, `test_step7_research_provenance.py`, `test_step8_overnight.py`, `test_step9_ai_and_api.py`, `test_step9_monitor.py`, `test_step9_overnight_automation.py`, `test_step10_archive.py`, `test_step10_backtest.py`, `test_step10_dashboard.py`, `test_step10_nse_archive.py`, `test_step11_integrated_acceptance.py`; `requirements-swing.txt` and `requirements-positional.txt`. |
| New documentation | `docs/STEP3_BASELINE_PROVENANCE.md`, Step 4–11 source, integration, QA, and Codex handoff documents, plus this Step 12 report. |

Source import and nonduplication details are in the Step 3–11 documents. No broad rewrite is claimed as a Step 12 change.

## QA matrix and acceptance rules

| Gate | Evidence / status |
| --- | --- |
| Python regression and integrated tests | Step 11 baseline: 798/798 on exact SHA in run 41687884605. Step 12 requires a new run at its final HEAD. |
| React production build | Passed in Step 11 baseline run; rerun on Step 12 final HEAD. |
| SQLite and PostgreSQL Compose configuration | Both passed in Step 11 baseline run; rerun on Step 12 final HEAD. These checks parse configuration; they do not prove live service startup. |
| Paper runtime preflight | Passed at the Step 11 baseline with `SAFE_NOT_CONFIGURED`, `orders_possible=false`. Rerun on Step 12 final HEAD. |
| Branch isolation | Publish only to `development/source-reuse-integration`. Compare with frozen `main`; do not merge or modify original source. |
| Windows-local acceptance | **DELEGATED TO CODEX, NOT TESTED HERE** under Rule 3. Its outcome is not counted as a GitHub gate. |
| Step 10 historical data and performance evidence | **DELEGATED TO CODEX, NOT PASSED** under the user's one-time Step 10 exception. No extension of this exception to Step 11 or 12. |
| Real broker orders | Prohibited; this release is paper-only. |
| Final Step 12 software acceptance | Requires successful full GitHub Actions run whose checked-out SHA exactly equals the final development HEAD, with all gates above green. Record final SHA, run URL and test count in the release response. |

## Known limitations

The offline NSE-format importer and replay are software-verified on synthetic fixtures. No independent point-in-time constituent history, complete corporate-action adjustments, historical exchange calendar, contract-note-level charges, real-data out-of-sample evaluation, or broker fill feasibility has been certified. A green CI result and `SAFE_NOT_CONFIGURED` preflight do not approve strategy profitability, real-time feed quality, unattended Windows deployment, or exchange execution. Backtest acceptance remains `NOT_ACCEPTED`; do not turn a report into an approved trading signal.

## Codex Windows handoff — pending, separate from GitHub gate

1. Check out the **final Step 12 development commit**. Record the exact SHA, Python/Node/Docker/Windows versions, sanitized output and any defects.
2. Run `python -m unittest discover -s tests -v`, `python -m india_trader step11-preflight --root .`, `npm ci && npm run build` in `frontend`, and both Compose configuration checks.
3. Verify one-click Windows startup and settings persistence in the existing dashboard with no credentials in logs or reports. Confirm default preflight is safe but does not claim runtime readiness.
4. In disposable paper accounts, exercise independent swing and positional capital, staged next-session fills, protective exits, restart recovery, duplicate suppression, provider failure and AI-disabled handling. Confirm the original intraday account is unaffected and no live order API is called.
5. Review Step 10's outstanding genuine historical membership, exchange prices, corporate actions, calendars, costs and out-of-sample performance separately. Record `PASS`, `FAIL` or `NOT_TESTED` with provenance; never infer acceptance from synthetic fixtures.
6. Return a signed-off local QA receipt tied to the exact SHA. A local result is reported separately and cannot replace a missing GitHub CI run.

The development branch may be accepted for Step 12 software publication only after its final-head CI is green. Stop at Step 12.
