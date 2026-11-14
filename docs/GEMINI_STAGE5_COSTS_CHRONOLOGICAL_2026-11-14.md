# Gemini Stage 5 — cost reconciliation and chronological parallel paper comparison

Repository: `Navee569/Equity-trading-skill-`  
Parent Stage 4: `92d597a8240a06fa29f14326444d9ebe523e8511`  
Branch: `feature/gemini-stage5-costs-chronological-paper-2026-11-14`  
Scope: **Stage 5 only**, PAPER_ONLY, no live route or deployment, no capital reset.

## Source deliverables

- `india_trader/gemini_costs_stage5.py`: independent Upstox NSE cash
  charge engine with identifiable 2026-03 tariff; incremental per-order
  brokerage for partial fills; one delivery DP charge per scrip/trading day,
  not per partial fill or sell order; STT, stamp, SEBI, NSE exchange, GST and
  explicit unresolved IPFT. Deterministic, idempotent fee-book replay,
  account contract-note comparison without silent policy switching.
- `india_trader/gemini_stage5_replay.py`: chronological comparison of
  independently generated, evidence-backed baseline and candidate PAPER
  signals/fills. Both use the same captured sessions, Nifty500 TRI,
  2026 tariff scenario, shared three-sleeve capital, auditable level-1
  price mechanics, and 0/15/30/50-bps per-side slippage stresses.
  Produces drawdown, closed-trade expectancy, modeled fees, turnover,
  exposure and minimum cash, plus 2005–2015, 2016–2020,
  2021–2026 and intraday 2022–2023, 2024, 2025–2026 partitions.
- `india_trader/gemini_stage5_observer.py`: READ ONLY observation of
  independent baseline and Gemini paper ledgers, explicit capital sleeves,
  active strategy identities, marked equity and samples. It will return
  WAITING if no real observations have been supplied; it does **not**
  create paper orders or auto-activate the candidate strategies.
- `india_trader/gemini_stage5_capture.py`: operator-run read-only capture
  from six unique independently simulated paper ledgers into a new
  owner-private observation file. Enforces paper-only, expected versions,
  explicit allocations, distinct source paths and original file hashes.
  Does NOT start/enable any of the simulators or mutate the sources.
- `tests/test_gemini_costs_stage5.py`,
  `tests/test_gemini_stage5_replay.py`,
  `tests/test_gemini_stage5_observer.py`,
  `tests/test_gemini_stage5_capture.py`: regression fixtures authored
  for Codex (not executed while preparing this branch).

## Fixed fee assumptions — explicit source and uncertainty

Source: https://upstox.com/brokerage-charges/ (14-Nov-2026). Ordinary
equity delivery brokerage INR 20/executed order (with the 2.5%
small-ticket cap reported in Upstox plan materials); intraday lower of
INR 20 or 0.1% notional; delivery STT 0.1% BOTH sides; intraday
STT 0.025% SELL only; buy stamp 0.015% delivery, 0.003% intraday;
NSE exchange 0.00307% per side effective Mar 1 2026; SEBI INR
10/crore; delivery DP INR 20 per scrip/day on sell; 18% GST on the
applicable fee base.

IPFT is deliberately a configurable zero estimate because dated public
charge tables differ. A result is a MODEL until a real dated account
contract note reconciles each paisa. It is not a verified exact
broker charge, a guarantee of profitability or a recommendation to
use live funds. The pre-March-2026 historical replay uses the 2026
tariff only as an **explicit counterfactual assumption**, not the
actual historic exchange tariff.

### Non-destructive upgrade boundary

Existing Stage 1–4 saved paper ledgers and their `cost_policy_version`
fields MUST remain unchanged. This Stage 5 branch introduces a separate
cost book and data-replay path; it **does not silently convert** the
prior `DELIVERY_SCHEDULE`, re-label earlier fills, edit previous
risk/cost policy snapshots, deploy, or switch the operator's existing
profile. A future production-paper fee-model cutover requires a
separate compatibility/migration proof plus the account's current
contract note. Until then it is not legitimate to report the old
ledger as already using the new charges.

## Required independent evidence for an actual Stage 5 study

The source code alone cannot create historically valid results.
Provide separately captured, timestamped and audited:
1. Nifty500 as-of membership events, **including former/delisted stocks**,
   with observed-at, effective-date and source hash. The complete
   historical horizon must have constituents known at each decision date.
2. Adjusted daily OHLCV **and volume**, original adjustment records,
   benchmark Nifty 500 TRI and India VIX histories and verified normal/
   special-session calendars. Daily data alone is **not** a 09:20
   executable quote.
3. Baseline and candidate strategy decision/fill evidence with exact
   strategy version, decision timestamp, source session and historical
   executable bid/ask, and independent source hashes. Exits, slippage,
   stops and lower-circuit suspensions must be proved or marked unknown.
4. Existing and pending order reservations by session; same shared
   capital allocation for both runs, sells confirmed before buys, and
   the same prospective brokerage-cost assumptions.
5. Paper-ledger snapshots from the same actual observation windows;
   these must remain separate simulations, not double-count a single
   funded portfolio.

