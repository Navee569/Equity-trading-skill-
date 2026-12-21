# Swing and Positional missed-entry repairs — 21 December 2026

## Observed causes

The real Swing batch 509377daa7f9bcd3dff1fd81bfa6f4af staged seven Friday 18 December signals for Monday 21 December. Its retained entry history records 20 observations per stock between 09:20:14 and 09:24:59 IST: DONCHIAN_ENTRY_PREREQUISITE_UNAVAILABLE at NIFTY500_HISTORY, with UPSTOX NOT_CONFIGURED. It expired at 09:25:14 with zero orders/fills. The read-only token file was mounted and explicit resolution succeeded; direct get_credential() omitted the mounted-secret directory. This was an integration defect, not a failed stock entry condition.

The real Positional research report for 18 December contained 78 BUY proposals and all 496 universe histories completed. The pending ledger had no batch because the original report admission rejected more than 30 actions with INVALID_RESEARCH_ACTION_COUNT. The manifest previously retained only BLOCKED_OvernightError.

## Repairs and boundaries

- Credential resolution and status now discover /run/secrets by default, so direct monitors and provider clients use the established private credential path. Explicit compose_dir=None remains an opt-out. Complete-provider-pair requirements, precedence, expiry, rotation, invalid-file rejection and credential privacy remain enforced. No token is embedded in source or logs.
- Oversized Legacy Clenow research is converted to a risk-bounded staging handoff. Every proposal is validated through the existing validator before selection. Duplicate candidates across validation groups, bad deferred evidence and invalid ranks still reject the input. All SELL/RESIZE plans are retained. New BUY candidates are selected by the original ranking up to existing available position slots, accounting for holdings and pending BUYs. The 10-position policy and 30-action batch ceiling remain unchanged; execution still enforces cash, exposure, gaps, costs and live quote/candle gates.
- The original 78-proposal research remains intact. Deferred candidates and its proposal hash are recorded with the bounded batch; this is not an order or fill.
- Staging failures retain sanitized source-owned reasons in the universe manifest rather than only an exception class.

Existing batches, policies, cash, orders and fills are not migrated or rewritten. Expired Swing signals are not resurrected; new signals follow their normal session window. Legacy Positional review scheduling is unchanged. This release does not guarantee a BUY or waive the six separate adjustment evidence gaps.

## Validation

- New focused tests plus existing credential tests: 17 passed.
- A transient VM child process, without an injected UPSTOX environment variable, used the proposed resolver against the actual mounted secret. Genuine Nifty 500 and India VIX requests each returned UPSTOX, 518 completed sessions through 18 December.
- Read-only admission of the authentic Positional report validated 78 candidates and selected 10 ranked actions, deferring 68. No production batch/order/fill was written during this probe.
- The complete Swing prerequisite preflight also passed against genuine NSE/Upstox inputs at 20:55:37 IST on 21 December, returning all 496 dated eligibility records. This was a closed-market source/guard check on a memory copy; it did not reactivate the expired batch or certify morning fill conditions.
- `python -m unittest discover -s tests -v`: 1,970 tests run in 529.693 seconds; no failures, 20 skipped.
- `python -m pytest tests -q`: 2,165 passed, 22 skipped, 450 subtests passed in 656.03 seconds; three dependency/test-collection warnings.
- Compile and whitespace checks: passed during implementation.

The genuine cloud-data report from 18 December separately verified AEGISLOG and TECHM via 260-session NSE recovery and normal 518-session Upstox histories. That did not cure the direct-monitor credential defect diagnosed here. Fresh live entry operation after this repair requires a subsequent eligible market session.
