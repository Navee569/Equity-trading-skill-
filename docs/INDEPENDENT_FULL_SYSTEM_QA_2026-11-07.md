# Independent Full-System QA Audit — 07 November 2026

## Scope and release verdict

**Target:** `Navee569/Equity-trading-skill-`, paper-only application, based on
feature commit `797347b6e2c72497f1d456cb4ebab2a8199403e7`.
**Audit branch:** `audit/full-system-qa-2026-11-07`.
**Primary QA result:** **Offline software regression PASS; live deployment and
exchange performance NOT VERIFIED. NOT a production/revenue certification.**

The audit prioritised source inspection of session boundaries, all three
strategies' paper-execution interfaces, provider quotes, dynamic whole-NSE
universe and Full-only rotating data, FIFO held-position protection,
per-quote safety, replay/AI quotas, dashboard, and deployment. The repository
has 196 tracked Python files, including 96 Python test modules. The CI suite exercises
a broad part of them, but **a passing suite does not prove every branch,
unexpected input, live provider behaviour, or profitable strategy**.

### Validation evidence

- **CI run**: https://github.com/Navee569/Equity-trading-skill-/actions/runs/42392159476
- **Python**: 1,377 tests executed, **OK** (Python 3.11).
- **Frontend**: TypeScript/Vite production build **PASS** (Node 24).
- **Read-only preflight**: `python -m india_trader step11-preflight --root .` **PASS**.
- **Compile**: `python -m compileall -q india_trader` **PASS**.
- **Docker Compose static configs**: SQLite and PostgreSQL variants **PASS**.
- **Not run/verified**: actual authenticated Upstox Full 2,000-key feed,
  live subscription-acknowledgement reliability, real broker lag percentiles,
  real-market signal-miss rates, running cloud VM, browser E2E clicks,
  independent point-in-time data provenance or validated strategy profitability.

All tests above are software/offline or synthetic exchange fixtures; no
real-money order endpoint is intentionally implemented or called.

## Fixed bugs and independently checked safeguards

| ID | Severity | Finding / impact | Resolution | Regression |
|---|---|---|---|---|
| QA-01 | HIGH | Large advisory cache I/O failure could prevent an otherwise valid protected ticker's depth from reaching the exit journal | Route protective depth **before** advisory and telemetry caches; isolate optional cache failures | `test_advisory_cache_disk_failure_cannot_swallow_protective_depth` |
| QA-02 | MEDIUM | Rapid page rotation could retain pending first-quote timers from unsubscribed symbols and show impossible latency counts | Emit REVOKE for removed symbols; clear pending timers | `test_fast_pages_do_not_accumulate_ghost_pending_depth` |
| QA-03 | MEDIUM | P50/P95 samples from a prior socket/reconnect could contaminate current-session performance | Reset measured samples and pending requests on fresh CONNECTING event | Latency epoch tests |
| QA-04 | HIGH | SDK can synchronously deliver a first Full snapshot while `subscribe()` is still executing; its new key was not yet in the decoding map | Install exact new key mapping before the SDK subscription call | `test_subscribe_callback_first_quote_is_routed_not_discarded` |
| QA-05 | HIGH | A protective storage failure in the stream callback could escape without invalidating a still-CONNECTED socket | Fail closed immediately, emit `PROTECTIVE_PIPELINE_FAILED`, and disconnect | `test_protective_callback_exception_disconnects_and_rejects_old_data` |
| QA-06 | HIGH | AI committee used fixed 09:15–15:10 eligibility and expiry, wrongly rejecting independently verified NSE special sessions | Reuse the session verifier's actual continuous cash window and apply close-5m expiry; stale proof blocks special-session AI | `test_ai_special_session_runtime` |
| QA-07 | HIGH | >1,000 FIFO holdings caused stream health to fail even though the oldest 1,000 should remain pinned | Separate socket liveness from coverage degradation; keep existing protection active and flag overflow | `test_fifo_overflow_does_not_mark_socket_liveness_unhealthy` |
| QA-08 | HIGH | UI showed protected subscription count without separately showing actual fresh executable Full depth | Count fresh verified protective quotes and show warning if data is stale/missing | Dashboard backend and frontend build |
| QA-09 | MEDIUM | Corrupt/forged rotation JSON could omit `pinned`/`protected` while passing initial reader checks, breaking the dashboard API | Reject malformed bounded fields before returning snapshot | `test_malformed_full_cache_cannot_break_dashboard_reader` |
| QA-10 | COVERAGE | Receiving rotating Full ticks was being confused with completed Intraday screening | Explicitly pre-screen every received Full quote, persist unique ticker and price-hint counts, and label them **advisory only** | `test_5000_distinct_full_quote_events_are_pre_screened_not_filled` |

## Feature-by-feature QA evidence matrix

