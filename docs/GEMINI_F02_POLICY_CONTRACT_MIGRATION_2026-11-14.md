# F02 — Explicit persisted policy schema migration and immutable cost identities

**Parent:** F01 source branch `fix/gemini-f01-unified-paper-costs-2026-11-14` (commit `c46b83b84c9640145829ead06ded35e3409fe56d`)  
**Branch:** `fix/gemini-f02-policy-contract-migration-2026-11-14`  
**Scope:** F02 only. The next item, F03 (independent historical signal backtesting), is NOT started.  
**Mode:** PAPER_ONLY. No VM migration, order execution, capital reset, merging, live brokerage, or past-transaction repricing was performed.

## What F02 fixes

The original `overnight_paper._policy` compares the persisted overnight
`overnight_cost_schedule` and `overnight_risk_policy` against legacy code
constants. Editing those constants to the 2026 Upstox values would cause
old ledgers to fail validation or falsely represent their old trades as
having paid the new charges. F01 instead charged new candidate orders
using an additive `stage5_execution_fee_policy` marker, but its order and
event `cost_policy_version` still carried old, strategy-wide labels.

F02 implements a **second, explicit persisted policy schema** without
changing the first-stage contract identity for historical rows:

- Original `strategy_contracts.SCHEMA_VERSION=1` stays frozen for
  historical records, including existing open candidate positions and
  previously submitted F01 orders.
- New Gemini BUY and SELL orders receive `contract_schema_version=2`
  and `cost_policy_version=upstox-nse-cash-2026-03-v1` only if they are
  NEWLY submitted and already eligible for F01's effective fee marker.
  Their subsequent journal events inherit the same versioned tariff.
- The original position's `cost_policy_version` remains the historical
  acquisition policy; a closing trade preserves that entry contract and
  separately records `exit_execution_fee_policy`.
- If a newly created protective SELL is derived from an older, schema-1
  staged action but the actual held position is schema-2, only the NEW
  order's metadata is aligned to the holding; the original staged
  action policy is retained as `source_planned_cost_policy_version`.
- The overnight ledger's saved `overnight_cost_schedule` (zero brokerage,
  ₹15.93 DP) and `overnight_risk_policy` remain unchanged and must
  continue matching the original constant. F01's effective new-order
  charges do NOT alter or rebook the original ledger's fill events.
- The top-level `paper_policy_schema_version=2` and
  `paper_policy_registry` pin the legacy strategy contract and the
  exact old schedule hash alongside the candidate fee-engine policy,
  published source and schedule SHA256. `paper_policy_migration_f02`
  separately records the original financial-state digest and migration
  time. Tampering or schema drift fails closed.
- The intraday lifecycle, swing activation and positional activation
  all read the account's persisted policy schema when selecting future
  `active_policy_versions`. Activating a Gemini profile on a schema-2
  account no longer silently writes the old cost contract and breaks
  subsequent ledger loads.

### How to use the explicit migration

The code DOES NOT automatically migrate accounts when imported, when
a service starts, or when simply viewing the dashboard. The operator
must approve each actual account's migration. **Do not run `--apply`
until Codex validation is complete and protected backups are taken.**

First, inspect a **dry-run** on the paper VM's configured root directory:

```bash
python -m india_trader.policy_migration_f02 --root /app --horizon intraday
python -m india_trader.policy_migration_f02 --root /app --horizon swing
python -m india_trader.policy_migration_f02 --root /app --horizon positional
```

Dry-run returns `status=DRY_RUN` or `ALREADY_MIGRATED`. It does not write
any files, does not create accounts and does not reset capital. The real
root path must be verified from the deployed Compose volume layout, not
assumed from this illustrative `/app` example.

After independent QA, appropriate backups, and explicit authorization
to migrate a **paper** instance, repeat one horizon at a time with
`--apply`. The migration holds that ledger's existing lock, first
validates the account and paper accounting, computes the proposed
metadata against the **original raw disk JSON**, verifies that all
economic/historical rows are untouched, confirms that the result is
still readable by the ordinary ledger loader, and atomically saves it.
It refuses missing files, symlinked paths, unsafe/live account
identities, unknown schemas and inconsistent policy snapshots.

```bash
python -m india_trader.policy_migration_f02 --root /app --horizon intraday --apply
python -m india_trader.policy_migration_f02 --root /app --horizon swing --apply
python -m india_trader.policy_migration_f02 --root /app --horizon positional --apply
```

Each account produces a financial SHA256 before and after, and
`old_positions_and_trades_unchanged=true`. A repeated `--apply` is
idempotent and returns `ALREADY_MIGRATED` without writing. The
migration **does not** itself activate Gemini strategies, change
risk limits, or modify a broker credential.

A historical F01 order with `stage5_execution_fee_policy` but an
old schema-1 `cost_policy_version` remains valid and untouched.
Only orders submitted AFTER the F02 code are stamped as schema-2.
That distinction prevents an existing pending order from changing
its original commission basis halfway through its remaining fills.

## Source changes

- `india_trader/strategy_contracts.py`: dual contract-schema validation,
  migration-aware active strategy selection, promoted new-order cost identity,
  historical v1 source acceptance, and safe staged-SELL source provenance.
- `india_trader/policy_migration_f02.py`: dry-run by default, explicit
  atomic migration, pinned policy snapshots, audit identity, strict reads.
- `india_trader/auto_paper_broker.py`: new order-only cost contract promotion,
  protective-staged-plan alignment, separate SELL fee identity on trades.
- `india_trader/overnight_paper.py`: retains original persisted equality
  checks, validates additive schema-2 policy registry, and fixes both
  candidate activation paths.
- `india_trader/paper_lifecycle.py`: fixes intraday active contract
  selection after migration.
- `tests/test_f02_policy_contract_migration.py`: deterministic authored
  tests for all three strategies, candidate and legacy records, raw old
  history preservation, dry-run versus apply, repeatability, tampering,
  symlinks, post-migration activation, and staged protective SELLs.

## Codex acceptance checklist

The regression code has been **authored but not executed** here.

```bash
python -m compileall -q india_trader tests
python -m pytest -q tests/test_strategy_contracts.py
python -m pytest -q tests/test_f01_gemini_paper_fee_integration.py
python -m pytest -q tests/test_f02_policy_contract_migration.py
python -m pytest -q
docker compose -f compose.yaml config -q
```

Codex must additionally replay a copy of each **real, existing**
user paper ledger through both `DRY_RUN` and `--apply` to prove the
persisted state remains readable and accounting-identical before any
production paper VM changes. Explicitly confirm that new candidate
BUYs, new protective SELLs, pre-F01 pending orders, existing legacy
positions and archived trades all keep the correct effective policy
identity. Do not claim source tests passed until executed.

F02 is a **code-level migration implementation only**. The actual
deployed ledgers, brokerage contract-note authenticity, historical
backtest effectiveness, and runtime readiness are separate evidence.
No work was undertaken on F03.
