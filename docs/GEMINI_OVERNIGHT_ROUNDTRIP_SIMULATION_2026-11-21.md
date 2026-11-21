# Gemini Swing and Positional round-trip simulation — 21 November 2026

**PASS: six isolated synthetic scenarios completed scanning → staging → paper BUY → monitoring → paper SELL → accounting.**

This is a deterministic offline code simulation on native Windows. All prices,
quotes, Nifty 500 membership, eligibility audits, calendars and exchange-event
responses are explicitly synthetic fixtures. No broker or NSE responses were
retrieved or certified. It does not establish live readiness, actual performance,
profitability, authentic historical coverage or account-specific fee certification.

## Environment and isolation

- Checkout: `C:\Users\prave\Documents\Equity-Trading-Integrated`.
- Branch: `codex/gemini-integrated-all-features`.
- Starting HEAD: `04ff776392708e7a692ee9bad571cc289d1564a2`; initially clean.
- Windows Python: `C:\Users\prave\AppData\Local\Programs\Python\Python311\python.exe`.
- Each scenario initializes its own ₹200,000 PAPER_ONLY account under the results
  directory. Production accounts, Docker volumes and VM were not accessed.
- Existing local paper ledgers, where present, were hashed before and after and
  remained unchanged. No credentials or live order API are used.
- External input boundaries are replaced; the actual strategy scanners, eligibility
  loader, staging, risk sizing, local paper broker, monitor, EOD queue, ledger and
  accounting implementations run without overriding their decisions.
- Network entry points are blocked in the fixture runner. All results are labelled
  `SYNTHETIC_OFFLINE_FIXTURE_NOT_REAL_BROKER_OR_EXCHANGE_EVIDENCE`.

## Scenarios and results

Each scenario scanned 500 synthetic names. Swing selected one qualifying name;
Positional selected four. Each independently tested partial BUY fills, permitted
entry windows, idempotent staging and restart safety. All 15 position round trips
closed completely, with balanced ledgers and version-specific SELL provenance.
Positive and negative P&L below are fixture arithmetic, not investment results.

| Strategy | Scenario | Positions bought and closed | BUY / SELL fill events | Synthetic net P&L ₹ | Modelled fees ₹ | Result |
|---|---|---:|---:|---:|---:|---|
| swing | eod | 1 | 2 / 1 | -3,500.76 | 154.30 | PASS |
| swing | emergency | 1 | 2 / 1 | -5,596.97 | 152.11 | PASS |
| swing | profit | 1 | 2 / 1 | 5,084.03 | 163.19 | PASS |
| positional | eod | 4 | 5 / 4 | -34,752.89 | 601.39 | PASS |
| positional | intraday_dip_then_eod | 4 | 5 / 4 | -34,752.89 | 601.39 | PASS |
| positional | profit | 4 | 5 / 4 | 37,865.26 | 676.80 | PASS |

- Swing EOD: a completed close breaches its ATR trail, queues an exit and fills in
  the next permitted session. The profitable case first raises the trail and then
  exits after a completed-close retracement.
- Swing emergency: a stale quote cannot produce a fill; a subsequent usable
  quote through the catastrophe stop produces the protective paper SELL.
- Positional EOD: a completed close below its structural stop queues the SELL,
  which fills in the following verified 10:00–11:00 session window.
- Positional intraday dip: the dip alone correctly produces no immediate SELL.
  A later qualifying EOD close authorizes the next-session structural exit.
  This profile deliberately uses completed-EOD structural exits.
- Positional profitable exit: a favourable fixture price and explicit synthetic
  index removal trigger the membership exit. This is not a fixed profit target
  or a claim that a real constituent was removed.
- The initial month-end is Friday 30 October; entries occur Monday 2 November
  2026. Worker cycles refresh marks before additional positions can fill; the
  exposure gate is never waived to complete a batch.

## Bugs found and repaired

1. **Positional Monday/holiday evidence lookup:** entry processing requested the
   previous calendar date, which could be Sunday or an exchange holiday. It now
   uses the existing verified previous-completed-session resolver for both index
   history and the dated eligibility audit. Retry sessions request the latest
   completed session, rather than reusing the original month-end audit.
2. **Positional price precision:** rounded executable prices could be rejected
   against the equivalent unrounded sub-paisa maximum. Both ceilings now use the
   broker's existing INR paise precision. Percentage caps and risk policies are
   unchanged; the LTP cap and immutable-slippage checks still reject invalid buys.
3. **Gemini monitor telemetry:** valid versioned-monitor outcomes were absent
   from the bounded persistence whitelist. They are now accepted while arbitrary
   outcomes remain rejected and private/price fields remain stripped. All six
   scenarios persist readable replay telemetry with zero invalid rows.

Ten focused regression tests cover trading-session selection, paise boundaries,
unchanged slippage limits, persistent telemetry, fill rollups and unknown-outcome
rejection. Existing full-suite coverage exercises legacy policies as well.

## Reproduce on Windows

Run from the checkout above in PowerShell:

```powershell
& 'C:\Users\prave\AppData\Local\Programs\Python\Python311\python.exe' -u tests/simulate_gemini_overnight_roundtrip.py
& 'C:\Users\prave\AppData\Local\Programs\Python\Python311\python.exe' -m unittest tests.test_gemini_protection_latency tests.test_positional_previous_completed_session tests.test_positional_currency_limit -v
& 'C:\Users\prave\AppData\Local\Programs\Python\Python311\python.exe' -m unittest discover -s tests -v
& 'C:\Users\prave\AppData\Local\Programs\Python\Python311\python.exe' -m compileall -q india_trader
& 'C:\Users\prave\AppData\Local\Programs\Python\Python311\python.exe' -m india_trader protection-latency --help
& 'C:\Users\prave\AppData\Local\Programs\Python\Python311\python.exe' -m india_trader overnight-paper --help
git diff --check
```

- Six-scenario runner: PASS, exit 0.
- Focused regression tests: 10 run, 0 failures.
- Compilation, both CLI help smoke checks and whitespace check: PASS.
- Actual `overnight-paper overview` CLI output for both profitable cases matches
  their ledger cash, net P&L, zero reservations and zero holdings: PASS.
- Full-suite final result: 1,839 tests in 447.494 seconds, 0 failures/errors, 20 skips.
- Skips retain the suite's Windows limitations: symlink creation requires an
  unavailable privilege; optional local async web checks run on Linux CI. See the
  preserved transcript for each exact skipped test and reason.
- VS Code Problems integration was unavailable in this host; Python compilation
  and executed tests provide the local code checks.

## Saved evidence and limits

The complete final run is in
`trader/simulations/gemini-roundtrip-20261121T163347/` (ignored local data).
`results.json` links each isolated account. Every case saves compressed source
fixtures, scan and staging output, each monitor step, original paper ledger and
journal, `accounting.json`, `latency-report.json`, and `summary.json`.
The final Windows test transcript is
`trader/gemini_roundtrip_final_windows_tests.log`; the reproducible simulation
transcript is `trader/gemini_roundtrip_reproducible_windows.log`.

The source runner is committed; generated synthetic accounts remain local.
No production deployment was performed by this simulation task. Genuine feed
latency, actual stock-level evidence gaps, original account migrations, real
special sessions, completed positional months and real broker contract notes
remain independent checks; these fixtures do not clear them or force trades.
