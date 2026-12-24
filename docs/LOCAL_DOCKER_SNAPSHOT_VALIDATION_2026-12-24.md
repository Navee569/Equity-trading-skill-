# Local Docker validation and concurrent dashboard snapshots

## Finding and correction

The extended authenticated browser checks reproduced an intermittent overnight
account disappearing from the dashboard while a normal protection cycle held
its exclusive ledger lock. The underlying error was LifecycleError: another
paper lifecycle cycle holds the state lock. This is a display/read conflict,
not evidence that the financial ledger was lost or that a past BUY was missed.

Overnight views now read and validate one atomically committed JSON document.
The generic lifecycle validator is reused on that captured document, eliminating
the previous two-read opportunity to combine different ledger generations.
Readers do not claim the protection writer's exclusive transaction lock.

The snapshot reader bounds source size, rejects symlinks/non-regular files and
invalid UTF-8/JSON, and never substitutes an older cached document for a damaged
ledger. Native Windows readers share file access appropriately; ledger writes
also retry only bounded Windows sharing errors before preserving the previous
committed ledger and reporting failure. Corruption, changed policy pins,
account-identity violations, stale marks and reconciliation failures remain
errors. Writer exclusivity and existing trade/risk rules remain unchanged.

Regression cases cover both accounts under held writer locks, immutable policy
rejection, corrupt state without fallback, replacement during validation, native
Windows replacement semantics, invalid/oversized source data, symlinks, stale
mark suppression, and transient/persistent Windows sharing failures.

## Local environment and data handling

Base source: af6d562463c8c20ade641c51738fea961b987cca on
codex/gemini-integrated-all-features. Docker runs on the actual Windows PC,
using Docker Desktop's Linux/WSL 2 engine. VM data was copied for private local
validation; the VM was not substituted for the local container tests.

Fresh builds initially selected five newer dependency versions because runtime
requirements contain version ranges. The local validation layer pins boto3,
botocore, s3transfer, psycopg and psycopg-binary to the VM's installed versions.
All 60 runtime Python package versions then matched the VM. This dependency
selection drift is a reproducibility finding, not a demonstrated trading bug.

The test image adds pytest 9.2.0 and PyYAML 6.0.3 only. Its first run exposed a
missing PyYAML test dependency; the dependency was installed and full suites
were rerun. Production runtime requirements were not modified for a test-only
library. The frontend build and its two component tests passed.

The isolated Compose project uses separate trader/codex volumes, a loopback-only
frontend and a private read-only market-data secret supplied by the user.
Original VM credentials, login identity, operations queues and subscriptions
were not copied. Original paper documents and research evidence were verified
against per-file hashes before loading the local copy. No account was reset,
split retrospectively, backfilled with invented fills, or forcibly traded.

## Checks performed

- Full Linux-container pytest and unittest suites on the Windows PC.
- Native Windows checks for sharing/replace behavior and Windows-only tests.
- Genuine Upstox NSE market status, fresh quotes and completed one-/five-minute bars.
- Current official index coverage and fresh protection depth for copied holdings.
- Live swing/positional monitoring, existing-policy isolation and reconciliation.
- Actual restart persistence and a short local-only stream interruption; protection
  continued through authenticated REST quotes and the stream was restored.
- Authenticated desktop/mobile navigation, account totals, live updates,
  invalid-login rejection and dashboard locking.
- All seven strategy choices and enable/disable form controls as unsaved drafts;
  backend mutation semantics are exercised separately against test fixtures.
- Original VM service health remained independent of local testing.

Focused Windows regression before the final full reruns: 145 passed, 1 skipped,
43 subtests passed. The skip requires native Windows symlink privileges.
Full-suite results and final browser checks are recorded below when completed.

## Boundaries

Live checks began after the morning ORB window. No new order was forced to prove
an entry or SELL. Genuine opening/closing-session events, future EOD/month-end
cycles and special-session exits require their actual time/evidence. Unit and
replay tests do not replace those observations.

The four previously identified genuine valuation-record gaps remain OPEN.
Historical membership/adjustment certification, genuine contract-note fee/IPFT
certification and multi-session/six-account profitability comparisons remain
separate evidence requirements. Missing comparison setup or push subscriptions
must not be presented as a passing operational observation.

## Final regression results for the snapshot correction

- Docker pytest: 2,335 passed, 3 skipped, 487 subtests passed, 3 existing warnings,
  335.74 seconds; zero failures.
- Docker unittest: 2,110 tests, OK, 3 skipped, 340.983 seconds.
- Native Windows pytest: 2,314 passed, 24 skipped, 503 subtests passed,
  3 existing warnings, 615.88 seconds; zero failures.
- Native Windows unittest: 2,110 tests, OK, 22 skipped, 592.606 seconds.
- Native Windows complementary checks: 48 tests, OK, covering the Windows-only
  file-sharing paths and Git-attribute check skipped inside the Linux image.
- Original genuine copied overnight ledgers on native Windows remained BALANCED
  and byte-for-byte unchanged while views were read under held writer locks.
- Actual fixed local backend read a genuine copied account under its held writer
  lock successfully. A 48-request, four-client dashboard/account stress check
  produced zero unavailable-account responses while protection workers ran.
- Authenticated browser tests passed on desktop 1440x1000 and mobile 390x844:
  all six enabled workspaces, all eight Settings areas, all seven strategy
  options and three enable switches as unsaved drafts, actual account totals,
  invalid/valid sign-in, live stream updates and locking. No JavaScript errors,
  horizontal page overflow or state-mutating browser requests were observed.
- Syntax compilation and Git whitespace validation passed. Editor diagnostic
  integration was unavailable; compilation and executed suites supplied checks.

The three Linux skips are two native-Windows-only checks and a Git-attributes
check requiring Git checkout metadata. Native Windows symlink checks remain
skipped where the OS does not grant symlink privileges; corresponding Linux
symlink checks ran in Docker. Existing warnings are Starlette/httpx deprecation,
a helper's non-None pytest return and runpy's pre-imported vendor module.

These results certify the exercised code and local setup, not every future
market session or profitable performance. Production VM deployment is outside
this local-Docker validation change; its accounts and services remain intact.