Without these inputs, the CLI **fails closed** or flags incomplete
evidence; it never outputs fictitious performance as validated results.
The current repo has not supplied the complete verified input tapes,
nor authenticated VM state/actual Upstox contract notes.

## Interfaces

```bash
python -m india_trader.gemini_stage5_replay --evidence /private/read-only/stage5-evidence.json --output /private/outputs/stage5-results.json
python -m india_trader.gemini_stage5_capture --manifest /private/read-only/six-paper-ledgers-manifest.json --output /private/outputs/capture-2026-11-14.json
python -m india_trader.gemini_stage5_observer --snapshots /private/outputs/capture-2026-11-14.json --output /private/outputs/paper-observation.json
```

These commands create an output file only at a NEW, explicitly chosen
path. Existing account/capital/session files are not overwritten.
The replay consumes timestamped, already generated strategy **actions**;
it does not itself synthesize every baseline/Gemini raw signal from
historical candles. Its outputs therefore remain
`REPLAYED_PAPER_ACTIONS_NOT_STRATEGY_EDGE_VALIDATED` until a separate
source-to-action audit and valid historical tapes establish that link.

## Codex implementation-validation handoff (not run)

```bash
python -m compileall -q india_trader tests
python -m pytest -q tests/test_gemini_costs_stage5.py tests/test_gemini_stage5_replay.py tests/test_gemini_stage5_observer.py tests/test_gemini_stage5_capture.py
python -m pytest -q
docker compose config -q
```

Then independently replay:
- Partial fills and two independent CNC SELL orders of the same
  scrip/day: exactly one DP fee, correct GST, original broker order
  identity; compare with real dated contract note.
- 500-member historical source proof, adjustment events and benchmark
  source alignment; reject survivorship-biased current-only membership.
- Normal open, 09:20 swing, 10:00 positional and 09:35–13:35
  Gemini ORB fills from actual quote evidence. Never fill a buy using
  the same candle that emitted the closing-price signal.
- Stop-first on same-bar stop/target ambiguity unless finer evidence,
  stale quote, corporate action, index holiday and circuit-blocked sell.
- Duplicate/restart idempotence, capital used once across all three
  sleeves, fee/reservation guards and no cross-horizon exit leakage.
- Matched dates and tariffs, net expectancy/turnover/drawdown/peak
  sector exposure, locked 2021–2026 OOS, and 15/30/50-bps stress.
- Parallel 100 intraday trades/60 sessions, 40 swing trades, 3–6
  distinct monthly positional rebalances as *observation milestones*
  only; confirm no paper positions closed under the wrong horizon.

## Current acceptance boundary

The new implementation files and tests are committed, but **Stage 5
is NOT fully complete or accepted**. Missing historical executed-price,
point-in-time membership and contract-note evidence prevents a real,
honest baseline/Gemini performance comparison. Real parallel paper
observation cannot be started or claimed using only the GitHub
connector; the deployment operator must preserve and capture VM
account state and explicitly authorize any future activation.

No source test pass, live provider integration, profitability, account
migration, VM deployment, or actual paper observation is claimed.
Do not advance beyond Stage 5.

## Six-ledger capture manifest

These are **placeholder paths only**, not detected VM paths. Create a private
operator-owned JSON manifest outside the GitHub repository and substitute
the real six existing independent paper ledger files:

```json
{
  "mode": "PAPER_ONLY",
  "capital_inr": 100000,
  "sleeves_inr": {"intraday": 30000, "swing": 35000, "positional": 35000},
  "accounts": {
    "baseline": {
      "intraday": "/private/legacy-intraday/ledger.json",
      "swing": "/private/legacy-swing/ledger.json",
      "positional": "/private/legacy-positional/ledger.json"
    },
    "gemini": {
      "intraday": "/private/gemini-intraday/ledger.json",
      "swing": "/private/gemini-swing/ledger.json",
      "positional": "/private/gemini-positional/ledger.json"
    }
  }
}
```

The sample INR 100,000 is illustrative, **not** a detected account balance
or instruction to reset or allocate actual capital. Six distinct existing
paper ledgers are required. Where baseline and candidate profiles share a
single currently active ledger, the collector rejects it rather than
pretending two independent simulations exist.

For repeated observation, use a new unique output each time and supply
`--previous /private/outputs/earlier-capture.json`. Never commit the
manifest, source ledgers, or capture outputs. Source files are read and
fingerprinted, not changed. Active workers may write concurrently; the
capture performs a pre/post read stat check, but for a coherent moment-in-time
snapshot stop the paper simulation briefly or use the platform's filesystem
snapshot under the operator's control, without altering balances.

## Chronological replay protections added during source review

- Pre-March-2026 historical fills remain explicitly tagged as 2026-tariff
  counterfactuals even when a replay continues into post-March dates.
- Intraday sector-cap admission uses last already-known completed EOD marks
  and same-session executed prices; it does **not** use the later close to
  authorize a morning buy.
- If a historical modeled fill is worse than the available quote, replay
  retains that adverse price rather than replacing it with an optimistic
  best-ask/bid fill when applying shared stresses.
