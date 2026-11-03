# Momentum-Pullback Swing Strategy for NSE Cash Equities

**Account size: ₹5,00,000 · Long-only · Delivery (CNC) · Holding period 3–25 sessions**

---

## 1. Why this strategy

Momentum is the most robustly documented anomaly in Indian equities. Academic work on NSE data repeatedly finds that past winners continue to outperform over medium horizons, and that a long-only implementation ranked on roughly six months of trailing returns produces the best risk-adjusted results among lookback variants. Practitioner evidence adds two refinements that matter for a swing (rather than positional) trader:

1. **Strength begets strength.** Stocks near 52-week highs on expanding volume continue upward more often than mean-reversion intuition suggests; buying strength has outperformed bottom-fishing in Indian large/mid-caps.
2. **Short-term reversal.** The most recent ~1 week of returns is noise or mildly mean-reverting, so the momentum ranking should *skip* the latest few sessions.

This strategy therefore separates **stock selection** (slow, monthly-quality momentum ranking) from **trade timing** (fast, daily technical triggers). You only ever buy a high-momentum stock, and you only ever buy it on a defined trigger with a defined stop. This is the highest-expectancy structure available to a retail swing trader who can check the market once a day after close.

### Why it suits a ₹5 lakh account

- Cash delivery only: no leverage, no F&O margin mechanics, no overnight derivative risk.
- 4–5 concurrent positions of ~₹1,00,000 each provide diversification without sub-scale positions where DP charges and slippage bite.
- Zero brokerage on delivery at discount brokers keeps round-trip friction to ~24 bps (dominated by STT), which a 1.5R–2.5R target structure absorbs comfortably.
- One scan per day, orders placed before the next open. No screen time required during market hours.

---

## 2. Universe

**Nifty 200 constituents** (the repo bundles a curated ~190-name liquid list; `scripts/update_universe.py` refreshes it from the official NSE Indices constituent CSV).

Additional hard filters applied at scan time:

| Filter | Rule | Rationale |
|---|---|---|
| Price | ₹50 ≤ close ≤ ₹10,000 | Avoid circuit-prone microcaps; keep share-level granularity for sizing |
| Liquidity | 20-day avg turnover ≥ ₹5 crore/day | Your full position must be < 0.5% of daily turnover |
| History | ≥ 260 trading days | Needed for the 52-week high and 200-SMA |

Never trade names in ASM/GSM surveillance stages, stocks in a T2T (trade-to-trade) segment, or within 2 sessions of a scheduled results date — the scanner cannot see these; check the NSE website before placing an order.

## 3. Stage 1 — Momentum ranking (stock selection)

Computed daily on the whole universe:

```
score = R(t−131 → t−5) / σ_annualised(daily returns over the same window)
```

- **Lookback:** 126 trading days (~6 months), the empirically strongest horizon in India.
- **Skip:** most recent 5 sessions excluded (short-term reversal).
- **Volatility adjustment:** dividing by realised vol penalises gap-driven, news-driven "momentum" and favours steady accumulation — this materially reduces drawdowns versus raw-return ranking.

The **top quintile (top 20%)** of the universe by score forms the *momentum pool*. Only these names can generate trades. Everything else is untouchable this week no matter how good the chart looks — this rule is what makes the system momentum-driven rather than pattern-driven.

## 4. Stage 2 — Structural filters (is the trend intact?)

A pool stock must additionally satisfy, on today's close:

1. `Close > 50-EMA > 200-SMA` — classic trend alignment.
2. Close within **25% of its 52-week high** — momentum that has already given back more than a quarter is broken, not resting.

## 5. Stage 3 — Entry triggers (when to act)

Two triggers, checked on end-of-day data. Either one qualifies the stock.

### Trigger A — Volume breakout (`BREAKOUT`)
- Today's close exceeds the **highest high of the prior 20 sessions**, and
- today's volume ≥ **1.5× its 20-day average**.

This is the "buying strength" leg: institutional participation confirmed by volume, entering as the stock exits consolidation.

### Trigger B — Pullback reclaim (`PULLBACK`)
- Price traded **below the 20-EMA** at least once in the last 5 sessions (a shallow pullback),
- today's close is **back above the 20-EMA** (yesterday was at/below it),
- **RSI(14) held above 35** throughout — the pullback was orderly, not distribution, and
- 20-EMA remains above 50-EMA.

This is the lower-risk continuation entry: buying the first sign of resumption after a rest, with a naturally tight stop under the pullback low.

## 6. Stage 4 — Levels

| Level | Rule |
|---|---|
| **Entry** | Buy-stop for the next session at ~0.25% above today's close (breakout) or just above today's high (pullback). If not triggered within 2 sessions, cancel — the setup is stale. |
| **Initial stop (SL)** | 0.3% below the relevant swing low (5-day low for breakouts, 10-day pullback low for reclaims), **capped at 2 × ATR(14) below entry.** Whichever is *tighter*. |
| **Validity filter** | If the stop distance exceeds **8% of entry**, the trade is rejected — too wide for the risk budget on this account size. |
| **T1** | Entry + **1.5R** → sell **half** the position, move stop on the remainder to breakeven. |
| **T2** | Entry + **2.5R** → exit the remainder, **or** trail the last tranche under the 20-EMA (close basis) if the regime is RISK-ON and you want to let winners run. |
| **Time stop** | If the position is neither stopped nor at T1 after **10 sessions**, exit at market. Dead momentum is a hidden cost. |

