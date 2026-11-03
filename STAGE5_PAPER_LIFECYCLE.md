# Stage 5 — Autonomous paper-trading lifecycle

Working copy: `C:\Users\prave\Documents\Codex\Day-Trader-INDIA-Stage2`
Branch: `codex/stage2-provider-integration`
Original `Day-Trader-INDIA` checkout: unchanged
Stage checkpoint: uncommitted; included in the later Stage 7 branch commit.

## What Stage 5 does

`python -m india_trader paper-lifecycle run` polls in the foreground. It reads the Stage 4 committee and Stage 3 engine state files, takes only current AI4 `SELECT` decisions, revalidates the original Stage 3 broker signal and its expiry, and waits for the **next completed one-minute bar** to reconfirm the opening-range breakout. It also requires a current completed five-minute broker bar, positive volume, a fresh broker quote and bid/ask spread, and a normal NSE session. The Yahoo and daily-report fallbacks never qualify for simulated entry. Every candidate passes the existing independent `risk_manager.review` before the local paper broker can receive a proposal. It automatically processes ranked candidates, including multiple stocks; no user stock selection or ticket approval is needed for this separate paper simulator.

The entry plan calls the existing `exit_planner.calculate` with the first 15-minute opening range midpoint as a hypothetical stop and a configurable reward/risk multiple as target. The planner rounds the stop down and target to the configured `tick_size_assumed_inr` (example: ₹0.05). This tick is a paper assumption, not a current instrument specification. The exact plan is saved with the simulated order; its stop and target are passed to independent risk review and the local paper broker. The lifecycle also applies explicit configured limits for cash, position size, portfolio exposure, daily risk, daily realized loss, open positions, spread and price movement. It reserves paper cash for pending buys. The local paper broker records order submission, partial or complete simulated fills, cancellations and confirmed holdings in one atomically replaced JSON state file. A restart cannot submit the same signal twice; an operating-system file lock prevents two simultaneous controllers from editing the ledger. A fill uses a fresh broker quote with configured adverse slippage and is capped to a fraction of the latest completed one-minute bar's volume. Repeated polls cannot reuse the same bar's volume capacity.

