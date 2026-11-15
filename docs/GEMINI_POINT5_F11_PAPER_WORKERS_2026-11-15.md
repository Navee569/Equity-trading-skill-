# Point 5 — F11: isolated baseline/Gemini paper workers and observations

**Parent Point 4 head:** `80a31bfbb7a832951be19ddf93b042366f57acef`  
**Branch:** `fix/gemini-point5-f11-isolated-paper-workers-2026-11-15`  
**Source requirement:** Gemini strategy comparison and required changes (14 November 2026), Stage 5: reconcile costs, compare equally funded baseline/Gemini strategies in chronological paper research, and observe independent paper accounts without claiming profit from trade counts.  
**Scope:** The remaining numbered F11 issue. Point 4 F12 account-path aliasing was corrected on its own branch before creating this F11 branch.  
**Safety:** PAPER_ONLY; no branch merge, production VM access, live broker connection, account migration, deployed capital reset, or worker activation in this implementation session.

## F11 now implemented

Before this group, `gemini_stage5_parallel_prepare` could create six new accounts and `gemini_stage5_capture` could read them, but there was no complete controlled execution/observation workflow for **both** profiles.

This change adds:

1. **New-study identity marker.** `parallel_prepare.prepare` now writes `parallel-paper-study.json` only inside a newly created, empty isolated study. The immutable marker binds the six-account manifest's file SHA256 and expected baseline/Gemini strategy versions to the absolute study path. It records that no workers auto-started during preparation. Existing production directories without this marker, other-capital ledgers, hard-linked or aliased accounts and wrong strategy versions are rejected.
2. **Two independent source-pinned Compose projects.** `gemini_stage5_parallel_compose.plan` verifies the marker, all six accounts, capital per sleeve, user config and protective-monitor flags. `generate` creates two never-overwritten JSON-format Docker Compose override files (valid Compose YAML). Both reuse the repository's **existing full paper-only** Compose graph rather than an alternative trading implementation. Each project gets a distinct deterministic project name, bind-backed `trader_data` volume, scanner state, session cache, market stream, paper lifecycle, overnight batch history, risk monitors and database. Every service image (including disabled UI and maintenance) is additionally given its own study-specific image tag, preventing an F11 image build from retagging the existing deployed application image. An unknown newly added source Compose service fails closed until reviewed. The standard production Compose project name, images and volume are never targeted.
3. **Explicit operator activation only.** `start` requires both `--start-paper-workers` and `--accept-double-data-source-load`. It first checks for any active **or stopped** containers under either study project and refuses reuse of previously created `*_trader_data` Docker volumes. Unknown Docker permissions or inspection results fail closed. If the second project cannot start, it stops only the newly launched study containers and never runs `down -v`, deletes a volume, or modifies account balances. Running `plan`, `generate` or `status` never starts a worker.
4. **Complete supporting worker graph.** Each project inherits the existing official NSE session watcher, Nifty500 refresh, Upstox stream, scanner, autonomous **paper-only** lifecycle, universe EOD research, overnight orchestrator and independent swing/positional protection services. Gemini-only source/eligibility preselection services are enabled in the Gemini project. The optional AI committee is disabled by default, matching the approved paper settings. Backend/frontend are gated behind an optional UI profile to avoid automatic host port collisions.
5. **Append-only real six-account observation.** `gemini_stage5_parallel_observe.once` verifies the study marker, invokes existing F07/F08/F12 capture and observer, then rechecks all six original ledger hashes. It refuses a snapshot if an account changed after an earlier read. Output is written to TWO NEW owner-private files (`0600`): the full source snapshot and the computed summary. A study identity prevents a previous snapshot from a different but equally funded simulation being spliced into this timeline. No file overwrite or fill reconstruction.
6. **Periodic observation.** `gemini_stage5_parallel_observe run` captures genuine snapshots every configured 60–1440 minutes, default daily. Each observation is appended to the preceding documented capture, with unique output paths. Only one-off observation allows explicit original order/event journal export; unattended periodic mode refuses raw private journal export by default.
7. **Descriptive same-capital comparison.** The observer reports baseline and Gemini marked equity by intraday/swing/positional sleeve, independently proven completed trade samples, positional completed monthly-review samples, and marked-equity differences. The comparison is always tagged as **two separately funded research simulations**, not a shared live investment account and not validated strategy alpha.

