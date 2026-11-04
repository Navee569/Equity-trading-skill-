# Step 10 — Offline NSE swing and positional historical research

**Scope:** Full source implementation for isolated reproducible non-live strategy replay and reporting; **investment/strategy acceptance remains NOT_ACCEPTED** without independent historical evidence. The next development step is NOT authorized by a green software build alone.

## Reuse contract
- Source signal/ranking formulas remain `vendor/momentum_swing_india/backend/strategy.py` at `7e3443bc00fb8f0639406dcfcf4e4e39a08968bb`, and Clenow paper signal/action functions from `G1BS/nse-momentum-clenow` at `c3f9e226abe8ef868f12cb70e1ab737df58d7aac`, through existing `india_trader.swing_scan.screen_swing` and `india_trader.positional_scan.screen_positional`. No formulas or historical-source platform were recreated.
- Paper ledger/order/fill/risk/cost logic is the **existing Step 8** `india_trader.overnight_paper` plus `LocalPaperBroker`, `paper_costs` and `paper_accounting.reconcile`. Every test fold uses a disposable directory, independent ₹ capital, strict validated source history and exact one-session-at-a-time data cutoffs. The existing intraday portfolio and the user's overnight portfolios are never passed into the replay engine or mutated.
- `india_trader.research_history.ResearchArchive` remains the immutable source hash/schema authority. `india_trader.backtest_archive.archive_tape` creates a data tape from exact Step 7 universe/Nifty/stock IDs without inventing official historical membership, retrospectively captured prices or adjusted corporate actions.
- Existing React/FastAPI UI is extended, **not replaced**. An optional report under `trader/state/overnight/backtests/{swing|positional}.json` displays source digest, fold outcomes, fees, Nifty reference, equity curves and explicit acceptance blockers. This is read-only and authorized by the existing bearer-token endpoint.

## Tape input specification

This tool accepts only a **local** JSON tape, never a live-market API, an order feed, a spreadsheet of cherry-picked fills, or a present-day NASDAQ/Yahoo universe relabeled as NSE. Keys:

```json
{
  "schema": 1,
  "market": "NSE_CASH_DELIVERY",
  "price_policy": "RAW_UNVERIFIED",
  "membership_policy": "RETROSPECTIVE_STATIC",
  "source_description": "Named offline source or archive, with explicit limitations",
  "captured_at": "2026-11-03T19:00:00+05:30",
  "history": {
    "^NSEI": [{"date":"YYYY-MM-DD","open":101.0,"high":102.0,"low":99.0,"close":100.0,"volume":1000000}],
    "TEST.NS": [{"date":"YYYY-MM-DD","open":101.0,"high":102.0,"low":99.0,"close":100.0,"volume":1000000}]
  },
  "membership_events": [{
    "effective_date": "2026-11-03",
    "observed_at": "2026-11-03T19:00:00+05:30",
    "members": ["TEST.NS"],
    "source": "Observed membership source description"
  }]
}
```

Each series must actually have **at least 260 and at most 1500 ordered completed daily bars**. The one-row example is schematic and will deliberately fail validation. At least one Nifty index series, 1–100 distinct historical NSE equities, at most 51 members in any one membership observation, well-formed OHLCV, no future/duplicate bars, and immutable membership observations are required. The 51-member limit preserves exceptional official index snapshots without declaring a dummy demerger symbol tradable; the larger history limit allows former and later constituents to coexist. Inputs are research-only; even a cryptographically sound local hash does not establish they were historically known.

`membership_policy=OBSERVED_AS_OF` refuses a constituent list observed after the 18:00 IST decision timestamp or effective after the decision day. An announced future membership change may be recorded before its effective date. `RETROSPECTIVE_STATIC` permits exploratory calculations but explicitly raises `STATIC_MEMBERSHIP_SURVIVORSHIP_BIAS`. Earlier exchange sessions outside the product's verified 2026 holiday calendar are replayed from the supplied tape only and flagged as unverified historical calendar, never treated as verified live sessions.

Real NSE history includes occasional weekend or otherwise nonstandard sessions. Such tape dates require an optional `special_sessions` list with one entry per nonstandard index date: `session`, `bhavcopy_sha256`, `index_sha256`, and `source`. The offline NSE-format importer derives these entries from the paired local report files. Hashes and a local source label identify the input bytes but do not independently authenticate NSE publication or prove normal-session execution timing. A nonstandard date without a matching entry is rejected; a declared date keeps `SPECIAL_SESSION_SOURCE_NOT_INDEPENDENTLY_VERIFIED` in the acceptance blockers. Do not silently drop genuine special-session bars from five-year research history.

