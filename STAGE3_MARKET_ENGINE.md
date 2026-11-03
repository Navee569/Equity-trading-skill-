# Stage 3 — Continuous NSE market engine

Working copy: `C:\Users\prave\Documents\Codex\Day-Trader-INDIA-Stage2`
Branch: `codex/stage2-provider-integration` (the same branch as Stage 2)
Original `Day-Trader-INDIA` checkout: no Stage 3 edits
Stage checkpoint: uncommitted; included in the later Stage 7 branch commit.

## What runs

`python -m india_trader market-engine run` is a foreground process. While it is running, it waits through weekends, published NSE holidays, special sessions and off-hours, and starts scanning during eligible normal cash-equity sessions. `once` performs one bounded cycle; `status` reads saved state without network access. An OS startup service and hosted deployment belong to Stage 7; the process will not start itself after a computer restart at this stage.

The broad scanner rotates through the supplied NSE EQ universe in groups of **10** on each completed five-minute slot after 09:35 IST. It reuses the scanner's complete-bar, opening-range, price and volume rules and Stage 2 source order. A Yahoo chart may create a **research candidate**, but cannot make it live verified. The detailed scanner checks up to **2** candidates per minute from a pool of at most **8**, so monitoring continues while other candidates or paper positions exist. Candidates expire after 45 minutes. A first breakout older than five minutes is not emitted as a new event.

Detailed review requires current, validated broker-sourced **one-minute and five-minute candles**, a fresh broker quote, verified normal market status, positive volume, enough rupee turnover, an in-range intraday price range and a verified bid/ask spread. It calculates VWAP, intraday range, and, when enough completed bars exist, MA20, RSI14 and ATR14. A one-minute close must still be above the five-minute opening range. Quote/bar disagreement over 2%, missing depth, stale data, data gaps, wide spreads, broker outages, and unverified exchange state block a new signal. Signals are once-only `AWAITING_AI_REVIEW` records for Stage 4; they are neither AI selections nor executable paper orders.

The detailed scanner calls `entry_timer.evaluate` on completed five-minute bars. Live checks reject both an old provider timestamp and an old last completed chart bar after the same 120-second age limit used by the data manager. A forming or still-settling bar cannot trigger. Live checks stop at the configured entry cutoff, and the market engine schedules no new signal scans after 15:10 IST. The autonomous scanner, committee, and paper lifecycle accept NSE EQ symbols only; standalone BSE research checks retain their separately labeled calendar behavior.

The JSON state at `trader/state/market-engine.json` stores the rotating cursors, candidates, explicit source and quality statuses, latest broad-scan counts and signal IDs across normal restarts. Each cycle reports universe size, attempted and usable broad charts, live-verified detailed symbols, symbols outside the current broad batch, and symbols **not proven** to have reliable live data. The last category includes both unattempted and failed symbols; it does not claim real-time coverage of the full NSE universe. The latest completed broad-scan count remains visible between five-minute slots.

On an eligible NSE trading day, the running scanner makes one pre-market attempt between 08:30 and 09:15 IST to reuse `daily_scan.scan_nse_daily` on completed official NSE CM Bhavcopy reports. Its five daily setups become a research watchlist, limited to symbols in the configured NSE EQ universe. Watchlist symbols are scanned first in the broad rotation; all other configured symbols remain in rotation. A stale or incomplete report leaves the watchlist empty. Starting the scanner after 09:15 does not backfill that day's pre-market scan. Daily setups alone cannot create a paper entry: the existing current-session broker candle and quote gates still apply. The dashboard and `/api/overview` expose the watchlist and three distinct coverage numbers: distinct securities attempted in broad scanning today, candidates with fresh broker-verified live data now, and configured securities not yet attempted today. A failed data request counts as attempted, never as live-verified.

The defaults are intentionally bounded for FYERS Standard. Its published Data API limits are [5 requests/second, 50/minute and 5,000/day](https://support.fyers.in/portal/en/kb/articles/what-are-the-fyers-api-rate-limits-for-standard-and-prime-plans). The controller spaces FYERS requests and rejects configured batch sizes whose conservative full-session estimate exceeds 4,500 data requests. This estimate leaves room for other use but cannot know requests made by another process or account. It uses the [documented FYERS bid/ask quote fields](https://github.com/FyersDev/fyers-skills/blob/master/skills/fyers-trading/references/market-data.md) and [Upstox V3 top-of-book depth](https://upstox.com/developer/api-documentation/get-full-market-quote-v3/) when available. Missing depth fails closed.

## Commands

```text
python -m india_trader scanner universe
python -m india_trader market-engine once --symbols RELIANCE,TCS
python -m india_trader market-engine run --universe trader/universe.txt
python -m india_trader market-engine status
```

`run` stays in the foreground and checks the clock every 30 seconds. It does not submit a simulated fill or broker order. It requires locally supplied read-only Upstox or FYERS data credentials for live-verified candidates. Tokens are not saved in the engine state or output. Without a broker account and fresh bid/ask depth, the controller can still count research coverage, but produces no entry-ready handoff.

The running scanner now follows its current candidate list with a read-only Upstox V3 `full` or FYERS `SymbolUpdate` WebSocket. The published quote is written to a bounded local cache and used ahead of the same provider's REST quote when its symbol, trade time, receipt time, price, bid and ask all pass freshness and depth checks. A broker market-status check and independently fetched completed one- and five-minute candles remain mandatory. The signal records whether its quote came from `WEBSOCKET` or `REST`. The socket never creates candles or orders. A disconnected, silent, malformed, or missing-depth stream is ignored and the normal REST provider chain runs; NSE delayed and Yahoo research data never qualify as a live stream.

`market-engine run` starts and stops the socket watcher with the scanner. In the Docker deployment, the persistent scanner worker owns the watcher while its 30-second child scan cycles read the shared `trader/state/market-stream-quotes.json` cache. The watcher follows at most 100 current candidates, changes subscriptions when the shortlist changes, closes outside normal sessions, and clears cached quotes on disconnect or shutdown. The cache is transient and contains no credentials. On Windows, install `requirements-market-data.txt` to enable the optional official SDKs. The Docker image includes them. Socket status and quote count appear on the dashboard.

## Validation and limits

The Stage 3 baseline passed **319 offline tests** (5 optional web checks skipped), Python syntax compilation, the dashboard production build and `git diff --check`. These include session gating, bounded rotation, multi-symbol coverage, stale candidate expiry, spread and feed failure, once-only signals after restart, FYERS pace limits and stream handoff/fallback checks. A pre-market `market-engine run --symbols RELIANCE,TCS --max-cycles 1` smoke check returned `WAIT_SESSION`, zero fetched symbols and `orders_possible: false`; the socket cache was empty after shutdown. Test temporary files were placed inside this writable working copy because the system temp folder denied rename operations.

No actual Upstox or FYERS token, live socket, or open-market session was available for the stream integration. The SDK callbacks, live latency, achievable coverage and real account rate behavior remain unvalidated. Offline tests cover subscription changes, normalized quote depth, stale/disconnected cache rejection, and REST fallback; they cannot prove an account will authorize a live socket.
