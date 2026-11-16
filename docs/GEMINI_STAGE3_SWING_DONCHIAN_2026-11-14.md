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

## Official NSE earnings/event blackout (Stage 3 source complete)

A new independent `india_trader/swing_nse_events.py` module requests all
current index-equity filings from **three official NSE feeds**:

1. `/api/corporate-board-meetings`, using explicit `bm_date`, `bm_symbol`,
   `bm_purpose`, `bm_desc` fields;
2. `/api/event-calendar`, using dated `symbol`, `date`, `purpose`,
   `bm_desc` event details; and
3. the existing official `/api/corporates-corporateActions` for reported
   capital-action ex-dates.

The blackout covers the planned entry session **and its next two verified NSE
trading sessions** (not calendar days). Missing/short/changed-schema source
responses, unverified holidays, events indicating earnings, capital actions,
or unclassified board purposes do **not** yield invented clean BUY evidence.
The overnight scanner consumes dated full-Nifty-500 evidence, and the
next-morning execution independently refreshes or strictly reuses up to
five-minute fresh NSE event proof. Every *partial fill* rechecks that proof
and its `source_date` before cash/positions change. Source hashes and
blocked tickers are in the research report.

**Scope of certainty:** This proves no listed event *reported by these
specific available official NSE feeds within the checked window*. It cannot
predict a future, unscheduled announcement; an NSE outage blocks BUYs.
Codex must verify these endpoint schemas and access on the actual VM.

## Corporate split/bonus adjustment and legacy exit isolation

A separate `swing_corporate_preopen` Docker worker
(`python -m india_trader.swing_corporate_adjust run --interval 300`)
checks each existing new-profile Donchian holding between 07:45 and 09:00 IST
using official NSE ex-date events plus authenticated Upstox ISIN actions.
It only applies **unambiguous, whole-share, source-corroborated split/bonus
multipliers**. The exact NSE text-derived ratio must also agree with the
authenticated Upstox corporate-action API's structured numeric `ratio`
field. Missing, ambiguous or mismatching Upstox ratios are NOT corrected
by guessing. Unknown ratios, fractional entitlements, dividends without
proven cash-entitlement accounting, mergers, consolidations, and mismatched
sources create an explicit blocked/review state rather than fabricated paper
cash or silently rebased prices.

The preopen worker operates on a private copy of the account state. Only a
fully verified all-holdings pass is committed; a late failure cannot leave an
earlier stock half-adjusted. Successful changes retain original order/fill
events, cash, realised P&L and cost basis, and append one versioned
`CORPORATE_SHARE_MULTIPLIER` journal event per actual share change.
The paper reconciler replays the event chronologically; idempotent restarts
do not multiply shares twice. A supplementary **exact dated NSE cash bhavcopy**
fetch establishes the actual official pre-ex-date close on the adjustment day.
The Donchian EOD evaluator uses a *separate, non-mutating* candle view:
it checks the provider's corresponding previous-session close against the
original official NSE close and the official-close-after-factor alternative.
Only proven RAW_UNADJUSTED history receives the factor; already-adjusted
history is not adjusted again, and ambiguous/provider-missing pre-ex candle
evidence blocks normal EOD ATR calculation. No original broker bars change.
The additional bhavcopy fetch occurs ONLY when a split/bonus actually needs
normalization, not on every ordinary session.
New BUYs are blocked when any older Donchian holding lacks today's verified
preopen action status. Existing legacy holdings and protection workers are
not migrated.

The shared paper broker's terminal-exit allowlist now accepts
`SWING_CATASTROPHE` and all Stage 3 Donchian EOD exit reasons **only for
the versioned new swing profile**. Historical legacy STOP/TARGET reasons
retain their original semantics. This corrects previously rejected Stage 3
SELL intent invalidation and ensures that queued protective SELLs tombstone
remaining BUY orders after restarts.

Additional deterministic regressions authored (not executed here):
- `tests/test_swing_nse_events_stage3.py`
- `tests/test_swing_corporate_adjust_stage3.py` (raw vs already-adjusted
  official pre-ex candles, numeric ratio agreement, worker all-or-none replay)
- `tests/test_swing_donchian_stage3_terminal_invalidation.py`
- `tests/test_swing_official_prevclose_stage3.py` (exact dated official
  bhavcopy, weekend/holiday and incomplete stock coverage)
- expanded `tests/test_swing_donchian_stage3_fill_safety.py`

## Final Codex validation and operational release boundary

Stage 3 strategy and source-level eligibility, execution,
corporate-adjustment, EOD and protective-SELL paths have since been validated
in the local Windows checkout; see
`docs/GEMINI_STAGE3_WINDOWS_VALIDATION_2026-11-15.md`. The focused deterministic
matrix passed after the shared Windows audit-publisher fix. The full repository
suite remains incomplete in the current Windows execution environment because
an unrelated Stage 5 runtime test fails and a dashboard `TestClient` hangs
during asyncio socket-pair startup. No Stage 3 failure remained in the focused
matrix.

Actual 120-session NSE circuit evidence, full Nifty 500 and VIX provider
history, both NSE event-feed responses, authenticated Upstox action details,
split/bonus raw-history proof, an original swing ledger, and live session
behavior still require genuine external/account evidence. Deterministic
fixtures do not certify exchange coverage or profitability. The profile remains
inactive; no deployment, live broker connection or order placement occurred.
