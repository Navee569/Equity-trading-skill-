# Step 6 — Clenow Positional Strategy Source Reuse

**Scope:** Import the exact pinned Clenow regression momentum, ATR, ranking and weekly paper signal algorithms; connect them to the already-validated Step 5 daily bars; output only read-only, next-session research proposals. This step does not add an overnight ledger, broker fills, AI agents, independent scheduling or a new dashboard.

## Reuse and provenance

- Original: https://github.com/G1BS/nse-momentum-clenow
- Pinned SHA: `c3f9e226abe8ef868f12cb70e1ab737df58d7aac`.
- MIT license: `vendor/clenow/LICENSE`, unchanged.
- Original regression, ATR, Config, optional backtest reference: `vendor/clenow/nse_momentum_clenow.py`, copied unchanged, Git SHA verified.
- Original `paper_trade.compute_signals` and `paper_trade.generate_actions`: `vendor/clenow/paper_trade.py`, function bodies unchanged; only the absolute import is adjusted to relative Python package import.
- The standalone `paper_trade.py` CLI is **disabled** in the imported copy to prevent accidental local state writes or Git pushes. See `docs/STEP6_CLENOW_SOURCE_MANIFEST.json`; original source content is reconstructed and Git-blob-verified in tests.
- Upstream README and requirements are preserved; upstream demonstration dashboard, paper-state JSON, paper logs and unverifiable performance result CSVs are deliberately not imported.
- New research adapter: `india_trader/positional_scan.py`. It invokes the existing `india_trader.swing_scan` validated source/history methods, and Clenow's real `compute_signals` and `generate_actions`.

## Usage (no orders)

Install `requirements-swing.txt` and `requirements-positional.txt` then run at the project root:

    python -m india_trader positional-scan --symbols RELIANCE.NS,TCS.NS --capital 500000

Or omit `--symbols` for Clenow's existing static Nifty equity universe. `--as-of YYYY-MM-DD` is permitted only for a completed EOD research date. The CLI prints safe JSON and returns nonzero for invalid or blocked results.

`screen_positional(..., paper_snapshot=...)` also accepts an explicit **in-memory read-only** hypothetical portfolio snapshot with `cash`, `positions` and `week_count`. State is validated and copied; **no Clenow paper-state file is loaded or saved**. On odd `week_count` values, the unchanged source's `generate_actions(..., do_resize=True)` provides proposed ATR resizing. Actual calendar cadence/idempotent orchestration belong to the later integration steps.

## Data and strategy contracts

1. NSE canonical cash-equity symbols only, 1–500 unique; default static universe is Clenow's original list, explicitly not point-in-time membership.
2. Benchmark `^NSEI` comes from the existing INR-validated Yahoo chart parser, requires at least 200 completed EOD sessions and a latest safe date.
3. Each stock uses existing `MarketDataManager.fetch_daily` provider preference (UPSTOX, FYERS, NSE) with historical Yahoo research backfill, using Step 5's validation, overlap comparison, date cutoffs and minimum 260 sessions.
4. Stock latest session **must equal benchmark latest session**, correcting the upstream risk of independently taking last rows from different dates.
5. The frame adapter renames only lowercase OHLCV fields to the title-case columns needed by the *original* Clenow functions.
6. Original Clenow regression on log(Close) for 90 sessions, 100-session trend SMA, 200-session Nifty regime, 20-session simple moving-average ATR, top 20% ranks, weekly action generation and biweekly resizing stay source-owned.
7. The original source's BUY path omits the stated 100-day trend filter; the adapter rejects a BUY whenever Close is not strictly above its 100-day trend SMA or the SMA is invalid. Original rankings and signals remain auditable.
8. Source action targets can be fractional; the adapter produces **whole-share** target/change proposals only, with cash and fee checks still marked pending. No same-close price is treated as an executable fill. Existing held position snapshots must already contain whole shares.
9. An unavailable benchmark or an invalid source action blocks the screen. An individual stock with bad history is skipped; missing validated data for a held stock blocks all proposals.
10. No AI calls, no broker order APIs, no Clenow `apply_actions`, `save_state`, `git_push_state`, standalone data downloader, backtest engine or dashboard are invoked by this adapter.

## Clear statuses

- `SCANNED`: original source signals evaluated for a bullish benchmark; proposals may include whole-share BUY/SELL/RESIZE/NOTE ideas.
- `RISK_OFF`: regime gate prohibits new BUY/RESIZE; source may still describe a SELL or NOTE.
- `NO_ELIGIBLE_HISTORY`: valid Nifty history, no qualified validated stock history.
- `BLOCKED`: unavailable benchmark, held-stock gap, or inconsistent/invalid upstream signals. No proposals returned.
- `REJECTED`: invalid user argument or paper snapshot; no proposals.

Output is labelled `PAPER_RESEARCH_ONLY`, `orders_possible=false`, `entry_ready=false`, `weekly_review_required=true`, and `ai_calls=0`. Every proposed price is a **reference close**, not a fill; every BUY/SELL/RESIZE requires next-session price, cost, cash, risk and portfolio approval in later steps.

## Known source defects not accepted as operational features

- **Backtester lookahead:** unmodified `run_backtest` computes current-close signals and fills at that same close. This function is intentionally *not called* by Step 6.
- **Cadence collision:** `run_backtest` has `elif do_resize` after `do_rebalance`; default 10-day resize always coincides with 5-day rebalance. The read-only forward adapter calls original `generate_actions` with its own explicit odd/even week counter, avoiding that unreachable branch. Full unbiased backtest repair is a separate planned step.
- **Source demo cost model:** approximate aggregate rate, not the authoritative Indian delivery cost schedule. No P&L/performance acceptance has been claimed.
- **Corporate actions, historical Nifty constituents and exact NSE settlement:** still not proven. This is a strategy signal integration, not a validated investment return claim.
- **Downtrend buys:** blocked in the wrapper without rewriting original ranking/indicator math.

## Verification and acceptance

- Source manifest file SHA parity, including reconstructing the original unchanged paper_trade file from the documented small import/CLI edits.
- 33 targeted Step 6 tests: original regression formula, ATR averaging, Config defaults, upstream rank/action invocation, odd/even resize, risk-off, whole-share normalization, below-SMA block, bad dates/feeds/snapshots, no side effects and CLI routing.
- Expected GitHub CI suite: 531 tests (458 primary + 12 Step 4 + 28 Step 5 + 33 Step 6), original React build and both Compose validators.
- All changes only on `development/source-reuse-integration`; `main` and original `Navee569/Day-Trader-INDIA` are unchanged.
- Windows-local/credentialed provider acceptance: delegated to Codex under Rule 3 and **not counted as passed**.

**Step 6 is accepted only after the final development-branch head passes CI and isolation checks. Step 7 must not begin automatically.**
