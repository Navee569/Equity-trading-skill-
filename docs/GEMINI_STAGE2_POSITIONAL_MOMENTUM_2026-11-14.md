# Stage 2 — Nifty 500 monthly POS_MOMENTUM implementation

Source base: Stage 1 commit \`1dd705fca70d353b3602da511d13025ef4cee946\`.
Branch: \`feature/gemini-stage2-positional-monthly-2026-11-14\`.
Scope: Gemini comparison plan Stage 2 ONLY. Swing and intraday strategies are not changed.
Code is PAPER_ONLY; no live broker orders. No historical paper cash or fills are reset.

## Strategy

New local strategy identity: \`POS_MOMENTUM\` / \`positional-momentum-gemini-v1\`.
Legacy positions remain \`CLENOW_POSITIONAL_NSE\` and retain frozen legacy stops,
live protection, order fee schedule and weekly review treatment.

- Rank current official Nifty 500 members using adjusted completed daily OHLCV;
  require at least 260 observations. Compute returns P[t-21]/P[t-126]-1
  and P[t-21]/P[t-252]-1. Divide each by annualized 252-session volatility,
  then z-score across eligible stocks and weight 50/50.
- Require price >= Rs100, 126-session median traded value >= Rs20 crore,
  positive 6–1 momentum, close above SMA150, no recent five-session circuit,
  below 15% circuit frequency over 126 sessions, and dated ASM/GSM/T2T
  surveillance, sector and corporate-action adjustment proof.
- Verified Upstox NSE_INDEX|Nifty 500 index history must close above SMA200
  for any new BUY. No Nifty 50 substitution. Index data absence blocks BUY.
- Monthly ranking after LAST verified trading session, next month's first
  eligible NSE session morning 10:00–11:00 regular continuous session.
  A missed morning is retried for at most three verified sessions of
  that month, with fresh index regime and dated exchange flags.
  Duplicate month staging is blocked; exhausted attempts recorded.
- Five roughly equal-valued holdings at equity <=Rs300,000; above this
  ten to fifteen holdings, based on explicit 30k-per-slot scale.
  Retain old new-profile positions within top 25 for five-slot version,
  or top 40 at larger balances.
- Cash/fees and per-stock exposure <=20%; at most two names per sector
  and <=40% actual equity per sector. Do not assume cash from pending SELLs.
  Existing legacy positions consume slot, exposure and sector budgets
  but remain under their original exit contract.
- Rebalance when holding weight drifts by >5 percentage points, except
  mandatory risk/eligibility exits. Final fills recheck current limits.
- **No profit targets**: target_inr is null in actual order/position schema;
  LocalPaperBroker no longer requires a fabricated target for this profile.
  Record frozen initial fill and EOD structural policy for each new position.
- Daily verified EOD structural exits: closing price <=80% of initial
  fill OR three completed POST-ENTRY closes each below their own SMA200,
  or membership/surveillance invalidation; execute later at verified
  available quotes only. No intraday quote/low or 8% trailing ordinary exit.
- Daily Nifty 500 risk-off: no new buys; stage actual-value reductions to
  <=40% portfolio equity net of legacy exposure. Risk-off may not be fully
  achievable while legacy holdings retain their older policies; never
  silently liquidate those positions.
- Durable EOD SELL intents are independent of monthly BUY batch and AI
  veto; monitored in the 10–11 regular session, and during a verified
  special continuous session for risk exits only. Stale/missing data
  creates a visible blocker, not a fabricated fill.

## Daily eligibility evidence — automated with conservative exclusions

A new **isolated paper-only** \`positional_evidence\` Docker Compose worker runs
\`python -m india_trader.positional_eligibility_auto run --interval 900\`.
It is intentionally separate from market-hours SELL protection and trading
orchestration, so an NSE archive outage cannot prevent exit monitoring.

The complete-source builder
\`python -m india_trader.positional_eligibility_auto once --root .\`
collects and fingerprints:

1. Same-day official Nifty 500 constituents and Industry provenance from the
   published index CSV, plus authenticated Upstox company-profile `sector`
   values for the actual sector concentration limit. Industry is NOT an
   interchangeable sector label: missing sector profiles block new BUYs.
2. The exact-date NSE \`REG1_IND{DDMMYY}.csv\` regulatory indicator.
   **NSE GSM 100 means not applicable, but GSM 0 means identified**.
   Unknown stage, unsupported security status or missing constituent blocks
   the entire report. ASM/T2T exclusions are explicit.
3. Dated NSE \`sec_list_DDMMYYYY.csv\` price bands together with
   \`sec_bhavdata_full_DDMMYYYY.csv\` for the last 126 verified Nifty 500
   index sessions. The immutable per-date SHA256 snapshots make restarts
   resume a partially completed lookback. Missing dated files or stock
   coverage never become zero hits. **F&O stocks with no fixed band remain
   circuit-history-unverified**, because NSE's dynamic price limits can flex.
4. Authenticated read-only Upstox corporate actions for all current
   constituent ISINs, reconciled with the official NSE date-scoped
   `corporates-corporateActions` equity endpoint for 260 historical
   sessions and the following three days. Splits, bonuses, mergers,
   consolidations, rights and unknown capital events block the symbol
   if EITHER source reports them. Missing official NSE event evidence
   blocks the entire audit. No historical series is silently
   back-adjusted. Live completeness/continuity remains for Codex QA.
5. Upstox **Nifty 500** completed index daily history, no Nifty 50
   substitution. The index's actual last 126 trading dates anchor the
   NSE archive lookback.

The writer produces one **immutable**, dated full-index artifact:

\`trader/state/overnight/eligibility/YYYY-MM-DD.json\`

Each record has independent \`adjusted_prices_verified\`,
\`surveillance_verified\`, \`circuit_history_verified\` flags, original
NSE raw indicator codes, sector classification, the 126/5-session hits,
dual-source corporate-action provenance, verified sector source and source
SHA256. Excluded and missing-input
stocks remain represented with *negative/unknown* evidence rather than being
quietly dropped. The existing \`positional_eligibility.load\` contract
continues to be authoritative for the month-end scanner and next-session
entry recheck. **The first morning as well as every retry must recheck the
previous completed NSE session's index regime and eligibility; no monthly
research plan is a permanent order authorization.**

Manual audited CSV ingestion remains an opt-in fallback:
\`python -m india_trader.positional_eligibility_import --root . --as-of YYYY-MM-DD --csv /secure/audit.csv --source-sector OFFICIAL-SECTOR-REFERENCE --source-surveillance NSE-SURVEILLANCE-REPORT --source-circuit NSE-PRICE-BAND-HISTORY --source-adjustments VERIFIED-CORPORATE-ACTION-AUDIT\`.
The importer checks shape and coverage, **not the truth of its external data**.
Never write guessed TRUE flags, and never overwrite a dated audit to force
a buy.

Read-only diagnostics:
- \`python -m india_trader.positional_eligibility_auto status --root .\`
- \`python -m india_trader.positional_momentum_control --root . --readiness\`

**Operational limitations:** No actual exchange report downloads or Upstox
credentials have been exercised in this GitHub-only implementation session.
NSE endpoint availability/CSV revisions, NSE corporate-action API access,
Upstox profile-sector availability, historical event coverage,
dynamic-band histories, full-data restart timing and ledger
compatibility require Codex QA plus an authorized VM staging run. Until
every required per-stock evidence flag is verified, that stock must be
excluded; no fabricated BUY is permitted. The pipeline may produce zero
eligible stocks when NSE historical evidence cannot be proven.

## Deployment and activation

1. Back up VM's running code revision, ledger JSON, settings and Docker
   image/commit using Stage 1 baseline snapshot BEFORE any deployment.
2. Deploy only after the Codex QA suite confirms historical open positions,
   cash and exits remain compatible. Activation does NOT occur merely
   by pulling the new Git branch.
3. Run \`python -m india_trader.positional_momentum_control --root . --status\`
   to inspect account and version.
4. Explicitly opt into NEW positional signals with
   \`python -m india_trader.positional_momentum_control --root . --activate\`
   only once outstanding legacy BUYs/staged batches are finished.
5. Run the isolated `positional_evidence` sync and verify its immutable
   daily report and source hashes; activate new BUY signals only after
   Codex QA and legitimate NSE/Upstox data are verified. Never place live
   broker orders.

The legacy \`overnight_risk_policy\` and \`overnight_cost_schedule\` remain
unchanged in Stage 2. Versioned cost-model reconciliation belongs to Stage 5.
Do not misrepresent the schedule as the verified updated Upstox fee schedule.

## Final source-level hardening — 14 November 2026

Implementation includes the additional end-to-end Stage 2 safeguards below:

- Every **partial BUY fill** goes through the isolated candidate-version
  `positional_momentum_entry.fill_room` gate inside
  `LocalPaperBroker.fill`, with account paper-only identity, explicit
  NORMAL session watcher proof and a current 10:00–11:00 action-time window.
  An order previously approved at 10:01 is *not* perpetual fill authority.
- **All pre-existing holdings**, including legacy Clenow shares, count toward
  marked total exposure, sector values, and 5/10–15 filled positions.
  Every other pending BUY also consumes outstanding value, sector capacity
  and an eventual portfolio slot. Pending SELLs do not release cash or
  exposure. Missing or stale live marks and unverified legacy sector labels
  block **new BUYs**, never disable protective exits.
- Fill caps are reevaluated after modeled fees reduce actual cash/equity.
  If a lower whole-share quantity is still within the limit, the broker
  recomputes that quantity's modeled charges and checks the new limits
  again before mutating the ledger. No fee-adjusted concentration breach
  is accepted on the basis of a pre-fee calculation.
- The per-action execution worker independently rechecks the true current
  clock and fresh `NORMAL` session proof before creating a new BUY.
  An equally timed `SPECIAL` session cannot authorize a new entry.
  Already-authorized EOD protective SELLs still use the supported
  continuous-session exit path.
- Recovered month-end research is allowed only after the *source session's*
  completed EOD, including a post-midnight Docker scan. Unverified future
  holiday/session calendars fail closed rather than declaring a guessed
  last trading day. The existing month-keyed ledger staging prevents
  duplicate rebalances on restart.
- Existing holdings below the required positive 6–1/SMA150 trend cannot
  remain merely because they are still top-25 ranked. A risk-off
  monthly review cannot generate an upward share resize or new BUY.
- Every pending/retrying BUY rechecks source-close gap, top-of-book spread,
  date-specific corporate-action/surveillance evidence, and *the current
  sector against the staged month-end sector*. A changed sector cancels
  the outstanding stale entry rather than using its obsolete risk bucket.
- New deterministic test coverage:
  `tests/test_positional_momentum_stage2_fill_caps.py`, as well as
  updated `tests/test_positional_momentum_stage2.py` and
  `tests/test_positional_momentum_stage2_recovery.py`.

**Scope and certification:** These are committed *source-level changes*.
The tests above have been authored, **not executed or reported as passing**.
Full Codex validation, approved NSE/Upstox evidence, VM staging, operator
activation, and production deployment have **not** been performed. The
next strategy stage is explicitly **not started**.

## Codex QA checklist (tests intentionally not run here)

- New \`tests/test_positional_momentum_stage2.py\`, all prior tests and
  compile/import validation.
- Stop and target NULL serialization from report -> batch -> order ->
  partial fill -> position -> protection -> trade -> report.
- Correct 21-session skip-month indices, 252 log-vol, z-score dispersion,
  median turnover, Nifty 500 only, source-day alignment.
- Completed close vs intraday low; three consecutive post-entry SMAs;
  risk-off daily actual-value 40% cap, partial reductions, sector exposure.
- Genuine missing exchange flags and provider failures block BUY while
  protective EOD SELL continues.
- Pre-existing Clenow holdings still use their old rules and are never
  silently migrated or liquidated. Legacy risk cost snapshots reconcile.
- Full universe scan; dated month-end including holidays and special
  sessions; 3-session restart retry, no repeated monthly staging.
- Fills partial/stale/quote unavailable; no duplicate SELL after restart;
  pending SELL proceeds never counted as settled cash; batch exhaustion
  and version observable on dashboard.
- Real-time intraday, swing and positional P&L continues independent of
  EOD structural exit evaluation.
- Historical backtest adapter remains labelled NOT_ACCEPTED: it is not
  evidence of positive expectancy. Stage 5 includes proper PIT
  composition, net-fee comparison and chronological backtests.

**Status**: Automated official-source ingestion, versioned monthly strategy,
entry rechecks and EOD protection committed to Stage 2. Code not yet validated
by Codex. VM staging/deployment and live provider connectivity NOT VERIFIED.
The Gemini positional profile remains inactive without an explicit operator
activation; no existing positions or deployed ledgers were changed.
Stage 3 has NOT started.