R = entry − stop (rupees per share). The 1.5R/2.5R blend gives a positive expectancy at win rates above ~40%, consistent with the ≥1:2 reward-to-risk discipline appropriate for Indian swing trades.

**Gap rule:** if the stock opens above your buy-stop by more than 0.5R, do not chase; either wait for an intraday retest of the trigger level or skip the trade.

## 7. Position sizing and portfolio rules

Fixed-fractional risk, computed by the app:

```
risk_amount = capital × 1%                     (₹5,000 on ₹5,00,000)
qty         = floor(risk_amount / (entry − stop))
capped at   : qty × entry ≤ 20% of capital     (₹1,00,000 max exposure)
```

| Rule | Value |
|---|---|
| Risk per trade | **1.0%** of capital (₹5,000). Never raise above 1.5%. |
| Max exposure per name | 20% of capital |
| Max open positions | **5** |
| Max sector concentration | 2 positions in the same sector |
| Max portfolio heat | 4% (sum of open risk). If 4 positions are at full initial risk, the 5th waits. |
| Regime override | RISK-ON: full size · CAUTION (Nifty < 50-EMA): half size, breakout trigger only · RISK-OFF (Nifty < 200-SMA): **no new entries** |

The regime filter is the single biggest drawdown-control device in the system: Indian momentum crashes (Oct 2008, Mar 2020, the 2022 midcap unwind) happen almost entirely below the index 200-SMA.

## 8. Costs and taxes (built into the app's net P&L numbers)

Per round trip on an NSE delivery trade at a zero-brokerage discount broker:

| Component | Rate |
|---|---|
| STT | 0.1% buy + 0.1% sell |
| Exchange transaction charge | 0.00297% each side |
| SEBI turnover fee | ₹10/crore each side |
| Stamp duty | 0.015% buy side |
| GST | 18% on exchange + SEBI charges |
| DP charge | ~₹16 flat per sell scrip |

≈ **₹240 per ₹1,00,000 round trip (~0.24%)** — the app's `net_pnl_at_*` figures already subtract this. Materially: a 1.5R target on a 4% stop yields ~6% gross, so costs consume ~4% of the average winner. Acceptable; this is why the strategy rejects stops wider than 8% and doesn't scalp small moves.

**Tax:** holding periods are < 12 months, so all gains are **STCG under §111A, taxed at 20%** (plus cess). High trade frequency may allow/require business-income treatment — decide once with a CA and stay consistent. Maintain the trade journal (section 10) as your audit trail.

## 9. Daily workflow (~15 minutes, after 6 PM IST)

1. Run the scanner (`Scan market`, or `Force refresh` for a fresh download).
2. Check the **regime ribbon** first. RISK-OFF → manage exits only, stop here.
3. Review actionable signals. Cross-check each against: results calendar (skip if results within 2 sessions), ASM/GSM list, and any corporate action (split/bonus/dividend ex-date distorts levels).
4. Apply portfolio rules (open positions, heat, sector). Pick at most 1–2 new entries per day, highest momentum rank first.
5. Place next-day orders with your broker: buy-stop at entry, and immediately upon fill a GTT/OCO with SL and T1.
6. Update the journal.

## 10. Record-keeping and review

Journal every trade: date, symbol, setup type, entry/stop/target, qty, regime state, and — most importantly — whether you followed the system. Review monthly:

- Win rate and average R by setup type (BREAKOUT vs PULLBACK) — expect the pullback entries to show higher win rate, breakouts higher average R.
- Slippage vs the scanner's theoretical entry (if consistently > 0.3%, tighten the gap rule).
- Rule violations. A violated system has no edge to evaluate.

## 11. Known failure modes (read before trading)

- **Momentum crashes.** After sharp bear-market rebounds, momentum portfolios lag or crash. The regime filter mitigates but cannot eliminate this. Expect drawdowns of 12–18% on equity in bad years.
- **Whipsaw clusters.** In sideways markets the breakout trigger will produce strings of 4–6 consecutive small losses. This is normal; the 1% risk cap means a 6-loss streak costs < 6% of capital.
- **Event gaps.** Stops are stop-*loss orders*, not guarantees. A −12% results gap through your stop loses more than 1%. The results-calendar rule exists precisely for this.
- **Overfitting temptation.** Every parameter here (126/5, quintile, 20-day breakout, 1.5×vol, 2×ATR, 1.5R/2.5R) is a round, defensible number chosen for robustness, not the best backtest. Resist tuning them on recent data.
- **EOD data caveat.** Yahoo data is unofficial and occasionally unadjusted for same-day corporate actions. Always sanity-check levels against your broker's chart before ordering.

---

*This document, the code, and the generated signals are for research and education. They are not investment advice, and the author/tool is not a SEBI-registered investment adviser. Trade at your own risk.*