### Non-negotiable evidence boundaries

- Merely starting a Docker container is **not** proof an Upstox quote is fresh, an NSE trading session is verified, a subscription is healthy or an EOD trailing/stop monitor is ready. The status command reports container-level state but deliberately leaves independent market-data/protection readiness **unverified**.
- Separate feeds may **double NSE/broker API demand** and impose significant memory/CPU/network load. The two full service stacks should not be launched on the operator's current small production VM without an independent capacity/credential/quotas review.
- The two profile accounts are intended to use equal **virtual** starting capital. If both display ₹100,000, this is **two distinct paper simulations**, not ₹200,000 of actual money and not the ability to invest ₹100,000 twice from one real account.
- The current source is still subject to actual original NSE-membership, Level-1 fill provenance, cost/contract-note and chronology checks from F03/F04/F09/F10/F12. Observations alone cannot prove the strategy's profitability or statistically significant edge.
- Existing paper portfolios, strategy versions and historical exit policies are never silently migrated into these sandboxes. The separate worker experiment requires an explicit sandbox creation step and explicit operator review of the generated Compose override.

## Operator commands — **examples only, not executed in this task**

Use a separate new path, not the already deployed `trader/` data directory. Values shown are illustrative, **not detected existing capital**.

### 1. Prepare six truly empty paper accounts (explicit)

```bash
python -m india_trader.gemini_stage5_parallel_prepare \
  --new-destination /private/new-f11-paper-study \
  --lifecycle-template examples/paper_lifecycle_config.json \
  --total 100000 --intraday 30000 --swing 35000 --positional 35000 \
  --create-new-sandboxes
```

A new `parallel-paper-study.json` marker and
`six-paper-ledgers-manifest.json` are created only at initial sandbox preparation.

### 2. Review and generate the two completely separate Docker plans

```bash
python -m india_trader.gemini_stage5_parallel_compose plan \
  --study-root /private/new-f11-paper-study \
  --source-compose /path/to/current/repository/compose.yaml

python -m india_trader.gemini_stage5_parallel_compose generate \
  --study-root /private/new-f11-paper-study \
  --source-compose /path/to/current/repository/compose.yaml
```

Inspect both `f11-baseline.override.json` and
`f11-gemini.override.json`; confirm their project IDs and six distinct
paper-ledger paths. They must never reference the production Docker
project/volume. Provision market credentials/authoritative data independently
without checking credentials, trade journals or account files into GitHub.

### 3. Only after Codex, capacity and credential QA: explicitly start

```bash
python -m india_trader.gemini_stage5_parallel_compose start \
  --study-root /private/new-f11-paper-study \
  --source-compose /path/to/current/repository/compose.yaml \
  --start-paper-workers \
  --accept-double-data-source-load
```

This command, **if the operator independently invokes it later**, launches
paper workers and can cause simulated paper orders. It must not be used
against already deployed accounts. Confirm Docker service health, NSE
session and broker market-data readiness, and protection status separately:

```bash
python -m india_trader.gemini_stage5_parallel_compose status \
  --study-root /private/new-f11-paper-study \
  --source-compose /path/to/current/repository/compose.yaml
```

A status of `WORKERS_RUNNING_SOURCE_READINESS_UNVERIFIED` means process
liveness is observed but verified market-data/monitor readiness **is not
certified**.

### 4. Record actual observations (separate reporting folder)

