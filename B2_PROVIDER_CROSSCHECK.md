# B2 — Five-minute provider cross-check

```text
.venv\Scripts\python -m india_trader provider-cross-check
.venv\Scripts\python -m india_trader provider-cross-check --symbol TCS --session YYYY-MM-DD --json
```

This read-only diagnostic requests the same NSE cash-equity symbol and completed
normal session from the existing Upstox, FYERS, and unofficial Yahoo adapters.
It compares 72 completed five-minute bars from 09:15 through 15:10 IST. Each
source must have contiguous timestamps, valid OHLC, and positive volume before
its bars enter a pairwise comparison. The sources remain separate; no combined
price series or preferred trade source is produced.

Every available pair reports timestamp coverage, largest percent difference in
each OHLC field, the first bar with the largest difference, total-session
volume difference, and largest single-bar volume difference. Percent difference
uses the larger of the two positive values as denominator, so the result does
not depend on which provider is listed first. Defaults flag a pair when any
OHLC value differs by more than 0.5%, total volume differs by more than 10%,
or one bar's volume differs by more than 50%. These are diagnostic thresholds,
not exchange standards or trading permissions. Override them with
`--price-limit-pct`, `--volume-limit-pct`, and `--bar-volume-limit-pct`.

`PASS` means both complete feeds agree within those limits; it does not prove
either feed is exchange-verified. `FAIL` means a source is incomplete or a pair
diverges. `NOT_RUN` means a required provider is unavailable. FYERS comparisons
stay `NOT_RUN` until its non-trading market-data credentials are configured.
The Yahoo adapter supports five-minute history only up to about one month in
this command. No credential or raw provider response is printed or saved.

The command does not start a scanner, a paper session, or an order. A failed
comparison should be investigated before relying on a five-minute setup; it
does not automatically declare one provider correct.
