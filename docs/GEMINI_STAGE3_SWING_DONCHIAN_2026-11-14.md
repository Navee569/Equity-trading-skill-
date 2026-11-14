# Gemini Stage 3 — Nifty 500 Donchian swing paper profile

**Branch:** `feature/gemini-stage3-swing-donchian-2026-11-14`  
**Base:** Stage 2, including the Stage 2 source hardening integrated through feature-branch PR #2, merge commit `1651fba36bec5aae7fef64e31c4b8de6b456bded`.  
**Deployment:** NONE. **Live orders:** NONE. **Formal Codex validation:** PENDING.

## Source implementation

The new versioned `SWING_DONCHIAN` profile remains separate from
`MOMENTUM_SWING_INDIA` legacy holdings. It is **not automatically activated**.

- Overnight official Nifty 500 full-membership screening; completed Upstox
  Nifty 500 and India VIX histories; all history and surveillance required.
  No Nifty 50 substitute, no implicit Yahoo-backed paper entry authority.
- Completed close over the preceding 20-day high **with the previous day
  not already broken out**; volume at least 1.3x the including-today
  20-session average; close in the top 30% of the day's range; stock
  close > SMA50 > SMA150; price ≥₹100; median 20-day turnover ≥₹25 crore.
  Rank genuine qualifying breakouts by 60-day return / daily volatility.
- **Separate Gemini swing circuit rule:** verified fewer than six
  limit-hit sessions in the most recent 120 NSE cash sessions.
  Immutable source builder also maintains the existing Stage 2
  positional 126-session/5-session audit without altering its policy.
  Unknown dynamic limits cannot be silently treated as zero hits.
- Research may preserve up to 30 ranked qualified candidates, **not**
  30 holdings. Filled swing holdings remain limited to five, two per
  sector, 20% per position, 40% actual sector concentration and 5%
  aggregate nominal stop risk, including legacy exposure and pending
  BUY reservations. Failed first-ranked candidates do not force an
  otherwise eligible account to leave all other potential orders unseen.
- Next verified **NORMAL** NSE cash session 09:20–09:25 IST paper BUY.
  Final per-action clock and current exchange-open proof are required;
  only verified execution quotes may fill. Gap band -1.0% to +1.5%
  must be reconciled with marketable asks and bounded slippage.
  Sells are independently managed and take priority over buys.
- Daily signal ATR14, no T1/T2, no artificial profit target.
  Frozen first actual fill derives the 2ATR initial stop and separate
  2.5x-initial-distance catastrophe threshold. Normal swing ATR/10-day
  low/15 completed holding-session exits use only completed EOD data,
  then durable next-session SELL intents. No intraday low can be treated
  as a completed close or a normal EOD trailing trigger.
- Every partial paper BUY now re-admits its **actual fill** against
  fresh broker-derived live marks of *all holdings*, pending orders,
  sector counts/notional, max five positions, 1% per-trade nominal
  stop risk, 5% aggregate nominal risk, 2.5% stress budget and
  fee-adjusted current equity. New BUY stops on stale/missing marks.
  Already-open positions and protective SELLs are never silently
  reset, relabelled or deactivated.
- Drawdown/VIX entry gates and explicit reviewed drawdown reset remain
  version-scoped; neither disables protective selling.

## Code and regression fixtures

- Strategy: `india_trader/swing_donchian.py`
- Data admission: `india_trader/swing_donchian_scan.py`,
  `india_trader/swing_donchian_stage.py`
- Entry/risk: `india_trader/swing_donchian_entry.py`,
  `india_trader/swing_entry_session.py`, `india_trader/auto_paper_broker.py`
- EOD & catastrophe: `india_trader/swing_donchian_eod.py`,
  `india_trader/swing_protection.py`,
  `india_trader/overnight_eod_guard.py`
- Eligibility: `india_trader/positional_nse_circuits.py`,
  `india_trader/positional_eligibility_auto.py`
- Worker integration: `india_trader/overnight_universe.py`,
  `india_trader/overnight_automation.py`
- Regression: `tests/test_swing_donchian_stage3.py`,
  `tests/test_swing_donchian_stage3_fill_safety.py`;
  updated `tests/test_stage2_official_source_evidence.py`

## Remaining validation and operational blockers

**No acceptance or production-readiness claim is made.** Codex must execute
Python compilation, full previous suites plus these fixtures, verified
normal/special-session replay, frozen legacy ledgers, partial-fill/restart
replay, 120-day circuit snapshot continuity, live Upstox VIX and Nifty 500
provider checks, order expiry and EOD exit replay.

A **reliable complete earnings/event calendar** for the report's
two-trading-session blackout is not established by the existing Stage 2
price-capital corporate-action audit. An earnings calendar must not be
invented or inferred from missing data. Until independently proven and
tested, that extra external-data requirement is an unresolved Stage 3
readiness condition, not certified implemented protection.

GitHub Actions currently reports failing runs; no passing test jobs or
VM-based evidence have been verified in this implementation session.
No pull into main, operator profile activation, live broker connection,
or VM deployment was performed. Stage 4 remains untouched.
