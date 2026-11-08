# Windows off-session NSE universe and protective-monitor status

Updated 2026-11-08. Scope: Windows launcher, Full-mode read-only worker heartbeat and UI status reporting only. No trading strategy, market-data validation, order routing, risk gate, paper ledger or execution engine changed.

## Root cause

The existing `START_EQUITY_TRADING_SKILL.bat` launched the generic scanner, paper, overnight and dashboard processes, but omitted these separate services already configured in Docker:

1. `session-runtime run --interval 15` — exchange-session evidence watcher.
2. `india_trader.nse_universe_refresh run --interval 3600` — dynamic official NSE EQ master refresh; runs regardless of market hours.
3. `india_trader.full_rotation_bridge run --dwell 30` — Upstox V3 Full-mode rotation; only subscribes during a verified session, and now publishes an idle heartbeat every 30 seconds when closed.
4. `swing-protection run --interval 15` — independent Swing protective paper monitor.
5. `positional-protection run --interval 15` — independent Positional protective paper monitor.

The launcher now starts these services in their own minimized Windows command windows. It preserves the original duplicate-stack port check, preflight, database checks, paper-only limits and existing worker commands.

## Expected dashboard behavior

| Scenario | Official universe | Full rotation | Measured quotes | Protection |
| --- | --- | --- | --- | --- |
| Closed, workers started, official download succeeded | CURRENT, real NSE count and source timestamp | MARKET_CLOSED, current heartbeat, no active Full slots | NO_LIVE_MEASUREMENTS_OFF_SESSION, no manufactured milliseconds | Monitor may report READY_OFF_SESSION; no-position accounts need no risk alert |
| Closed, NSE download fails | FETCH_FAILED (or last verified historical count) | MARKET_CLOSED if process alive | No live measurements | Separate heartbeat is still observable |
| Full rotation process stopped or stale | No implied change to official NSE source | WORKER_HEARTBEAT_MISSING / degraded CLI health | Missing or stale | Do not infer worker healthy from market closure |
| Verified NSE continuous session, valid Upstox token | Latest official source still visible | Actual subscribed page, protected and observed counts | Only measured Full-mode latency | Independent stop-monitor evidence; no guarantees of fills |

The current NSE count can remain unavailable if the official site blocks access; failures are reported, not replaced with guessed numbers. Some worker status remains unavailable if a process fails to start or its heartbeat cannot be written.

## Windows update procedure

1. Close old minimized `Equity - ...` service windows. Launching again while the dashboard still holds port 8765 intentionally does not start duplicate workers.
2. Update the checked-out Git feature branch, then run `START_EQUITY_TRADING_SKILL.bat` **inside the repository**. The checkout should already be at the tested commit.
3. Off-hours, verify `trader/state/nse-universe-refresh.json`, `trader/state/market-full-rotation.json`, `trader/state/overnight/swing` and `trader/state/overnight/positional` status paths, or run these read-only diagnostics from the repository root:
   - `.\.venv\Scripts\python.exe -m india_trader.nse_universe_refresh status`
   - `.\.venv\Scripts\python.exe -m india_trader.full_rotation_bridge status`
   - `.\.venv\Scripts\python.exe -m india_trader swing-protection health`
   - `.\.venv\Scripts\python.exe -m india_trader positional-protection health`
   - `.\.venv\Scripts\python.exe -m india_trader session-runtime health`
4. Check that the dashboard refreshes after restart. When the market is closed, do not expect new Full quotes or measured latency.
5. During a verified market session with valid broker access, observe actual nonzero quote counts; only this can establish live subscription behavior.

## Validation limits

The new tests exercise the Windows launcher service list, synthetic official-master refreshes while NSE is closed, outage/stale-source preservation, a throttled idle heartbeat, honest CLI health when no heartbeat exists, and the dashboard's missing-worker warnings. Full Linux/Windows/Chromium CI also runs. These tests cannot prove authenticated 2,000-instrument Upstox streaming, live Windows task process behavior, future NSE special-market notices, real brokerage fills or slippage.

**Paper only.** Broker quote/read-only transport is not a real order submission mechanism.
