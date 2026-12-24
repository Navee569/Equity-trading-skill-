# Six legacy lifecycle test failures — explicit fixture mode

## Correction

The six failures recorded for 2fac22548c0966d68db2ac17d2c3fde27cf83804 were test
setup defects. Those scenarios provide mocked committee decisions and committee
replay results, while the example application configuration intentionally defaults
to ai_debate_enabled=false. That default selects the independent direct-replay
path, for which these particular fixtures do not provide historical data.

The fixtures now select ai_debate_enabled=true explicitly:

- A2 runtime trace: original scanner/committee/risk/broker lifecycle calls.
- A5 drills: duplicate decision idempotency and partial-fill restart, with the
  same explicit mode retained on restart.
- A6 chronological synthetic replay: committee-generated historical replay is
  consumed consistently for both entry sessions and the no-entry session.
- Portfolio fixtures: create the intended committee-reviewed paper positions,
  then exercise closed-history archival and open-position reset refusal/rollback.

All original assertions remain, including accounting reconciliation, duplicate
fill prevention, timestamp cutoffs, and refusal to reset an open position.
No assertion was removed or relaxed. Production source, examples, risk rules,
strategy settings and paper data are unchanged. Existing tests of the default
AI-disabled direct path remain in the regression run.

## Windows validation

Checkout: C:\Users\prave\Documents\Equity-Trading-Integrated
Branch: codex/gemini-integrated-all-features
Starting HEAD: 2fac22548c0966d68db2ac17d2c3fde27cf83804
Interpreter: C:\Users\prave\AppData\Local\Programs\Python\Python311\python.exe

Focused command:

```powershell
& 'C:\Users\prave\AppData\Local\Programs\Python\Python311\python.exe' -m pytest -q tests/test_a2_runtime_trace.py tests/test_a5_failure_drills.py tests/test_a6_autonomous_replay.py tests/test_ai_api_portfolios.py tests/test_paper_lifecycle.py
```

Result: 62 passed, 1 skipped, 41 subtests passed in 11.26 seconds. The skip is
Windows symlink privilege. Pytest also reports an existing warning because the
imported test_directory helper returns a TemporaryDirectory object.

Additional checks: compileall for india_trader/tests, paper-lifecycle CLI help,
Compose configuration validation, and Git whitespace validation passed.

Full unittest and pytest results are recorded below once complete. Logs are
retained in ignored trader/simulations/test-fixture-repair-20261224/.

## Deployment approach and preserved evidence

Only test fixtures and this report change. Deploy the committed repository to
the VM, verify the production application/configuration trees are identical to
the previous release, and leave all healthy trading containers running.
Run any Linux fixture verification in a disposable, network-disabled container
with no production volumes or credentials. Test fixtures cannot mutate the
real paper accounts or authorize actual broker orders.

A private VM checkpoint of all three account ledgers and current strategy
settings was captured at /home/navinaveen569/release-test-fixtures-20261224-082721/.
All 19 production containers were running and all defined health checks were
healthy before this deployment. Verify container IDs, financial reconciliation,
order/trade history, settings and staged batches after updating the source.
Do not restore the checkpoint automatically: normal worker activity continues.

The four original-data adjustment-evidence gaps remain OPEN. This fixture repair
cannot provide missing NSE/Upstox valuation records or certify performance.

## Isolated Linux candidate check

Before committing, the four changed test files were overlaid onto a tracked
archive of the baseline source and executed on the VM using the existing runtime
image. The disposable container had --network none, no production volume mounts,
and a temporary /tmp/validated working copy. No service was stopped or replaced.

Command inside the disposable container:

```bash
python -m unittest tests.test_a2_runtime_trace tests.test_a5_failure_drills tests.test_a6_autonomous_replay tests.test_ai_api_portfolios tests.test_paper_lifecycle -v
```

Result: 62 tests, OK, no skips, 4.174 seconds. This independently includes the
six repaired cases and the default AI-disabled/direct-path lifecycle checks.
The original assertions exercise synthetic fixtures, not investment performance.
Private log: release-test-fixtures-20261224-082721/linux-candidate-tests.log.

## Full regression — final results

```powershell
& 'C:\Users\prave\AppData\Local\Programs\Python\Python311\python.exe' -m unittest discover -s tests -v
& 'C:\Users\prave\AppData\Local\Programs\Python\Python311\python.exe' -m pytest tests -q
```

- unittest: 2,100 tests, OK, 21 skipped, 282.851 seconds; no failures/errors.
- pytest: 2,305 passed, 23 skipped, 501 subtests passed, 296.54 seconds;
  no failures. All six formerly failing cases now pass in the full suite.
- Three existing pytest warnings remain: Starlette/httpx deprecation, the
  imported test_directory helper's non-None return, and runpy's pre-imported
  vendor.clenow.paper_trade module. They are disclosed, not test failures.
- Existing environment/opt-in skips remain explicit; passing synthetic tests
  does not certify original account adjustment evidence or market performance.

Verdict: PASS for the six fixture corrections and collected regression checks.
The Windows and isolated Linux checks used the unchanged application defaults;
only the fixtures intentionally requesting committee review override that mode.
