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

## Data requirement — mandatory

Current GitHub source DOES NOT contain a verified daily ASM/GSM/T2T, circuit
event, adjustment and sector audit service. For safety, the new strategy
requires an external reliable dated JSON evidence artifact:

\`trader/state/overnight/eligibility/YYYY-MM-DD.json\`

Required top-level keys:
- schema = 1
- as_of = YYYY-MM-DD
- benchmark = NIFTY500
- orders_possible = false
- source_kind = DATED_EXCHANGE_AND_ADJUSTMENT_AUDIT
- captured_at = timezone-aware ISO timestamp, no earlier than 17:00 IST
- universe_sha256 = SHA256 of sorted Nifty 500 tickers joined with LF
- source: strings of reliable source/provenance references
  under sector, surveillance, circuit, adjustments
- stocks: all current symbols as keys; each row must have
  as_of, adjusted_prices_verified=true,
  surveillance_verified=true, circuit_history_verified=true,
  asm_stage=0, gsm_stage=0, t2t=false, sector string,
  circuit_hits_126 as int, circuit_hits_5 as int.
  Excluded symbols must still carry dated trustworthy data so ranking
  coverage is not made to appear complete by silently dropping them.

The implementation also includes a strict audited-file importer:
`python -m india_trader.positional_eligibility_import --root . --as-of YYYY-MM-DD --csv /secure/audit.csv --source-sector OFFICIAL-SECTOR-REFERENCE --source-surveillance NSE-SURVEILLANCE-REPORT --source-circuit NSE-PRICE-BAND-HISTORY --source-adjustments VERIFIED-CORPORATE-ACTION-AUDIT`.
Input CSV columns are: ticker, as_of, sector, adjusted_prices_verified,
surveillance_verified, circuit_history_verified, asm_stage, gsm_stage,
t2t, circuit_hits_126, circuit_hits_5. Bool values must be explicit uppercase
TRUE/FALSE, stage/counts explicit integers. The importer verifies all current
index members, fingerprints the input and writes the dated artifact once.
**This importer validates the format and completeness, not the truth of the
operator's external sources.** It does not independently download or
authenticate NSE surveillance/corporate action files.

Official source discovery (formats must be independently confirmed):
- https://www.nseindia.com/static/regulations/additional-surveillance-measure
- https://www.nseindia.com/static/regulations/graded-surveillance-measure
- https://www.nseindia.com/all-reports (surveillance indicator / price band).

Never fabricate these flags or write true merely to make buys execute.
If an audit is missing, the screener fails closed. Existing held positions
remain managed under EOD protective rules when available; missing
surveillance proof is visibly flagged. The source file is not an exchange
signature; deployment operator must verify and secure its provenance.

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
5. Load legitimate dated eligibility data and Upstox Nifty500 benchmark;
   do not place actual live broker orders.

The legacy \`overnight_risk_policy\` and \`overnight_cost_schedule\` remain
unchanged in Stage 2. Versioned cost-model reconciliation belongs to Stage 5.
Do not misrepresent the schedule as the verified updated Upstox fee schedule.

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

**Status**: Source implementation committed. Codex QA NOT RUN. VM deployment
NOT PERFORMED. Daily external eligibility source NOT CONNECTED.
The live Gemini positional profile remains inactive without an explicit
operator activation. Stage 3 has NOT started.
