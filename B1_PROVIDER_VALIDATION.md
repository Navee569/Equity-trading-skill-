# B1 — Read-only provider validation

Run from this working copy after saving a market-data token in the local dashboard:

```text
.venv\Scripts\python -m india_trader validate-providers
.venv\Scripts\python -m india_trader validate-providers --socket
```

The command uses `RELIANCE.NS` and the latest completed normal NSE session by
default. `--symbol TCS`, `--session YYYY-MM-DD`, and `--json` are available.
The optional socket probe lasts at most 10 seconds by default (`--socket-timeout`
accepts 2–30 seconds). It opens a market-data socket only. It does not start a
paper session, run the scanner, or place an order.

Each Upstox and FYERS check reports `PASS`, `FAIL`, or `NOT_RUN`, with its method.
`PASS` for a dated quote after market close does not mean that it is a fresh
entry quote. The candle checks require every normal-session one-minute or
five-minute slot, positive volume, valid OHLC, and contiguous offset-aware IST
timestamps. Closing-auction bars are excluded from these conservative
09:15–15:15 checks. The WebSocket connection check proves a short connection,
not a fresh tick. Stale-tick and HTTP 429 cooldown checks are offline drills
against the production parser and health code; the command never creates a real
rate-limit event on purpose. A token with no exact expiry time reports
`NOT_RUN` for expiry metadata even if live data requests succeed.

The command does not print or save tokens or raw provider responses. FYERS
checks remain `NOT_RUN` until a non-trading FYERS App ID and data access token
are saved locally. Provider cross-checking and redacted fixture recording are
subsequent Part B items.
