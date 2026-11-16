# Gemini Stage 4 — versioned intraday ORB paper strategy

Branch: feature/gemini-stage4-intraday-orb-2026-11-14
Base: Stage 3 source commit 676e038a3271272f387596d52ea64567b108e709
Current: Stage 4 source implementation committed. Local Windows deterministic
acceptance has since passed; see `docs/GEMINI_STAGE4_WINDOWS_VALIDATION_2026-11-16.md`.
All activity remains PAPER_ONLY. No live order routing, deployment, merge or capital reset.

## Implementation scope

The source priority is Gemini_Strategy_Comparison_and_Change_Plan.md
dated 14 November 2026, specifically its intraday comparison and Stage 4.
The existing scanner, market-session witness, local simulated broker, exit
monitor and historical legacy intraday holdings remain the execution spine.

New candidate strategy: intra-orb-gemini-v1.
Default/historical strategy: intra-orb-legacy-v1.
New entry/risk/exit logic is version isolated. Actual legacy paper cost
schedule retains its existing cost-policy identity until Stage 5 validates
a new broker charge model. There is no new real brokerage interface.

## Versioned source and end-to-end flow

1. india_trader/orb_gemini.py is the pure Gemini rule set: Nifty500
   close above 50-SMA, India VIX in 12-24, stock daily close above
   50-SMA, prior-session liquidity, first volume-qualified breakout,
   14 completed true ranges including previous cash session, source
   09:15 opening gap, actual-fill 2R and cumulative R stops.
2. india_trader/intraday_orb_universe.py is the complete 500-member
   next-session EOD research and 25-stock prior-day relative-volume
   ranking, sourced from authenticated completed EOD bars and verified
   exchange surveillance/sector/circuit/corporate/earnings evidence.
   Missing source data results in DATA_INCOMPLETE, not a safe-stock
   assumption. Exact membership fingerprint and research date are
   checked upon load and on every simulated pending BUY fill.
3. india_trader/orb_macro_blackout.py enforces dated RBI 2026-27
   monetary policy meeting blackouts, operator-reviewed official Union
   Budget dates and adjacent midweek verified NSE holidays. Unknown
   future dates do not silently become clean entries.
4. india_trader/market_engine.py retains the existing ORB engine but
   gates candidate signals through the new 25-name list, normal NSE
   session witness, gap, spread, event and ATR checks. It rechecks
   the top-25 list after a scanner restart; no new Gemini signals
   are admitted from a stale prior-session watchlist.
5. india_trader/ai_committee.py preserves the original strict
   signal identity parser; candidate metadata is propagated without
   requiring a new AI committee for direct rules-based entry.
6. india_trader/intraday_orb_execution.py runs under the existing
   paper-lifecycle lock: rechecks source-day numerics, index quote,
   official events, macro dates, cash, daily order count and source
   5-minute bars; creates a local BUY; independently monitors Gemini
   holdings. Sells precede all BUY eligibility. A 15:05 or earlier
   time exit persists as a SELL intent when no fill evidence exists.
7. india_trader/auto_paper_broker.py rechecks the CURRENT Nifty500
   index membership, top25 source-day evidence, broker quote and
   news/macro/index proof, 0.5% risk and net daily drawdown on every
   simulated partial fill. Source changes do not rewrite legacy
   holdings or historical fills. The canonical submitted order
   is the object used for simulated fills and journal records.
8. india_trader/intraday_sources.py now reads exact NSE_INDEX|Nifty 500
   from Upstox, independently corroborating its previous close
   against the completed EOD benchmark. It does not substitute
   Nifty50 or Yahoo for a live BUY decision.
9. compose.yaml adds a separate paper-only preselection research
   worker. It does not activate a new intraday BUY profile.

## Exact Stage 4 candidate constraints

- Complete Nifty500 nightly research; at most 25 selected from the
  highest previous-day relative volumes.
- Cash equity price at least INR 100; median daily 20-session turnover
  at least INR 50 crore; 20-session daily average volume at least
  500,000 shares; close above SMA50. Nifty500 benchmark above SMA50,
  previous completed India VIX 12 through 24.
- Verified surveillance, circuit-history, corporate adjustment and
  future board/earnings/ex-date evidence; unknown sources block BUYs.
- Normal verified NSE 09:15 opening. OR from first three complete
  five-minute bars. Signal closes strictly above OR high with at least
  1.5 times those three opening-bar mean volumes. The FIRST
  qualifying volume breakout is used even if an earlier price-only
  crossing lacked volume. Gaps in completed bars block signals.
- Eligible completed signal from 09:35 to 13:30, expires by next
  five-minute boundary, and never filled after 13:35. Final quote
  age at most 10 seconds; spread at most 12bp. Opening gap derives
  from the actual 09:15 open relative to previous EOD close,
  between -0.5% and +2%, not from later breakout price.
