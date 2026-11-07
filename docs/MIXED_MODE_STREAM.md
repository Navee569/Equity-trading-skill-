# NSE 2,000-stock LTPC / selective full-mode streaming

## Architecture (paper only)

One dedicated `market_stream` container owns the Upstox V3 WebSocket.
The application watches **up to 2,000 distinct NSE_EQ instruments in total**
across LTPC and full modes. The initial V3 subscription is LTPC. Held stocks,
pending protective SELLs, staged overnight BUYs, and verified intraday
candidates are promoted to full mode, capped at 100 priority stocks.

The selected list is recalculated on each bridge sync. `change_mode` upgrades
and downgrades already-subscribed instruments without a reconnect when the
universe stays unchanged. A refreshed instrument master or token rotation
requires a clean reconnect. The scanner retains its completed-candle / risk
gates; LTPC snapshots can only prioritize some of its rotating broad batches.

**No real-money orders are sent or supported.** LTPC lacks bid/ask depth and
never authorizes paper fills. Detailed full depth is still validated against
fresh broker status, executable bid/ask, completed candles, and the existing
paper-accounting safeguards.

### Limits

- Upstox V3 mixed-mode limit: **2,000 distinct instrument keys** per connection.
- At most **100 keys in full mode** in this app (the existing detailed cache).
- For 2,000 total symbols with 100 full: **1,900 LTPC + 100 full**.
- The selected 2,000 may be a subset of a larger exchange universe. Priority
  symbols are placed first; the remaining keys preserve deterministic NSE
  master order. Excluded symbols are **not** described as live-covered.
- There is only one Upstox socket owner in Docker. FYERS fallback preserves
  the **small priority full-depth subset only** and is NOT a substitute for
  full-universe LTPC streaming.

Official Upstox API references:
https://upstox.com/developer/api-documentation/v3/get-market-data-feed/
https://upstox.com/developer/api-documentation/streamer-function/

### Prerequisites

Generate the official NSE EQ master with ISINs into the shared trader volume:

```sh
python -m india_trader universe --out trader/universe.txt
```

The file must be generated from the official NSE EQ securities CSV and use
`TICKER.NS|Company name|INXXXXXXXXXX` rows. If it is absent, the code
preserves the legacy <=100-symbol full-only mode for standalone use.
In Docker, the separate LTPC health endpoint indicates degraded coverage
rather than claiming a 2,000-symbol stream.

Provide a valid read-only Upstox market-data credential through the existing
credential settings or secret store. Do not put it in Git or test fixtures.

### Docker

```sh
docker compose -f compose.yaml config -q
docker compose up -d --build session_runtime market_stream scanner
docker compose logs -f market_stream
docker compose exec market_stream python -m india_trader.market_stream_bridge status
```

The scanner worker no longer opens a competing WebSocket. The dedicated
service refreshes subscription priorities every 2 seconds during a verified
continuous NSE cash session (normal or independently verified special session).

### Files and safety boundary

- `trader/state/market-ltpc-universe.json`: advisory latest LTPC data for
  up to 2,000 instruments, source timestamps and previous closes. Not orders.
- `trader/state/market-stream-quotes.json`: the unchanged bounded
  executable-candidate cache for up to 100 full-depth instruments.
- Existing market-data provider validation still gates every paper action.
- Session watcher failure, invalid instrument master, quote staleness,
  SDK mode-change failure, or account/portfolio error cannot generate a
  synthetic paper fill.

### Validation

The deterministic offline unit suite checks 2,000-key budgeting, priority
preservation, LTPC-only parse, dynamic full promotion/demotion, socket failure
and FYERS subset fallback, stale data rejection, and session-gated operation.
GitHub Actions can confirm code integration without tokens. Actual exchange
stream capacity, throughput, Upstox quote rates, API subscription acknowledgments,
provider reconnect reliability, fill latency, and cloud resource usage require
a **separate read-only live market session** and should not be claimed based
on synthetic tests or a green CI build.

This project is paper trading only; no SDK order endpoint is called.
