# Step 5 — Completed-EOD Swing Screening Adapter

## Scope and source reuse

**This is a paper-only research scanner, not an order executor.** It connects the unchanged Momentum Swing India calculations to existing Day Trader INDIA market-data services.

- Main adapter: `india_trader/swing_scan.py`.
- Read-only provider priority: `india_trader.market_data_manager.MarketDataManager.fetch_daily` (UPSTOX → FYERS → NSE).
- Historical backfill and Nifty benchmark: existing `india_trader.market_scanner.yahoo_get`, `chart_path` and `parse_chart` (Yahoo research-only).
- Original momentum, trend, RSI, ATR, 20-day breakout, pullback, stops, targets and regime: `vendor.momentum_swing_india.backend.strategy`.
- Original sizing/illustrative NSE delivery charges: `vendor.momentum_swing_india.backend.position_sizing`.
- Original curated universe if no symbols supplied: `vendor.momentum_swing_india.backend.universe.load_universe`.
- Source pinned to commit `7e3443bc00fb8f0639406dcfcf4e4e39a08968bb`, unchanged.

## Run

Install `requirements-swing.txt` before invoking the CLI at repository root. No broker account is needed for Yahoo-only research fallback.

    python -m india_trader swing-scan --symbols RELIANCE.NS,TCS.NS --capital 500000 --risk-pct 1.0

To use the full original curated universe (potentially slow), omit `--symbols`. `--as-of YYYY-MM-DD` selects a completed historical date within available source coverage.

    python -m india_trader swing-scan --capital 500000 --risk-pct 1.0

The default safe end-of-day cutoff is the current IST date only after **18:00 IST**; otherwise use the preceding date. A provider returning a partial current-day bar is never treated as completed. The command prints JSON, makes **zero AI calls**, and never submits an order, paper fill or broker trade.

## Required data and risk gates

1. Canonical NSE EQ ticker syntax; reject duplicate symbols and universes larger than 500.
2. Require a validated INR/symbol-matched Nifty (`^NSEI`) Yahoo chart with at least 200 completed sessions; block the entire screen when missing or stale.
3. For each stock call existing `MarketDataManager.fetch_daily` first. Reuse its Upstox/FYERS/NSE priority and data-quality audit.
4. Backfill with existing Yahoo chart helpers (2-year history). If recent provider and Yahoo overlap, require at least 3 common dates and reject any OHLC disagreement over 2% on the last 20 overlapping sessions.
5. Reject invalid finite OHLCV constraints, negative volume, duplicate/out-of-order bars, unfinished/future sessions, staleness over 7 calendar days and history gaps over 11 calendar days.
6. Require at least 260 equity history sessions, and exact equity/benchmark latest session alignment, before invoking unchanged upstream momentum and signal calculations.
7. Apply upstream ranking/top-quintile, triggers, stops/targets, index regime and illustrative cost model. RISK-OFF blocks every new proposal; CAUTION permits breakout only with halved risk.
8. Return only whole-share research sizing with risk capped at 1.5% and individual exposure capped by original 20% limit. Output remains non-executable.
9. Replace non-finite source indicators with JSON null and label their field names, without changing upstream formulas.

## Output status

- `SCANNED`: index and stock histories validated; `signals` are **ideas**, not executable orders.
- `RISK_OFF`: upstream index regime blocks all new proposals.
- `NO_ELIGIBLE_HISTORY`: benchmark valid but no equity satisfies source/history checks.
- `BLOCKED`: benchmark missing/invalid; no stock request proceeds.
- `REJECTED`: invalid user input; CLI exits nonzero.

Every report and signal is labelled `mode=PAPER_RESEARCH_ONLY`, `orders_possible=false`, `entry_ready=false`, and `ai_calls=0` at report level. Every signal requires next-session verification. Each stock has `source_quality` with recent provider, backfill provider, bar count, latest date, overlap count, and `corporate_actions_verified=false`.

## Known limitations and explicit non-goals

- Nifty index data uses Yahoo because the existing broker/NSE daily manager validates **equity** symbols, not `^NSEI`.
- Yahoo historical bars are unofficial. Cross-provider agreement does **not** prove point-in-time, split/dividend adjustment, investability or trading profits.
- Source delivery fees are illustrative and may not reflect current broker/account charges.
- No overnight positions, portfolio heat, realistic execution, AI EOD input, scheduler, advanced caching, portfolio ledger, live orders, dashboard changes or strategy backtest are claimed by this step.
- Credentialed live-market and Windows-local verification is deferred to Codex under Rule 3; no unexecuted tests are called passed.

## Step 5 acceptance gate

Final development-branch HEAD must pass GitHub Actions Python discovery (**496 total tests expected: 458 baseline + 12 Step 4 + 26 Step 5**), the TypeScript/Vite frontend build, and both Docker Compose checks. Verify private visibility and unchanged baseline/source branches. Inspect logs, not merely the existence of a workflow run.
