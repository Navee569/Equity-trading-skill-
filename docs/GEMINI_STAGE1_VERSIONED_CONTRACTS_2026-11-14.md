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

## Codex validation handoff (NOT performed here)

Run the complete existing test suite, compile checks, and the new
tests/test_strategy_contracts.py. Verify:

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

Validation/deployment status: **NOT RUN / NOT DEPLOYED**. These are
deliberately delegated to Codex and the deployment operator. No paper
trades were created or changed as part of the source update.

## Next stage

Stage 2 is the new POS_MOMENTUM monthly, target-free strategy and
regime-risk overlay. Do not implement or enable it until the user
explicitly authorizes proceeding and confirms Stage 1 acceptance.
