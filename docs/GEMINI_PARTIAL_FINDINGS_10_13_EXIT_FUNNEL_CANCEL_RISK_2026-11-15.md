# Gemini partial findings 10–13 — per-holding exits, original Nifty500 funnel, cancellation ledger, risk-adjusted comparison

**Date:** 2026-11-15  
**Repository:** `Navee569/Equity-trading-skill-`  
**Branch:** `fix/gemini-partial-10-13-exit-funnel-cancel-risk-2026-11-15`  
**Parent:** Point 7–9 source branch at `cb4cfef25f4f20cac416efb5c4055799ef900f1b`  
**Scope:** PAPER_ONLY, read-only source projections and additive historical research statistics. **No strategy entry/exit thresholds, default activations, risk limits, paper account balances, broker routes, live orders or deployments modified.**

## Point 10 — effective EXIT policies, one original holding at a time

`gemini_operational_review.position_exit_rows()` reads the actual current paper portfolio snapshot and computes an additive, source-linked record for every intraday/swing/positional holding. Every entry retains the **holding's** original strategy, fee, risk and exit-policy IDs; it checks any recorded exit policy against the pinned original contract identity, never the newest active strategy version. Missing/contradictory IDs are displayed **POLICY UNVERIFIED** and cannot be upgraded by the dashboard.

The responsive Compare table shows:

- actual ticker, owning sleeve, shares, original strategy version and actual recorded exit policy;
- source exit mode (including ORB 1.2R/1.5R if explicitly stored, original swing EOD/ATR and catastrophe levels if stored, positional EOD/structural mode, legacy live stop/target when present);
- original, active and trailing stops, catastrophe stop, T1, target and first-fill R where stored;
- actual holding-session count, SMA200-below count and stored intraday time-exit clock when available;
- pending protective SELL quantity/reason and original quote-mark freshness status, not a claim of an exchange-executed stop.

A stored protective level does **not** guarantee fills under a gap, lower circuit or broker outage. No new imagined stop is assigned to old paper holdings. P9's separate nominal/emergency INR exposure table remains unchanged.

## Point 11 — exact Nifty 500 screening funnel for all three strategies

Original pure research files now emit their actual ordered **top 25** separately from the original trading signal list. Ranking is **observational only**; selection, capital sizing, candidate limits, entry timing and trade decisions are untouched.

- `intraday_orb_universe` already publishes verified completed-EOD Gemini Nifty500 source counts, original top-25 UPSTOX relative-volume watchlist and missing/qualified/excluded counts. The new `intraday_funnel` reconstructs those exact stored fields from the original market-engine premarket snapshot, requiring 495–510 as-of official members and full count reconciliation.
- `swing_donchian.screen` adds `ranked_top25` from its original independently scored sorted full-universe candidate list. The preserved legacy `swing_scan` now records the original top-25 scores before subsequent regime/sizing admission. Neither change creates or changes a signal.
- `positional_momentum.report` and the legacy `positional_scan` report the original ranked top-25. `positional_momentum_scan` additionally carries through each checked provider identity without changing scoring.
- `research_funnel()` checks original index-member coverage and source-history completeness, rank order/uniqueness, score provenance including valid **negative** scores, official source flags and original report as-of/age. Members absent from the archived source are never silently removed from the denominator.

The dashboard shows **official constituents → usable history → strategy-eligible → ranked top 25 → source-qualified candidates → next-session BUY verification**. The last stage is deliberately **UNVERIFIED** until separate per-stock execution-time source and order evidence is available. Even genuinely source-qualified top25 research does **not** establish any next-session BUY, execution, fill or guaranteed profit. Partial data reports cannot be relabelled a complete 500-member scan.

Legacy positional accounts may correctly show an unavailable source-qualified count if the original archival corporate-action/surveillance flags are missing; no 0 or success is invented in place of missing evidence.

## Point 12 — unified cancellation diagnostics

`gemini_operational_review.cancellations` reconciles each canceled/rejected/expired original paper order against the matching **original paper journal event**, order identity, ticker, side, quantities and the retained terminal status.

Separate values are kept for:

- submitted BUY/SELL cancellations;
- rejected proposed orders with no funded order release;
- expired orders;
- deliberate BUY intent revocations and their original canceled pending share counts;
- canceled staged overnight research batches;
- canceled protective SELL intents (**caution**, never an acceptable zero assumed from an unrelated BUY tombstone);
- pending BUY orders and order/event source inconsistencies.

