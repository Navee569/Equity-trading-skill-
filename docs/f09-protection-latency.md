# F-09 — Protective monitoring latency evidence

## Scope and limitations

The F-09 static audit found **no measured end-to-end latency**, despite the
15-second Swing/Positional monitor cadence. Sequential held-position checks,
broker requests/retries, missing depth, quote age and pending paper intents can
make actual trigger-to-fill delay much greater than the configured poll interval.

This fix adds observer-only per-position timing events in the **shared**
`india_trader/swing_protection.py` implementation (also used by Positional).
The user-facing dashboard, stop-loss/target logic, account reconciliation,
entry settings, and risk gates are not changed. No real broker orders.

**No 15-second execution SLA is claimed.** The existing Compose monitor
`--interval 15` is a target poll cadence, not a bound on reaction time.
If a cycle runs for 40 seconds, its next cycle starts after it completes.

## Data definitions (milliseconds)

- `quote_fetch_ms`: monotonic time between initiating and receiving a broker
  quote (including any synchronous provider failover).
- `quote_source_age_ms`: source quote timestamp to actual local receipt.
  This is distinct from processing duration. For synthetic replay it reflects
  only the replay clock, not true network transit.
- `receipt_to_trigger_ms`: local time from returned quote to the paper
  stop/target/journal trigger determination.
- `trigger_to_intent_ms`: local trigger detection to **new** paper SELL
  submission. Existing pending orders are not mislabeled as new intents.
- `candle_fetch_ms`: time spent obtaining/validating executable completed
  candle evidence (including failures).
- `intent_to_fill_ms`: time from a **new** SELL submission to a non-null
  *modeled paper fill*. Absent if the order is still pending.
- `trigger_to_fill_ms`: time between local trigger detection and modeled
  fill, never populated for missing/stale/insufficient evidence.
- `position_elapsed_ms`: processing elapsed for one position.
- `position_queue_wait_ms`: time the ticker waited behind earlier holdings in the sequential monitor loop; this does not include the polling gap.
- `source_event_to_fill_ms`: source-trigger quote timestamp to paper modeled fill elapsed wall time. Populated only for genuine LIVE_CLOCK observations; NULL in replay to prevent virtual timings from being presented as live.
- `cycle_total_ms`: elapsed for the entire monitor cycle, repeated on each
  position for attribution. This includes sequential held-position work
  and the optional next-session entry batch. Do not sum this field over rows.

Records also include market-quote timestamp, quote-receipt timestamp, trigger
detection time, intent creation time and modeled fill time, when applicable.
`source` is `QUOTE` or `JOURNAL`, and `clock_mode` is `LIVE_CLOCK` or
`REPLAY_CLOCK`.

Each sample's provider is Upstox/FYERS when explicitly verified. Failover is
labeled `UPSTOX_TO_FYERS` **only** if the manager supplied evidence that
Upstox failed before a FYERS quote. If attempt details are absent, the report
says `NOT_REPORTED`, rather than guessing.

## Querying p50 / p95 / p99

Run from the configured paper Compose backend volume or local test root:

```bash
python -m india_trader swing-protection latency-report --root . --days 30
python -m india_trader positional-protection latency-report --root . --days 30
python -m india_trader protection-latency --root . --days 30
```

Telemetry is stored under:
`trader/state/latency/swing.jsonl` and
`trader/state/latency/positional.jsonl`, each with bounded rotation.
Metrics are grouped by portfolio, clock mode, and observed provider-failover
class; each stage reports sample count, p50/p95/p99, and null when no event
was observed. Unfilled or error outcomes are counted separately, not recorded
as zero-latency successful fills.

The dedicated test runs quote-service delays **5, 15 and 40 seconds** using
a controllable monotonic replay clock. For those three deliberately synthetic
quote delays the nearest-rank-independent linear-interpolation percentiles are
p50=15,000ms, p95=37,500ms and p99=39,500ms. These are acceptance fixtures,
**not production latency**. Missing depth remains pending, 40-second-old
quote timestamps cannot produce a fill, and a multiple-position FYERS
failover case demonstrates that one 15-second interval can overrun.

GitHub CI saves the synthetic proof as
`f09-synthetic-latency-replay` when tests reach the replay assertion.
The artifact explicitly states `SYNTHETIC_REPLAY_ONLY` and contains no
private quotes, tokens or real-money order information.

## Release acceptance

- CI tests, replay artifact, script compilation and Compose config must pass.
- The local Google Cloud VM paper-only environment must run through a live
  market session with real Upstox/FYERS read-only inputs.
- After enough **LIVE_CLOCK** samples exist, generate a 30-day report and
  inspect portfolio/failover sample counts, p50/p95/p99, missing fills,
  quote-source age and cycle overruns. A high p95 is not acceptable merely
  because the test suite is green.
- No guarantee of timely real-money execution; all recorded fills are
  simulated and still require fresh broker evidence to execute the model.

A telemetry write failure is reported in the monitor heartbeat but **cannot
block protective checks or alter the ledger**.