| Area | Evidence | Verdict / boundary |
|---|---|---|
| NSE EQ universe refresh and membership | `test_universe`, `test_dynamic_nse_universe_refresh`, `test_market_scanner` | Offline PASS: real master count, variable sizes, additions, removals, failed/truncated source |
| Full-only Upstox rotation | `test_full_rotation_1000_fifo_latency`, `test_market_streams`, `test_stream_integration` | Synthetic PASS: 2,000 simultaneous cap, full-universe pages; actual live ACK/timing UNVERIFIED |
| FIFO protection and partial exits | `test_full_rotation_1000_fifo_latency`, `test_paper_broker`, `test_paper_accounting` | Synthetic PASS: duplicate symbols, buy order, pending sells, first-fill FIFO, >1,000 overflow |
| Intraday ORB / confirmed strategy | `test_market_engine`, `test_market_scanner`, `test_a6_autonomous_replay`, `test_intraday_execution_safety` | Synthetic PASS; **NOT** a claim of full candle confirmation for every NSE security at once |
| Swing research and entries | `test_step3_swing_ohlc_backtest`, `test_step4_swing_source`, `test_step5_swing_daily`, `test_swing_intraday_entry` | Synthetic PASS; source authenticity / real outcomes UNVERIFIED |
| Positional / Clenow research and entries | `test_step6_positional`, `test_positional_intraday_entry`, `test_positional_market_hours` | Synthetic PASS; source authenticity / real outcomes UNVERIFIED |
| Swing + Positional independent protection | `test_step9_monitor`, `test_f02_transient_crossing`, `test_f03_monitor_readiness`, `test_r10_trailing_peak_restart` | Synthetic PASS: stops, targets, high-water, recovery, independent exit |
| Dynamic / special NSE sessions | `test_dynamic_nse_execution_sessions`, `test_ai_special_session_runtime`, `test_f07_special_session_authorization`, `test_next_market_session` | Synthetic PASS: exchange proof, stale proof rejection, cash close, independent AI |
| AI 1–4 and call quotas | `test_ai_committee`, `test_ai_api_portfolios`, `test_step9_ai_and_api` | Offline PASS with fake AI models; user account quota and real model outcomes UNVERIFIED |
| Risk, costs, partial-fill accounting | `test_risk_manager`, `test_budget_manager`, `test_paper_lifecycle`, `test_paper_accounting` | Synthetic PASS; no real profit, slippage or exchange execution guarantee |
| Broker outages, stale feeds, auth, fallback | `test_a5_failure_drills`, `test_provider_validation`, `test_market_data_manager`, `test_stream_integration` | Mocked PASS; Upstox 401/rate-limit/network behaviour live UNVERIFIED |
| API security and credentials | `test_web_dashboard`, `test_provider_credentials`, `test_step9_ai_and_api`, `test_step11_integrated_acceptance` | Offline PASS: auth and paper-only interfaces; external penetration test NOT RUN |
| Dashboard and latency UI | `test_web_dashboard`, `test_step10_dashboard`, frontend production build | Software PASS; direct mobile browser and live click-through NOT RUN |
| Docker/SQLite/Postgres/backup | `test_deployment`, `test_a7_infrastructure`, both Compose config commands | Static/synthetic PASS; real VM, DNS, resource, storage and failover tests NOT RUN |
| Notifications and push | `test_push_notifications`, `test_f08_protective_notification_delivery` | Mocked PASS; real phone push reliability UNVERIFIED |
| Independent backtest acceptance | `test_step10_backtest`, `test_step10_archive`, `test_step11_integrated_acceptance` | Replay functionality tested, but **historical acceptance explicitly DELEGATED_TO_CODEX_EXCEPTION_NOT_PASSED** |

## Unresolved release blockers (not a claim of a code bug fixed)

1. **Real market throughput:** Test the actual full NSE list with one Upstox V3
   Full-only connection, measuring subscribe/unsubscribe changes, first/depth
   quote p50/p95/p99, application RAM/CPU, drops, stale symbols, reconnect
   behaviour, provider rate limits and end-of-day shutdown. Upstox docs specify
   2,000 Full instruments in individual mode; they do not guarantee instant
   whole-page subscription readiness.
2. **Intraday complete strategy coverage:** Every *received* Full tick gets
   a cheap price pre-screen. Actual ORB/momentum triggers still require
   broker-completed candles and risk checks; the existing detailed/broad
   fetch budgets bound how many can be verified per minute. It is **incorrect**
   to claim all NSE stocks received complete ORB validation simultaneously.
   Missed opportunities during unsubscribed windows must be measured.
3. **Position protection:** A pinned Full symbol stays requested, but no
   guaranteed tick delivery or stop-fill exists. The UI now distinguishes
   subscribed from **fresh verified depth**. When held names exceed 1,000,
   newer names rotate without continuous protection by explicit user policy.
4. **Historical provenance and profitability:** The repository's own Step 11
   preflight still labels Step 10 as delegated and not passed. Independent
   point-in-time histories, corporate-action adjustment and out-of-sample
   trading outcomes must be certified before investment decisions.
5. **Deployment:** Docker Compose syntax is tested, but the actual Linux VM,
   health endpoints under active exchange traffic, persisted secrets and
   backups, disk-full behaviour, volume ownership and browser usage must
   undergo a real deployment test before unattended operation.
6. **FYERS:** No FYERS account is needed for this Upstox-only implementation.
   Existing provider-fallback unit tests use simulated credentials only.

## Controls

- Keep `main` frozen; test this independent audit branch before merging.
- Keep **PAPER_ONLY** state and never commit personal credentials.
- No automatic merge, deployment, or real-money broker order was performed.
- Do not hide degraded conditions; display missing observations as unavailable.
- Real data and position-loss scenarios can occur even with a green offline CI.

Official Upstox reference:
https://upstox.com/developer/api-documentation/v3/get-market-data-feed/