The current authenticated `/api/overview` includes the updated read-only `operational_review` projection and the existing overnight account reports include their own cancellation diagnostics. No raw tokens, full original order journal, private path or broker network request is exposed by the UI. No cancellation action is run by these source projections.

A removed/duplicated/mismatched event leads to **ORIGINAL_EVENT_CROSSCHECK_INCOMPLETE**, rather than a silent all-clear.

## Point 13 — paired baseline/Gemini risk-adjusted comparison

The already isolated six-sleeve Stage 5 chronological replay now retains each sleeve's **actual daily cumulative modeled fees, turnover, closed flat-to-flat sample count and realized net cycle P&L**. This is additive: no existing account is repriced.

`gemini_risk_adjusted_comparison.fold_risk()` computes from the **same profile, horizon, stress and out-of-sample window**:

- annualized net return **after modeled fees**, annualized return volatility, zero-cash-rate Sharpe, zero-cash-rate Sortino, Calmar, maximum mark-to-mark drawdown and worst-five-percent-day conditional tail mean (CVaR);
- Nifty 500 **TRI** information ratio, tracking error, beta and regression-intercept annualized alpha only if the original immediately preceding TRI session is available and both profiles have the same aligned return series; absent benchmark proof results in undefined benchmark-relative statistics, not a guessed index return;
- mean exposure, fold-only original modeled fee/turnover differences, and completed flat-to-flat trade cycle sample counts;
- genuine baseline-versus-Gemini differences and the 0- and 30-bps-per-side stress presentations without replacing old F11 forward-paper marked-equity observations.

`gemini_historical_net_acceptance.assess()` now includes these metrics alongside 0/15/30/50-bps original slippage scenarios. `gemini_dashboard_historical` strips original raw trading sources and crosschecks the risk-delta arithmetic before serving the authenticated read-only summary. The separate Compare matrix labels ALL such statistics **UNCERTIFIED HISTORICAL STUDY**, even if they look favorable. The date-specific tariffs, source issuer proof, independent trade decisions, cross-sleeve reservations, original order journals, original account notes, independent acceptance and complete OOS dates must still be externally certified. A good Sharpe or modeled 30-bps stress is not a live-trading approval.

## UI integration

The existing **Compare** workspace now additionally renders:

- `frontend/src/OperationalAudit.tsx`: point 10 effective exits, point 11 three Nifty500 funnels, point 12 original cancellation diagnostics;
- `frontend/src/RiskAdjustedMatrix.tsx`: point 13 historical baseline/Gemini risk-adjusted OOS table and pairwise deltas, including 30-bps stress;
- `frontend/src/StrategyComparison.tsx`, `types.ts`, and `StrategyComparison.css`: responsive wiring, typed source contracts, and mobile horizontal overflow for wide audit tables.

Everything is strictly display-only. Absent evidence is **unverified**, stale original research is marked stale/incomplete, and an old paper holding retains its own effective exit policy.

## Codex validation intentionally deferred

No tests or production deployment were executed as part of this source implementation. Give Codex the branch and run:

```bash
python -m compileall -q india_trader tests
python -m pytest -q tests/test_partial_10_13_operational_evidence.py
python -m pytest -q tests/test_partial_07_09_net_regime_risk.py
python -m pytest -q tests/test_partial_04_06_exit_provenance_capital.py
python -m pytest -q tests/test_point7_dashboard_review.py
python -m pytest -q tests/test_gemini_stage5_replay.py
python -m pytest -q tests/test_nifty500_all_strategy_policy.py
python -m pytest -q
cd frontend
npm ci
npm run build
npx playwright test
```

Codex should also independently verify the newest saved `/api/overview` actual source JSON against raw original paper ledgers in a temporary, non-trading fixture; browser layout at desktop/tablet/mobile widths; deactivated/legacy holdings; nonexistent paper account state; stale Nifty500 membership source, source-gap and rank forgery; actual cancelled protective SELL detection; duplicate journal event/partial-fill cancellation; exact fee-book per-fold boundary; a missing pre-fold TRI index; no past->future data leakage; regression-stress sample uncertainty; and backward compatibility of existing paper account schemas.

Source files have been committed to the feature branch; **Codex test success and real external historical net profitability have not been asserted**. No merge, VM deployment, capital migration or live broker activation is authorized by these changes.