## How to run with existing Step 7 research snapshots

First create a local `stocks.json` file containing exact saved Step 7 content-addressed daily snapshots:

```json
{"TEST.NS":"<64-character daily archive snapshot digest>"}
```

Use an independently saved **custom universe snapshot whose members exactly equal the stock-map keys** and a Nifty benchmark snapshot; no silent truncation of Nifty 500 constituents.

```powershell
python -m india_trader overnight-backtest-archive --archive-dir trader/research-archive --universe-id <64-hex-universe-snapshot-id> --benchmark-id <64-hex-benchmark-snapshot-id> --stocks-json stocks.json --out my-history.tape.json
python -m india_trader overnight-backtest --input my-history.tape.json --strategy swing --folds 3 --holdout-sessions 20 --capital 500000 --stress-bps 30 --out trader/state/overnight/backtests/swing.json
python -m india_trader overnight-backtest --input my-history.tape.json --strategy positional --folds 3 --holdout-sessions 20 --review-weekday 4 --out trader/state/overnight/backtests/positional.json
```

The archive folder path in that example is illustrative: use the actual Step 7 archive directory; no assumption that the directory exists. Without sufficient real historical snapshots for the requested period, conversion or replay **fails closed**, never invents candles. The file output rejects unsafe paths, overwrites of unknown JSON, symlinks, credentials, and actual paper ledgers.

Use your existing dashboard **Swing** and **Positional** tabs to view reported fold outcomes. Report files are produced only by explicit offline runs; no background AI, broker network requests, scheduled live trader activity or model usage is induced by opening the UI.

## Chronology, costs and exit policy

1. Reuse 260 prior daily sessions for each indicator warmup, with Nifty regime and cross-source OHLCV checks. A local `OfflineFeed` admits only research/replay-day or past bars, never a future day or a live broker call.
2. Each simulated 19:00 IST decision first settles a previously staged batch on **a later completed session's close**. It never fills a buy or sell on the same signal close. Fill reason is `NEXT_COMPLETED_SESSION_CLOSE_RETROSPECTIVE`. There is no inference about the actual next open or achievable liquidity.
3. Existing Step 8 risk, real whole-share count, max gap, cash reservations, capital concentration, max volume participation, 10 bps baseline slippage and configurable illustrative Indian delivery costs (STT on both sides, fees, GST, stamp, DP sell) remain fixed and reconciled.
4. Existing EOD monitor trails stops and also stages a take-profit sell on a verified EOD target breach, but does not claim the prior close filled; the sell is deferred to the **next** completed session. Missing quote, pending batch and reconciliation errors block research.
5. For each fold, fresh isolated capital is used. Strategy parameters **are pinned, not fitted**; prior bars are indicator history, not a learned model. This is a fixed-rule expanding-history / forward-test evaluation, not parameter-optimized machine-learning walk-forward selection.
6. Reports include realized net fees, P&L, win rate (null on no trades), profit factor (null if no losing trades), annualized Sharpe (null without variance), max drawdown, Nifty unc osted reference return, excess percentage points, per-fold equity and trades. A separate **ex-post extra-slippage friction** sensitivity case reduces P&L without altering Step 8's frozen ledger; it is not falsely labeled a second broker execution model.

## Acceptance gates

Static thresholds: at least 3 nonoverlapping folds / 60 test sessions, 20 realized trades, each fold profit factor ≥1.2, Sharpe ≥0.8 and maximum drawdown ≤15%, nonnegative stressed fold returns, no blocked candles, genuine pre-observed membership, independently audited PIT/corporate action source records, accepted fee assumptions, and broker-independent repeatability. Thresholds are *necessary but not sufficient*. No claims of profitability or investment acceptance are authorized on retrospectively collected/corporate-action-unverified data.

This code **always returns `acceptance=NOT_ACCEPTED`**, `backtest_ready=false`, `historical_corporate_actions_verified=false`, `source_provenance_independently_verified=false` until independently sourced evidence and independent acceptance are genuinely available. UI must not display an "approved" badge even when a synthetic/exploratory curve is positive.

## Current unresolved evidence and acceptance boundary

