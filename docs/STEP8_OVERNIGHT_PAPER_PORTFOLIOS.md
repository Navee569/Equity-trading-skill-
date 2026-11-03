# Step 8 — Isolated Overnight Paper Portfolios and Shared-Ledger Integration

## Implementation boundary

**Two separate, explicitly initialized paper cash-equity portfolios** are provided for Swing and Clenow Positional. Neither replaces or modifies the Day Trader INDIA intraday portfolio. Both reuse the **existing** `LocalPaperBroker` simulated order/fill/position ledger, `paper_accounting.reconcile` and `report`, `paper_lifecycle._blank/_state/_save/_state_lock`, and `paper_costs.fill_charges`. No second accounting algorithm, market provider, intraday flattening controller, AI implementation or dashboard is created.

Primary code: `india_trader/overnight_paper.py`; small reusable market-label validation change in `india_trader/paper_costs.py`; read-only account-aware scan arguments in `india_trader/swing_scan.py` and `india_trader/positional_scan.py`; CLI router in `india_trader/__main__.py`.

Ledger paths, always relative to the chosen repository root:

- `trader/state/overnight/swing/ledger.json`
- `trader/state/overnight/positional/ledger.json`

Existing intraday `trader/state/paper-lifecycle.json` and its original archive/transition journal are never used by Step 8. Individual strategy ledgers are independently locked and atomically saved after successful reconciliation. They cannot be created using the original intraday reset/archival workflow.

## End-to-end CLI — only after the signal day's completed EOD

Initialize separate accounts **once** (no existing ledger is reset by re-running init):

    python -m india_trader overnight-paper init --strategy swing --capital 500000
    python -m india_trader overnight-paper init --strategy positional --capital 500000

**After 18:00 IST** on a completed NSE cash-equity session, obtain source-calculated research reports with their actual isolated account settings and source holdings:

    python -m india_trader swing-scan --symbols RELIANCE.NS,TCS.NS --overnight-root . > swing-report.json
    python -m india_trader positional-scan --symbols RELIANCE.NS,TCS.NS --overnight-root . > positional-report.json

Each scanned universe must include any relevant existing held symbols for positional exits. Both scanners preserve their original source strategy formulas and return NON-EXECUTABLE JSON. All screener output is considered untrusted input and is revalidated during staging. Source provenance can additionally be archived via `--archive-dir`, as documented in Step 7.

Stage each report into its corresponding portfolio, without creating cash/position fills:

    python -m india_trader overnight-paper stage --strategy swing --report-file swing-report.json
    python -m india_trader overnight-paper stage --strategy positional --report-file positional-report.json

Only **after the following NSE trading session has completed** and the market-data manager can provide verified, final Upstox/FYERS/NSE daily candles:

    python -m india_trader overnight-paper settle --strategy swing
    python -m india_trader overnight-paper settle --strategy positional

Inspect separately:

    python -m india_trader overnight-paper overview --strategy swing
    python -m india_trader overnight-paper overview --strategy positional
    python -m india_trader overnight-paper snapshot --strategy positional

Explicitly withdraw a STAGED batch when the next-session settlement was missed or provenance becomes unusable; only predefined reasons are permitted, and a settled batch cannot be cancelled:

    python -m india_trader overnight-paper cancel --strategy swing --batch-id YOUR_32_CHAR_BATCH_ID --reason MISSED_SETTLEMENT

**No real order is ever sent.** Step 8 models a retrospective next-completed-session **close** with that session's full completed volume (after EOD). It is NOT the next opening print, a live auction execution, a broker contract note, or a profitability claim. It never fills on the source signal's own close or uses a report created after the next session opened.

## Verification and safety decisions

