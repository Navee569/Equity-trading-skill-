# F01 — Unified versioned Upstox paper fees

**Base:** Stage 5 commit `97778662fd42744cc5737cb8c7acb807125714cc`.  
**Branch:** `fix/gemini-f01-unified-paper-costs-2026-11-14`.  
**Scope:** F01 only; F02 migration/provenance is explicitly out of scope.  
**Mode:** PAPER_ONLY — no broker order routing, production state edits, cash resets or trade restatements.

## Functional changes

1. New Gemini intraday, swing and positional paper orders submitted on or after
   2026-03-01 are stamped **once** with
   `stage5_execution_fee_policy=upstox-nse-cash-2026-03-v1`.
   The marker is immutable for each order and included on each new fill event.
   Pre-upgrade pending orders are *not* retroactively marked and continue their
   original fee schedule, even after a process restart. Legacy strategy orders
   are never auto-marked.
2. `india_trader/stage5_paper_fee_bridge.py` is the shared execution/estimate
   adapter. For marked candidate orders it delegates *directly* to
   `gemini_costs_stage5._calc`, the same fee calculation used by the original
   Stage 5 chronological fee replay. Separate order IDs receive separate
   brokerage caps; multiple partial fills share one order cap.
3. New delivery SELL fills charge **one DP amount per ticker and trading day**
   across separately submitted orders in the *same paper account*. The
   historical ledger's already-booked DP is honored without changing its
   original amount. GST uses the versioned tariff. Intraday has no DP.
4. The actual `LocalPaperBroker.fill` path calls the shared adapter **before**
   mutating paper cash, positions, realized P&L, charges or events. All three
   post-quantity-reduction risk checks recompute charges from the final shares.
   Existing legacy `paper_costs.fill_charges` behavior is unchanged.
5. Gemini positional and Donchian swing entry sizing now estimate complete
   candidate fees rather than the account's zero-brokerage legacy schedule.
   ORB sizing uses the full candidate quantity for the first risk check,
   recomputes fees for the final quantity, and rechecks post-fee risk.
   All three Gemini BUY paths estimate charges at the maximum permissible
   fill price, rather than under-reserving against the optimistic quote.
   ORB cost-aware trailing and intraday marked/unrealized P&L also quote the
   same fee model; an existing older pending SELL is quoted under its own
   preserved schedule and incremental partial-fill brokerage.
6. Historical `overnight_cost_schedule`, persisted equality checks,
   `strategy_contracts` cost identities, all booked paper fills and
   historical event charges are left untouched. An explicit, versioned
   policy-contract migration is **F02**, not silently performed here.

## The tariff is an estimate, not a contract note

The shared basis is `gemini_costs_stage5.SCHEDULE`, with a public Upstox
cash-equity fee estimate effective from March 2026. Brokerage, STT, GST,
exchange, SEBI, stamp duty and delivery DP are modeled; unresolved IPFT is
explicitly zero pending dated Upstox contract-note reconciliation. Any
account-specific promotion or different execution broker requires an
independently versioned schedule and cost review. The legacy paper accounts'
posted charges are **not** backfilled to match this schedule.

No backtest profits or real broker tariff correctness are claimed by F01.

## Test cases authored for Codex

`tests/test_f01_gemini_paper_fee_integration.py` contains deterministic
PAPER_ONLY fixtures for:

- new candidate order gets pinned fee marker, legacy/pre-effective do not;
- before-upgrade pending orders retain old fees;
- broker candidate preview, actual fill and Stage5 offline replay match;
- partial order fees allocate brokerage increments correctly;
- DP once per scrip/trading day, across distinct SELL orders;
- delivery DP already booked under a legacy fee model is not charged twice;
- unexpected markers/mixed order histories fail closed;
- candidate BUY -> SELL through actual LocalPaperBroker `submit` and
  `fill`, followed by paper accounting reconciliation;
- pending protective SELL previews use the same old/new marker as actual fills.

The tests are **authored, not executed**. Codex must run the full suite,
compile checks and CLI smoke checks, including actual VM compatibility with
persisted ledgers. This branch is not deployed or merged.

## F01 scope boundary

F01 does not change historical strategy/cost contract labels in
`strategy_contracts.py`. F02 must reconcile those labels and persisted
`_policy` equality checks without mutating previous ledger charges.
Do **not** proceed to F02 until the operator explicitly authorizes it.