- Initial stop is maximum of (OR low x 0.998) and
  (five-minute signal close - 1.5 x ATR14). ATR14 includes
  prior-session completed true ranges. Valid actual stop risk
  distance is between 0.6% and 2.0%.
- Freeze initial R and 2R target from FIRST actual simulated fill;
  subsequent partial fills do not move the initial stop backwards.
- At +1.2R high-water, protect cost-aware breakeven using actual
  average cost and paid/expected exit fees; at +1.5R additionally
  trail the minimum low of the last two completed five-minute bars.
  Missing bars cannot erase the already earned lower milestone.
- Maximum 0.5% nominal trade risk of allocated marked equity;
  1.5% combined NET realised/unrealised daily drawdown brake,
  25% stock notional cap, maximum two simultaneous stocks,
  one active name per sector, at most one stock/day entry.
  Existing per-day trade/order ceilings, cash fees and pending
  reservations still apply.
- A dated -1.5% Nifty500 market decline prevents NEW BUYs only.
  Protective exits and mark-to-market P&L remain separate.
- Flat regular-session Gemini positions by 15:05 with earlier
  session-close boundary when verified. Unavailable candles
  generate pending durable SELL intent, NEVER fictional fills;
  the ledger keeps the current holding until a real simulated
  SELL can be evidenced.

## Official macro schedule

RBI meeting schedule dated 23 March 2026:
https://www.rbi.org.in/scripts/FS_PressRelease.aspx?prid=62422

This source covers the RBI MPC meetings through 5 February 2027.
Later dates require a new verified official schedule; static 2026
dates are not projected into future years. The January 24–February 7
Union Budget period requires a separately reviewed government
publication with source URL, SHA256, budget year and review time at
trader/state/intraday-official-budget-calendar.json. There is no
guessed February 1 date. Unexpected government holidays or
unavailable NSE future-calendar proof block new entries.

## Regression fixtures authored, not executed

- tests/test_orb_gemini_stage4.py: first qualified breakout, ATR warmup,
  event/trend/VIX/volume/gap/12bp gates, actual 2R, cumulative
  breakeven and two-low trailing, stock/sector/drawdown caps.
- tests/test_intraday_orb_universe_stage4.py: all 500 processed,
  deterministic top25 rank, previous-session research, fresh
  session/membership and one unavailable stock fail-closed.
- tests/test_orb_macro_stage4.py: RBI/Budget official source and
  adjacent NSE midweek holiday/unknown year restrictions.
- tests/test_orb_gemini_stage4_broker_ledger.py: broker canonical
  submitted order and simulated 2R fill; stale Nifty500 index proof
  and changed research watchlist do not spend paper cash.
- tests/test_orb_gemini_stage4_time_exit.py: 15:05 outage causes
  durable, deduplicated SELL intent but no fabricated fill;
  earlier verified session closing advances time exit.

Codex commands to execute as a separate validation task:

    python -m compileall -q india_trader tests
    python -m pytest -q tests/test_orb_gemini_stage4.py tests/test_intraday_orb_universe_stage4.py tests/test_orb_macro_stage4.py tests/test_orb_gemini_stage4_broker_ledger.py tests/test_orb_gemini_stage4_time_exit.py
    python -m pytest -q
    docker compose config -q

Additional acceptance: actual Upstox index and 5d OHLCV provider
schemas, NSE earnings/surveillance dates, continuous cash-session
proofs, Nifty500 completeness, fee reconciliation and partial
fills/restart/market-close replay, unchanged legacy ledgers,
market after special session and genuine paper-only order behavior.

## Operator activation boundary

No running VM or existing positions were touched. Default remains
intra-orb-legacy-v1. After source/QA validation, an operator may
explicitly set the exact key intraday_strategy_version to
intra-orb-gemini-v1 in BOTH files:
  trader/settings/market_engine.json
  trader/settings/paper_lifecycle.json
while preserving all other settings, capital and strategy versions.
Controlled worker restarts are required to read configuration.

Additional late-stage safety fixes: broker-side expiry enforcement
on every pending/partial BUY, confirmation that the order mutated is
the exact journal-stored order, strict index vs stock EOD session
alignment, and a distinct NO_ELIGIBLE_STOCKS nightly outcome when
all 500 were checked but none passed. Missing or unclassified
sectors on legacy holdings/pending BUYs cannot grant a new
candidate strategy sector slot.

Windows validation now covers the local deterministic implementation and
cross-stage compatibility. Full-repository validation is still incomplete in
the current execution environment: the Stage 5 runtime trace fails and a
dashboard TestClient stalls during Windows asyncio startup. Authenticated
fresh-session integration and actual full-universe coverage remain separate
evidence requirements.

No historical profitability, positive edge or test pass is implied.
Stage 5 broker-specific costs and chronological baseline comparisons
have not started. Source acceptance is not production certification.
