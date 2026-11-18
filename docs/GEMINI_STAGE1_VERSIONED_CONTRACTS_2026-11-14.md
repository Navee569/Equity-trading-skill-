# Stage 1 — Versioned strategy contracts and baseline preservation

Source base: fix/swing-eod-report-visibility-2026-11-13 at
fd271605fd74c34b9fcc93ac74fab7ed1c999d94.

Scope: ONLY Stage 1 of Gemini_Strategy_Comparison_and_Change_Plan.md,
dated 14 November 2026. **Stages 2–5 have NOT started.**

## Contract boundaries

- Legacy Intraday: INTRA_ORB / intra-orb-legacy-v1
- Legacy Swing: MOMENTUM_SWING_INDIA / swing-momentum-legacy-v1
- Legacy Positional: CLENOW_POSITIONAL_NSE / positional-clenow-legacy-v1
- Future profiles are named and reserved, but **NOT activated**:
  intra-orb-gemini-v1, swing-donchian-gemini-v1,
  positional-momentum-gemini-v1.

Each versioned record carries strategy_id, strategy_version,
risk_policy_version, cost_policy_version, exit_policy_version and
contract_schema_version=1. These are local version identities, **not**
claims that upstream source formulas have changed.

Historical missing metadata is labelled as legacy, never converted to
the newest account profile. A SELL inherits its open position's contract,
not today's entry profile. Events inherit their actual order contract.
Different strategy versions cannot be added to one open position.

The existing cost, risk and exit formulas are unchanged. The account
retains its exact risk/cost dictionaries, with a SHA256 fingerprint and
immutable policy snapshot in the existing ledger schema. The existing
strict _policy checks remain in force. Neither capital nor fills nor the
legacy batch identity hash is rewritten. The paper ledger schema remains
version 1; this is a backward-compatible additive contract schema.

The data-contract registry supports future profile names without
activating orders. LocalPaperBroker refuses non-legacy new BUY orders
until Stage 2–4 explicitly implement their protections and enable them.
Live monitoring, protective SELLs, and reconciliation remain available
under the prior policies.

## Stamped artifacts

- Intraday continuous scanner signals and durable entry-decision log
- Swing and positional read-only research reports and proposals
- Overnight staged batches and their actions, without changing batch IDs
- Submitted/rejected paper orders and nested intraday exit plans
- Open positions, full/partial fills, events and closed-trade records
- Overnight stream-crossing journal and durable peak evidence
- Same-day protective journal replay filtered by strategy version
- Daily account summaries, portfolio overview and offline replay reports

All overnight and intraday accounts remain isolated and PAPER_ONLY.
No new trading strategy/parameter, benchmark, selection filter,
execution time, target-free order model, or cost schedule is activated.

## Deployment-host snapshot (manual prerequisite)

The GitHub connector cannot read the running Google Cloud VM's Docker
images, live ledgers or persisted settings. Verify their actual revision
on the deployment host. Do this **BEFORE** deploying Stage 1 or allowing
the new code to rewrite a ledger.

Choose a NEW private backup destination OUTSIDE the repository. Run
the new helper from a SEPARATE Stage 1 checkout while --root points to the
CURRENT deployment checkout, before changing that deployment. Example:

    python /path/to/stage1-checkout/india_trader/strategy_baseline_snapshot.py \
      --root /path/to/current/deployed-checkout \
      --destination /private/backups/strategy-before-stage1-2026-11-14

Use --expected-revision fd271605fd74c34b9fcc93ac74fab7ed1c999d94
only if the deployment host is SUPPOSED to run the pinned source;
the tool refuses a different Git revision. Otherwise omit it and inspect
the reported SHA before proceeding. The snapshot captures bounded
paper ledgers, market/overnight state and JSON settings, copies them
as owner-private files and writes SHA256 checksums with the local Git
HEAD and dirty-worktree flag. It does not inspect or authenticate to
Docker. Inspect the running container image/commit separately. Never
commit these private backups to GitHub.

Version migration happens in memory on normal ledger load/save and
persists via the existing atomic _save path when the account next
changes; it does not wipe any state or overwrite prior fills. Always
capture a host backup before deploying or relying on migration.