- No verified historical NSE constituent membership dataset/delisting history for the entire test horizon, independent timestamped arrival of each price input or a verified split/dividend-adjustment series has been supplied.
- Broker contract-note level delivery fees and historical intraday liquidity/stop fill feasibility are not verified; a completed EOD close cannot prove a broker-executable exit.
- Historical exchange calendar for years before 2026 requires separate independent sourcing.
- Windows-local application/provider acceptance remains delegated to Codex per Rule 3, and it is **NOT_TESTED**, not passed.
- Therefore Step 10 software may be complete and CI-green while **Step 10 evidence acceptance remains OPEN**. Under Rule 2, do **not** start Step 11 solely because these software tests pass.


## Step 10 continuation — local NSE report ingestion (not acceptance)

New, paper-only CLI: `python -m india_trader.nse_eod_archive`. This is an **offline importer** of separately acquired NSE-format archives; it performs NO HTTP fetch and requires NO keys. It does not alter the original scanners, Clenow formula, paper ledger, or original Day-Trader-INDIA repository. It exists because historical prices cannot be certified by the former Yahoo-derived Step 7 tape.

Official source discovery:

- NSE equity daily reports: https://www.nseindia.com/all-reports (CM-UDiFF Common Bhavcopy Final ZIP, introduced in place of older formats).
- NSE daily and historical reports: https://www.nseindia.com/static/resources/historical-reports-capital-market-daily-monthly-archives
- NSE Indices historical data: https://www.niftyindices.com/reports/historical-data
- Corporate actions: https://www.nseindia.com/companies-listing/corporate-filings-actions

Obtain an authorized local set of either `BhavCopy_NSE_CM_0_0_0_YYYYMMDD_F_0000.csv.zip` (UDiFF ZIP, newer exchange format) **or** `sec_bhavdata_full_DDMMYYYY.csv` (NSE full bhavcopy CSV) and corresponding `ind_close_all_DDMMYYYY.csv` index reports. Each input folder must use exactly one equity report format; mixing is rejected. `sec_bhavdata_full` frequently contains leading-spaced headers, which the importer normalizes before checking for duplicate column names. Historical NSE membership and raw corporate-action reporting must still be obtained and audited separately. Supply at least 320 consistent historical trading sessions to support the default 260-day warm-up and 3×20-session forward testing (up to 1500 accepted), with **every requested equity present in every report**. The importer rejects missing daily pairs, malformed/future dates, duplicate securities, incompatible prices, unsafe ZIPs, and symlinked inputs. It cannot infer historical holidays absent from both folders. The index report may omit volume: the tape stores **0 = unavailable index volume**, never a fabricated positive figure.

Example (Windows path names illustrative):

```powershell
python -m india_trader.nse_eod_archive --bhavcopy-dir .\official_raw\equities --index-dir .\official_raw\indices --symbols RELIANCE.NS,TCS.NS --out .\research-official-format.tape.json
python -m india_trader overnight-backtest --input .\research-official-format.tape.json --strategy swing --folds 3 --holdout-sessions 20 --out .\swing.backtest.json
python -m india_trader overnight-backtest --input .\research-official-format.tape.json --strategy positional --folds 3 --holdout-sessions 20 --out .\positional.backtest.json
```

The output is always `price_policy=RAW_UNVERIFIED`. Without a membership event file it uses `RETROSPECTIVE_STATIC` and explicitly reports survivorship bias. `--membership-json` may supply strictly schema-valid `[{ "effective_date": "YYYY-MM-DD", "observed_at": "...+05:30", "members": ["TCS.NS"], "source": "..." }]` events; these are **caller declarations, not independently verified timestamps**. Events unavailable as of a decision are rejected, and no metadata from a caller can mark provenance or corporate actions certified. Raw prices may include unadjusted split/bonus discontinuities; results therefore remain `NOT_ACCEPTED`.

Imported file SHA-256 digests and content hashes establish local repeatability, **not NSE signatures, proof of availability when a past trade was decided, or authorized reproducibility for live execution**. Do not add raw exchange archives, personal credentials or generated research tape data to the Git repository without explicit data redistribution permission.

Acceptance still requires independently timestamped/traceable prices, historical constituent/suspension/delisting coverage, verified corporate-action event adjustments and cash dividends, historical calendars, contract-note-level fee and execution feasibility, and genuinely performed non-synthetic forward tests. Existing Step 10 acceptance blockers are **not** waived. Windows-local validation remains delegated to Codex per Rule 3.
