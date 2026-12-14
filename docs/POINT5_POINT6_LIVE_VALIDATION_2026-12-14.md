# Points 5 and 6: live Windows/VM validation — 14 December 2026

## Scope and identity

The requested live checks concern overnight worker continuity (point 5) and held-stock market-data availability (point 6). The deployed paper workers were observed on equity-trading-server; native regression tests ran on Windows in C:\Users\prave\Documents\Equity-Trading-Integrated, branch codex/gemini-integrated-all-features, starting HEAD e3cc8f998d136fe7320e18f88ca7f4760b17e472.

All accounts remained PAPER_ONLY. This audit did not submit orders, force stop breaches, change strategy rules, reset accounts, recreate containers or delete volumes.

## Genuine live evidence

Full Docker worker logs were retained from 09:15 IST through 14:17 IST:

| Check | Swing | Positional |
|---|---|---|
| Cycles | 1,210 | 1,210 |
| First completion | 09:15:03.980 | 09:15:05.216 |
| Last completion | 14:17:19.177 | 14:17:20.379 |
| Maximum completion gap | 20.230 seconds | 25.047 seconds |
| Worker failure records | 0 | 0 |
| MONITOR_OK cycles | 1,203 | 755 |
| MONITOR_DEGRADED cycles | 7 | 455 |
| Protective fill cycles | 0 | 0 |

Both workers continued checking holdings while quote failures were reported. Four Swing positions and five Positional positions were present, comprising eight distinct stocks. The new SANSERA Swing holding was included in monitoring.

At 14:16:38–14:16:43 IST every distinct holding passed real Upstox completed one-minute candle and fresh quote checks: ANANDRATHI, GLAND, KALYANKJIL, MOTILALOFS, PTCIL, PVRINOX, SAILIFE and SANSERA. The last completed candles started at 14:15, ended at 14:16, and had positive volume. All quotes were supplied by Upstox WebSocket, with validated ages between approximately 1.5 and 20.5 seconds.

Both accounts reconciled BALANCED. Comparing two snapshots across an ordinary live worker cycle showed unchanged cash, position quantities/stops, orders and journal events. At 14:18:41 both monitors reported READY. Swing cash was INR 64,008.58; Positional cash was INR 47,817.81.

These are finite observations, not certification of an entire future session. No natural protective SELL occurred during the audited interval. Its actual trigger-to-fill latency is therefore not proven by today's live evidence; existing isolated stop, partial-fill and restart tests provide software validation only.

## Point 6 blocker: source-reported stale last trades

PTCIL had 393 DATA_UNAVAILABLE alerts in the retained full-session logs. Other intermittent alerts were also preserved, rather than treating every cycle as successful.

At 14:13:43, independently fetched REST and the subscribed WebSocket cache both reported PTCIL's last trade at 14:12:53. The stream was CONNECTED, its overall cache timestamp was fresh, and another held stock had a recent quote.

At 14:19:31 and 14:19:52, Upstox's response timestamp advanced and total buy/sell quantities changed, while PTCIL's last-trade timestamp and traded volume (22,979) were unchanged. This demonstrates continuing broker response/book updates with an older last trade; it does not demonstrate a disconnected transport. It also does not independently establish exchange-wide absence of trades.

The configured 30-second last-trade freshness gate was retained. Replacing the last-trade time with request receipt time, accepting delayed public feeds or relaxing that rule would misrepresent the evidence. A new trade can restore readiness, as observed at 14:16 and 14:18, but uninterrupted future freshness cannot be guaranteed by these code fixes.

## Pending source fixes and regressions

The integrated pending patch preserves prior fixes for:
- bounded acquisition-only ledger lock retries, worker survival after failures, durable sanitized diagnostics and isolated entry-processing failures;
- immediate rejection of sources incapable of supplying executable fresh quotes, without spending protective-monitor time on public fallbacks;
- Four-Stock completed-session catch-up outside the account transaction, with ledger-change detection;
- immutable eligibility/circuit generations for changed membership, dated raw NSE surveillance caches and bounded transient-download retries;
- archived authentic split/bonus evidence, with original source hashes and all existing adjustment gates preserved.

Windows focused validation exposed and corrected a historical recovery compatibility defect: reading an older audit must not require today's membership. Live audit generation still supplies verified members explicitly; recovery overlays remain tied to the original audit and membership generation.

Five committed regression cases cover lock acquisition retry, no transaction replay, immediate non-contention failures, durable sanitized degraded heartbeats with preserved exit timestamps, and safe structured quote diagnostics.

The prior isolated session suites passed 21 and 25 cases respectively, including missing/stale quotes, stop/partial-fill/restart behavior, entry failure isolation and market-clock boundaries. Those simulations are explicitly not fresh market evidence.

## Windows validation

Interpreter: C:/Users/prave/AppData/Local/Programs/Python/Python311/python.exe

Focused command:

    python -m unittest tests.test_market_data_manager tests.test_nse_source_evidence_recovery tests.test_positional_eligibility_credentials tests.test_positional_nse_surveillance tests.test_sector_evidence_recovery tests.test_overnight_buy_sell_audit tests.test_swing_market_hours tests.test_step9_overnight_automation -v

Result: 183 tests run, OK, one skipped because Windows symlink privilege was unavailable.

New regression command:

    python -m unittest tests.test_monitor_recovery_regression -v

Result: 5 tests run, OK.

Full repository command:

    python -m unittest discover -s tests -v

Result: 1,931 tests run in 611.399 seconds, OK (20 skipped); exit code 0. Nineteen skips require symlink privileges unavailable on this Windows account; one optional route test requires the Linux async runtime. These skips are not passing checks.

Compilation:

    python -m compileall -q india_trader

Result: passed; exit code 0.

CLI help smoke checks passed for python -m india_trader swing-protection --help and python -m india_trader.positional_eligibility_auto --help. The initial attempt to invoke positional-eligibility-auto as a top-level subcommand was invalid; the documented standalone module was then checked successfully.

Logs and genuine source snapshots are retained locally under trader/simulations/live-validation-20261214/point5-point6-live-20261214 and on the VM under /home/navinaveen569/point5-point6-live-20261214. They are evidence files, excluded from the source commit.

## Strict status

- Point 5 worker continuity and software recovery: PASS for the checked cases and live interval.
- Point 5 natural live protective SELL/fill and full market-close observation: NOT OBSERVED in this interval.
- Point 6 fresh held-data collection: passed for all eight holdings at the recorded sample; overall PARTIAL because source-reported last trades intermittently exceed the configured freshness limit.
- Historical/adjustment gaps and unrelated Intraday entry errors are not certified by these point 5–6 checks.