### Auditable rollback procedure

Capture a second snapshot after the migration has been observed and the
resulting paper ledgers have been reviewed. Use a different new private
destination for every snapshot; never put backups in the checkout. Snapshot
manifests record the checkout path and Git revision, and checksums cover
every copied JSON file. The helper deliberately does not inspect or change
Docker images or stop workers.

If the ledger migration must be rolled back, first stop the paper workers
using the deployment's normal operator procedure. Preview the exact file
actions against the same checkout path recorded in the source snapshot:

    python -m india_trader.strategy_baseline_restore \
      --root /path/to/current-deployed-checkout \
      --snapshot /private/backups/strategy-before-stage1

Review the printed actions. Applying requires a separate, new private
pre-restore destination; this captures the current state before any restore
or removal is performed:

    python -m india_trader.strategy_baseline_restore \
      --root /path/to/current-deployed-checkout \
      --snapshot /private/backups/strategy-before-stage1 \
      --apply \
      --pre-restore-destination /private/backups/strategy-pre-rollback

The tool is dry-run by default, verifies the manifest and every payload
checksum, rejects path traversal, symlinks, out-of-scope files, and a
different checkout path, then restores only the paper ledger/settings JSON
captured in the manifest. It removes a path marked `ABSENT` only after the
pre-restore snapshot has been written. If an apply fails partway, the
pre-restore snapshot remains available for recovery. Reconcile the before,
after, and pre-restore manifests before resuming workers. Revert the
container image separately using the recorded deployment procedure; a
filesystem snapshot is not a Docker rollback.

## Local validation and Codex handoff

Local Windows checks after the Stage 1 implementation:

- `python -m unittest tests.test_step8_overnight
  tests.test_intraday_decisions tests.test_paper_lifecycle
  tests.test_strategy_contracts tests.test_strategy_baseline_restore`:
  **119 tests passed**. This includes legacy/partial-fill/pending-order
  lifecycle coverage, contract rejection, overnight policy tamper checks,
  and snapshot restore safety.
- F02 migration compatibility harness: **21 cases passed**. The Windows
  symlink-creation case was skipped because this account lacks symlink
  creation privilege; symlink refusal is also covered by non-privileged
  mocked restore tests.
- `python -m compileall -q india_trader tests`: passed.
- The full repository suite was attempted but did not complete in this
  Windows sandbox. It stalled while Starlette's `TestClient` started its
  asyncio portal (`socket.socketpair`); unrelated existing failures also
  require a separate full-suite review.
- `pytest` is not installed in this local Python environment; the relevant
  migration cases were exercised with the local compatibility harness.

No VM, deployment host, broker, or live order endpoint was accessed. The
provided source ZIP contains no real deployment ledgers, so production
account backup/restore and container-revision checks remain deployment
operations and are not claimed as completed. Stage 1 source changes and
local fixtures are complete; deployment remains **NOT DEPLOYED**.

Run the complete existing test suite in a suitable local environment,
then verify:

1. Old ledgers reconcile byte-for-byte in cash, positions, trades, P&L
   and currently applied stops, despite additive metadata.
2. Legacy stop, target, trailing and execution behavior is unchanged.
3. Active old positions cannot receive a new profile's exit policy.
4. Old journal events replay only into their originating position/version.
5. Source research and stage IDs remain deterministic on retry/restart.
6. Intraday scanner and overnight worker operate with legacy data.
7. Snapshots are private, complete, reproducible and cannot overwrite.
8. Cost/risk snapshots reject unauthorized policy changes.
9. No Gemini candidate BUY executes and no broker live order is possible.
10. Fresh and legacy ledgers, offline backtests and UI reports accept
    the additive fields without serialization or size-limit errors.

Deployment status: **NOT DEPLOYED**. No paper trades were created or
changed as part of the source update.

## Next stage

Stage 2 is the new POS_MOMENTUM monthly, target-free strategy and
regime-risk overlay. Do not implement or enable it until the user
explicitly authorizes proceeding and confirms Stage 1 acceptance.
