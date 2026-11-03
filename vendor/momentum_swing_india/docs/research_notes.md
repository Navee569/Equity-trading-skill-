# Research Notes — Momentum in Indian Equities

A short summary of the evidence base behind the strategy in `strategy.md`.

## 1. The momentum effect exists in India, strongly

- Jegadeesh & Titman (1993) established the canonical result globally: past medium-term winners outperform past losers over the subsequent 3–12 months.
- Indian replications consistently confirm it: Sehgal & Balakrishnan (2002), Rastogi, Chaturvedula & Bang (2009), Joshipura (2011), Sehgal & Jain (2011), Ansari & Khan (2012) all report statistically significant momentum profits on NSE/BSE data, with monthly abnormal returns significant at the 5% level in most specifications.
- NSE's own factor indices (Nifty200 Momentum 30, Nifty Midcap150 Momentum 50) institutionalised the factor; both have outperformed their parent indices since inception, albeit with deeper drawdowns.

## 2. Which formation of momentum works best here

- A long-only study on Indian equities comparing lookback/rebalance combinations found **lagged 6-month compounded returns with quarterly rebalancing** delivered the highest risk-adjusted performance; "accelerated momentum" variants underperformed plain momentum in India.
- A 10-year Nifty 200 backtest (survivorship-bias-adjusted) across four momentum formulations and 2- vs 4-week rebalancing found meaningful return dispersion across variants, strong absolute returns for the better ones, and — critically — large drawdowns without a regime overlay.
- Quintile-portfolio studies on Indian data show results are sensitive to formation period, holding period and weighting scheme; the top-quintile long leg carries most of the anomaly.

**Design consequences:** rank on ~126 trading days; take the top quintile; skip the most recent week (short-term reversal); adjust for volatility to suppress gap-driven ranks; add an index-level regime filter (200-SMA / 50-EMA) because raw momentum's tail risk in India is concentrated in bear regimes.

## 3. Swing-timing evidence

- Practitioner and broker research on Indian swing trading converges on: 50-EMA as the primary directional filter (20-EMA for pullback timing, 200-SMA for regime), volume confirmation for breakouts, a minimum 1:2 reward-to-risk, and stop widths of 2–5% for swing (vs 7–10% for positional momentum).
- Buying 52-week/multi-week highs on above-average volume has been one of the better-performing entries in Indian equities — strength continuation dominates dip-buying in trending names.
- Pre-earnings drift exists in India but is a binary-risk trade; this system deliberately *excludes* trading through results dates instead of exploiting drift.

## 4. Costs, microstructure, and the retail reality

- Delivery brokerage is zero at major discount brokers; the binding round-trip cost is **STT at 0.1% each side**, total friction ≈ 24 bps. This rules out sub-1% target moves and motivates the ≥1.5R structure.
- Liquidity filter (≥ ₹5 cr/day turnover) keeps a ₹1,00,000 position below ~0.5% of daily traded value, bounding impact/slippage.
- ASM/GSM surveillance frameworks and T2T segments impose 100% margins / delivery-only constraints and 5% circuits — such names must be excluded manually since EOD data doesn't flag them.

## 5. Open research directions

- Formal backtest of this exact rule set on adjusted Nifty 200 data with realistic fills (next-open + slippage) — the repo's engine is structured so a vectorised backtester can reuse `strategy.evaluate`.
- Sector-relative momentum (rank within sector) to reduce the sector-concentration episodes common in Indian momentum (e.g., PSU/defence 2023–24).
- Volatility-scaled position sizing (target constant rupee-vol rather than constant risk) as capital grows past ~₹25 lakh.
