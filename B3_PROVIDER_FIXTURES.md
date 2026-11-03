# B3 — Redacted provider response fixtures

```text
.venv\Scripts\python -m india_trader provider-fixtures record
.venv\Scripts\python -m india_trader provider-fixtures verify --session YYYY-MM-DD
```

The recorder requests one completed NSE session for `RELIANCE.NS` by default.
Use `--symbol TCS` and `--session YYYY-MM-DD` to select another equity and
completed normal session. It calls the existing read-only Upstox and FYERS
quote, one-minute and five-minute candle adapters, plus the unofficial Yahoo
five-minute chart adapter. A provider without configured data credentials is
reported as `NOT_RUN`.

Successful responses are reduced to an allowlist of public market-data fields.
Unknown fields, response headers, request URLs, account data and credential
fields are discarded. The recorder refuses oversized responses and scans the
serialized fixture for the locally configured token values before writing.
It saves only after the production adapter accepts the response and an offline
replay passes. Files are written atomically under the ignored local directory:

```text
trader/state/provider-fixtures/YYYY-MM-DD/SYMBOL_NS/
```

`verify` reads those files and replays the response bodies through the same
adapters with dummy credentials and intercepted network calls. It needs no
Upstox or FYERS token and makes no provider request. The files can support
later offline regression tests after a separate review of their contents.
They are not committed automatically. The recorder never starts paper
trading, a scanner, or an order operation.