1. Only accounts `swing` and `positional` are recognized. Initial capital is ₹1,000–₹10 crore with two-decimal precision and is immutable. Existing account identity, schedule, risk policy, broker fills and cash are reconciled before every operation.
2. Staging accepts only the corresponding pinned Step 5/6 strategy, `SCANNED` or permitted positional `RISK_OFF` verdict, valid post-18:00 IST source capture, EOD session, source quality, non-executable flags, NSE cash symbols, whole-share quantities, and consistent positions/targets. Same-source batches are idempotent; conflicting batches are rejected.
3. Positional SELL/RESIZE plans must agree with the actual owned portfolio quantities; swing BUY ideas cannot reenter already-held tickers. Positional no-action weekly reviews are recorded without phantom orders or fee charges. Calendar-based scheduling is deliberately a later step: users should initiate Clenow research once per week.
4. Before any settlement is saved, all staged symbols and existing holdings require a matching fresh next completed UPSTOX/FYERS/NSE daily candle. Yahoo is prohibited for fills. No future/provisional bar, skipped intervening session, stale market session or signal generated after the next session's 09:15 IST open can produce a fill.
5. Simulated SELLs precede BUYs; every order goes through the original `LocalPaperBroker.submit`/`fill`/`cancel`. Partial SELLs are cancelled at EOD with quantities and cash reconciled; BUY requests are proactively sized down to the account's risk, concentration, cash and daily volume limits. Sizing reductions are reported explicitly.
6. Default, **illustrative and unverified** NSE delivery charge assumptions: both-side STT 10 bps, buy stamp 1.5 bps, illustrative exchange 0.30 bps and SEBI 0.01 bps, 18% GST on brokerage/exchange, sell-side DP ₹15.93, brokerage 0.00, 10 bps modeled slippage each side. Actual charges and broker-specific taxes **are not verified**. The shared `paper_costs.fill_charges` remains the authoritative computation; the account schedule is frozen to prevent unannounced drift.
7. Default conservative paper limits: max 10 positions, 20% of marked equity per holding, 60% aggregate marked exposure, 10% cash buffer, 1% equity simulated stop-risk per new BUY, 5% gap tolerance and 5% daily volume participation. Rates/limits are documented assumptions, not validated live execution capabilities.
8. The Clenow source has no automatic bracket stops/targets. For the shared broker's **paper entry guard only**, the adapter derives a 99% of the original 100-day SMA stop and a 3R model target. Those values are NOT claimed to be original Clenow exit rules, and this step does not launch a protective intraday/overnight order monitor. Original source weekly ranking/SMA logic continues to generate EXIT ideas.
9. Any missing required EOD data causes a BLOCKED no-write return. An unexpected simulated-order/accounting failure cannot commit an in-memory partial batch: only a fully reconciled state is atomically persisted. Replay cannot double-fill, charge fees again or erase settled history.
10. EOD marks and portfolio summaries are labelled `LAST_SETTLEMENT_EOD` and are **not** treated as current quotes. The authoritative `paper_accounting.report` remains part of the returned overview. No user or AI action causes a real trade.

## Remaining boundaries explicitly not claimed

- No automated daily/weekly scheduler, calendar-based Clenow cadence enforcement, overnight broker execution, broker order API adapter, stop gap monitor, authenticated broker contract notes, dividend/split adjustment or point-in-time historical backtests.
- No cost-rate certification or proof of future trade profitability. This is a paper accounting layer with illustrative delivery costs and conservative next-session EOD modeling.
- Existing intraday risk review is designed to reject EOD orders after its 15:10 cutoff and has not been misused for overnight. Shared budget/fee/accounting/broker primitives are reused; dedicated overnight paper limits enforce risk. Sector exposure classifications and a complete multi-strategy portfolio risk aggregator are later implementation tasks.
- No dashboard changes in this step. Windows-local, authenticated provider and end-to-end OS acceptance are delegated to Codex by user Rule 3 and are **not counted as passed**.

## GitHub acceptance

- New source-integrity/isolation/end-to-end tests: `tests/test_step8_overnight.py` (63 cases). Expected complete suite **635 tests**: 572 Step 7 baseline + 63 Step 8.
- Verify all Python tests, existing React/Vite build, both SQLite/PostgreSQL Compose config checks on the final development branch commit.
- Original repo `Navee569/Day-Trader-INDIA` main, its pinned source, new repository's frozen `main`, and both vendored strategy functions must remain unchanged.
- Do not start Step 9 until Step 8 GitHub CI/branch-isolation evidence is complete.