```bash
mkdir -p -m 700 /private/f11-paper-observations

python -m india_trader.gemini_stage5_parallel_observe once \
  --study-root /private/new-f11-paper-study \
  --output-dir /private/f11-paper-observations
```

Supply the exact previous capture path to append the next observation:

```bash
python -m india_trader.gemini_stage5_parallel_observe once \
  --study-root /private/new-f11-paper-study \
  --output-dir /private/f11-paper-observations \
  --previous /private/f11-paper-observations/f11-capture-YYYYMMDDTHHMMSSffffff.json
```

To run a once-daily append-only capture **as an explicitly started foreground
operator process**:

```bash
python -m india_trader.gemini_stage5_parallel_observe run \
  --study-root /private/new-f11-paper-study \
  --output-dir /private/f11-paper-observations \
  --interval-minutes 1440 --max-observations 90
```

The run never starts workers, changes the portfolios or rewrites earlier
observations. An exited observer is not proof the paper workers stopped,
and vice versa.

For an explicit **one-off private** original order/event export required by
F12, use `once --include-replay-journals`. This still requires separate
genuine dated NSE and Level-1 quote receipts before F12 can assemble a
strict chronological trading-evidence tape. Sensitive exported journals
must remain access restricted.

## Files

- `india_trader/gemini_stage5_parallel_prepare.py` — additive sandbox marker,
  with original all-or-nothing setup preserved.
- `india_trader/gemini_stage5_parallel_compose.py` — two-project dry-run
  planning, strict preflight, inert override generation, explicit start,
  rollback without volume deletion and Docker process liveness reporting.
- `india_trader/gemini_stage5_parallel_observe.py` — real six-ledger hashes,
  same-study chronological observation, descriptive marked-equity comparison,
  restricted outputs and controlled daily recurrence.
- `tests/test_point5_f11_parallel_workers.py` — adversarial isolation,
  consent, tampering, stale volume, second-stack-failure rollback and
  read-only observation fixtures.

## Codex QA — source/CI/runtime checks **NOT EXECUTED here**

```bash
python -m compileall -q india_trader tests
python -m pytest -q tests/test_gemini_stage5_parallel_prepare.py
python -m pytest -q tests/test_point5_f11_parallel_workers.py
python -m pytest -q tests/test_gemini_stage5_capture.py
python -m pytest -q tests/test_gemini_stage5_observer.py
python -m pytest -q tests/test_point4_f07_f08_f12_bridge.py
python -m pytest -q tests/test_point3_f03_f10_signed_historical.py
python -m pytest -q
docker compose -f compose.yaml config -q
```

On a **disposable** Linux Docker test host only, verify each generated
override by `docker compose --project-name ... -f compose.yaml -f
f11-<profile>.override.json config`. Verify all `trader_data` mounts
point exclusively to their own new study root, all service image tags are study-specific instead of production `stage7` tags, no unexpected published
UI ports, candidate research services only in Gemini, both NSE risk
monitors running, source freshness and independent Level-1 quotes,
matching fee assumptions, and no shared cash.

Test that a simulated stopped Docker project, stale named volume,
missing original file, bad strategy version, mutated marker, duplicated
hard-linked ledger, changed original event during capture, a source
profile without current risk monitor and a second-project startup failure
all **fail closed**, never triggering live orders, backfilling fake
transactions, resetting or touching deployed portfolios.

The baseline vs Gemini paper comparison must be **forward observed** under
the same available sessions, identical starting virtual capital, and
documented cost/fill assumptions, including 15/30/50-bp stresses. Review
100 intraday completed trades, 40 swing completed trades and 3–6 genuine
monthly positional observations as descriptive **sampling milestones**.
Do not promote a strategy on sample count alone.

**Current result:** All Point 5 F11 source modules and regression fixtures
are committed, but Codex execution/real Docker verification/actual
multi-month market observations remain outstanding. There is **no claimed
profitable historical or live result**. No project services started here.