The `max_sector_exposure_pct` setting defaults to 30% of conservative paper equity. It uses the public [Nifty Total Market constituent CSV](https://www.niftyindices.com/indices/equity/broad-based-indices/nifty-total-market) and its `Industry` classification as the sector bucket. Open positions are counted at the higher of cost and last mark; unfilled buys are counted at their maximum permitted fill price. If the official classification cannot be fetched, a cache no more than seven days old is used. Unknown symbols and unavailable classification block new entries. Existing positions still receive exit checks. Stocks outside the published index cannot receive a new simulated entry until an official classification source is added.

The dashboard has an authenticated **Stop new entries** switch. Its control file is read each paper cycle and before buy submission and fills. A stop cancels pending buys, blocks new buys, and leaves protective sell monitoring active. A malformed control file stops entries. The same control is available without the dashboard:

```text
python -m india_trader paper-lifecycle halt --reason "Manual stop"
python -m india_trader paper-lifecycle resume --reason "Reviewed and resumed"
```

The stop file is `trader/state/entry-control.json` and is included in paper backups. A successful control request waits for an active paper cycle to finish before acknowledging it.

Open paper positions are checked **before** any new entries, without invoking AI. Fresh one-minute broker bars and quotes drive stops, targets, a ratcheting trailing stop and a configurable 15:10 IST flat-by. Pending partial exits continue over later bars. The simulator records the exact exit reason, each fill's modeled costs, net realized P&L and a fresh-quote unrealized estimate. If a quote or bar is unavailable, it records `exit_data_unavailable` and leaves the position visibly open; no fictitious fill is created. It cannot guarantee an exit during outages, illiquidity, a market closure or after the continuous session ends.

The default example uses **hypothetical ₹100,000 capital**, a ₹500 maximum planned loss per entry, ₹1,500 daily loss cap, 10 bps adverse slippage each side and 10% one-minute volume participation. These are paper assumptions, not verified broker terms or a forecast. Prices are rounded to paise; current instrument tick size is not verified. The Stage 5 accounting supplement adds a configurable line-item charge schedule and reconciled portfolio reporting; see `PAPER_ENGINE_ACCOUNTING.md`.

## Commands

```text
python -m india_trader market-engine run
python -m india_trader ai-committee run
python -m india_trader paper-lifecycle run
python -m india_trader paper-lifecycle once
python -m india_trader paper-lifecycle status
```

The three foreground processes must be run separately at this stage, with a current, locally configured read-only Upstox or FYERS data account for broker-grade candles, quotes and market status. Later deployment work will provide central orchestration. `once` is safe outside market hours and does not call an AI model. The lifecycle state defaults to `trader/state/paper-lifecycle.json`; configuration is `examples/paper_lifecycle_config.json`. Use `--state`, `--config`, `--engine-state` and `--committee-state` to use other paths. Keep state and credentials local. The existing manual `broker` CLI is untouched and stores a different paper ledger; do not mix the two portfolios.

## Validation and limits

On Windows/Python 3.11.2, all **275 offline tests passed**. Syntax compilation and `git diff --check` passed. A Sunday `paper-lifecycle once` smoke check returned zero fills, zero open positions, `orders_possible: false` and the unchanged hypothetical ₹100,000 cash balance. The offline tests use synthetic broker bars and quotes and exercise paper entry, multi-stock selection, risk rejection, duplicate prevention after restart, partial buy and sell fills, one-bar participation limits, stop, trailing stop, target, time cutoff, net P&L, unverified feeds, expired decisions, closed markets, and exit independence from AI. They cannot validate real Upstox/FYERS responses, open-market latency, actual liquidity, current NSE tick sizes, actual charges/taxes or profitable performance. This stage has no real broker connector or live-money order path.
# Autonomous paper broker and charge assumptions

The autonomous worker uses `LocalPaperBroker` in `auto_paper_broker.py` in place of
the original manual `paper_broker.py` ticket, explicit approval, and fill commands.
It keeps orders, partial fills, rejections, cancellations, cash, positions, and
fills in one atomically saved local paper ledger. It has no exchange connection.

The example `NSE_CASH_INTRADAY_ILLUSTRATIVE` schedule uses published **Upstox
standard intraday** brokerage as a paper assumption: 0.1% (10 bps), capped at
₹20 per executed order. A different account or plan requires its own schedule.
The ₹75 risk fee buffer is an estimate, and a contract note is the authority
for actual charges. A gap or unexpected execution cost can exceed the buffer.

| Charge in example | Rate | Published reference |
| --- | ---: | --- |
| Intraday brokerage | 10 bps, ₹20 cap | [Upstox charges](https://upstox.com/brokerage-charges/) |
| Intraday STT buy / sell | 0 / 2.5 bps | [NSE statutory levies](https://www.nseindia.com/static/invest/first-time-investor-sebi-turnover-fees-stt-other-levies) |
| NSE cash transaction plus IPFT | 0.307 bps per side | [NSE circular FA/73061](https://nsearchives.nseindia.com/content/circulars/FA73061.pdf) |
| SEBI turnover fee | 0.01 bps per side | [Upstox charges](https://upstox.com/brokerage-charges/) |
| GST on brokerage and transaction charge | 18% | [Upstox charges](https://upstox.com/brokerage-charges/) |
| Intraday stamp duty, buy side | 0.3 bps | [Upstox charges](https://upstox.com/brokerage-charges/) |
| Intraday DP, other buy/sell | ₹0 | [Upstox charges](https://upstox.com/brokerage-charges/) |

The model rounds each component per simulated fill. Official contract-note
rounding and any account-specific levies may differ. It models the same-day
intraday exit path; a position carried into delivery needs a different schedule.

The autonomous path uses `push_notifications.collect_events` instead of the
manual `alerts.py` price-rule watcher. Push events cover simulated fills and
exits, a stop on new entries, provider changes, and provider authentication
failures. Browser push is opt-in; without a subscribed device these events
remain visible in local state but no push is delivered. `alerts.py` remains
available for manual paper reminders.

The optional saved-price file for manual alerts and budget review is
`trader/prices.json`. It contains dated INR prices, for example:

```json
{
  "as_of": "2026-10-28T09:41:00+05:30",
  "prices": {"RELIANCE.NS": 103.0},
  "detail": {"RELIANCE.NS": {"time": "2026-10-28T09:41:00+05:30", "source": "UPSTOX"}}
}
```

An undated, stale, or unofficial saved price cannot authorize an autonomous
entry. The autonomous entry worker fetches fresh broker quotes separately.

After AI4 records a `SELECT`, the separate committee worker builds one exit
plan and runs the Time Machine. `time_machine_max_stop_share` in the AI
committee example config defaults to 0.6; more stop-first paths block the
paper entry. Fewer than 20 complete prior NSE sessions, an unavailable chart,
or a failed replay also block it. The compact result and exact plan key are
saved with the decision and cached for that symbol, session and plan. The
paper worker checks the result and opening range before it sizes or submits a
simulated buy. Its independent exit checks run before any entry work.
