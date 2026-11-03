# Step 4 — Exact Momentum Swing Source Reuse

**Acceptance scope:** Import the audited MIT swing source unchanged, prove source integrity and execute calculator smoke tests. No strategy-to-broker integration in Step 4.

## Source and licensing

- Upstream: https://github.com/kumrohit/momentum_swing_india
- Pinned upstream commit: `7e3443bc00fb8f0639406dcfcf4e4e39a08968bb`
- Source path: `vendor/momentum_swing_india/`
- All 11 selected upstream files copied with exactly matching Git blob hashes. See `docs/STEP4_SWING_SOURCE_MANIFEST.json`.
- MIT license retained verbatim at `vendor/momentum_swing_india/LICENSE`.
- Copied source: unmodified `backend/strategy.py`, `backend/position_sizing.py`, `backend/data_fetcher.py`, `backend/universe.py`, `backend/app.py`, `scripts/update_universe.py`, original strategy and research docs, original requirements and README.
- Not copied: upstream `.gitignore` and `frontend/index.html` — do not replace the primary app's security defaults or React UI.

## Source integration contract

- Native namespace imports resolve the actual original modules: `vendor.momentum_swing_india.backend.strategy` and `.position_sizing`.
- Original strategy functions are reused, not reimplemented: `momentum_score`, `ema`, `sma`, `rsi`, `atr`, `evaluate`, `market_regime`, `size_position`, `delivery_costs`.
- All trading quantities produced here are research/signal calculations only; no new broker order path exists.
- Pinned primary backend owns market data, paper broker, accounting, risk management, scheduler, AI and the React dashboard.
- Vendored original FastAPI server and Yahoo downloader are reference source only; they are not registered in or invoked by the primary app.
- No second UI, no independent paper ledger, no real-order capability.

## Tested acceptance evidence

- Source hashes: the GitHub destination tree was compared to the original pinned swing tree, with 11/11 copied blobs identical.
- Tests: `tests/test_step4_swing_source.py`, 12 new tests. They check every Git blob SHA; license; original module imports; parameter constants; sample indicator values; momentum's five-session skip; generated breakout stop/targets; illiquidity rejection; Nifty risk regime; and whole-share fixed-fractional sizing/cost estimates.
- CI workflow on development branch installs explicit `requirements-swing.txt` while retaining all prior requirements.
- Passed GitHub Actions run: https://github.com/Navee569/Equity-trading-skill-/actions/runs/41656136487
- CI job ran **470 Python tests: OK** (458 existing plus 12 new), React/TypeScript/Vite production build: pass, SQLite/PostgreSQL Compose config: pass.
- Tests use generated offline data; they do not certify live providers or investment performance.

## Deferred under Rule 3 and later steps

- Windows-local and credentialed market validation: **Codex**, not counted as passed.
- Step 5: connect completed, provenance-checked daily bars and source algorithms through an adapter, producing screening proposals only.
- Later steps: 3–30 session hold/exit logic, execution modeling, overnight ledger, AI EOD schema, position sizing authority, dashboard, backtests, Clenow sourcing and integration.
- Original source caveats remain unchanged: the source's RSI can be non-finite under a monotonic series, estimated fees are not broker-specific, and no current day stock/benchmark data are pulled by this import.

## Freeze and no-mutation rule

- Original source repo: `Navee569/Day-Trader-INDIA`, pinned commit `fafa3548f607df01ef90622afd7fef79cd669aef`.
- New repo `main` is the Step 3 frozen snapshot, not a development branch.
- All Step 4 changes reside only in `development/source-reuse-integration`.

**Step 4 is accepted only if the final development-branch CI and branch/source isolation verification remain green.**
