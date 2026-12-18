# Weekly paper-trading repairs — 18 December 2026

This release repairs the local source after the 14–18 December VM audit. It preserves PAPER_ONLY, strategy thresholds, immutable policy versions, existing account balances, staged batches and historical fills. Evidence availability is separate from source completion.

## Changes

- Intraday partial BUYs reuse their own ticker/sector slot while keeping other-position sector conflicts, exposure/risk caps, fresh marks and signal/policy identity checks.
- Swing reports the actual failed benchmark, VIX, membership, eligibility or NSE-event prerequisite. Missing evidence cannot masquerade as a verified earnings blackout. Bounded per-batch diagnostics survive expiry.
- Worker failures retain sanitized stage, source-owned reason, traceback locations and provider categories in a separate bounded 30-day diagnostic table. Diagnostic insertion failures do not roll back worker health or authoritative checked state. Protective-source fallback failures remain visible.
- ORB scanner and execution retain content-addressed completed-candle snapshots and identify mismatched fields. Execution refreshes the final clock/quote after history collection and enforces expiry without changing entry thresholds.
- Verified overnight collection can explicitly recover a complete 260-session NSE history, independently corroborate corporate actions and revalidate existing source/audit hashes. Other callers retain the default provider behavior. Per-stock failed-attempt diagnostics survive successful retry.
- Archived adjustment proofs use portable paths on Windows/Linux. Invalid newer archives cannot mask a valid older proof. Paths, identity, share ratio, capture time and all source hashes remain enforced.

## Validation

Windows checkout: `C:\Users\prave\Documents\Equity-Trading-Integrated`.

- New focused regression module: 12 tests passed.
- Journal integration plus new regression module: 21 tests passed.
- The first full suite ran 1,949 tests with 20 skips and five failing subcases in the journal outcome fixture. That fixture supplied empty candles while mocking signal calculation. It now supplies completed synthetic candles and checks the persisted source reference; production source admission was not weakened.
- `python -m unittest discover -s tests -v`: 1,961 tests run in 281.550 seconds; no failures, 20 skipped.
- `python -m pytest tests -q`: 2,156 passed, 22 skipped, 450 subtests passed in 274.10 seconds; three dependency/test-collection warnings. Includes function-style tests not collected by unittest.
- Python compilation, read-only CLI help, Compose configuration and `git diff --check`: passed before commit.

Fixtures are synthetic and cannot certify live provider recovery, historical performance or profitability. Production image checks and state-preservation verification are separate deployment records.

## Open evidence checks

- Real AEGISLOG/TECHM provider recovery still needs observation with original source responses; the audit did not retain the original failed responses.
- CAMS requires an authentic original corroborating Upstox split proof. The prior VM wipe removed the old proof; it cannot be recreated by assertion.
- HEGAM, HINDUNILVR and VEDL require verified demerger historical price adjustments.
- NATCOPHARM and OLAELEC require verified rights historical price adjustments, including the partly-paid details where applicable.
- The original 17 December ORB field mismatch and earlier protective data outages cannot be reconstructed from discarded source snapshots. New diagnostic retention enables future diagnosis; it does not prove an old cause.

No gap is cleared using guessed factors, tax cost allocations, observed price jumps or fabricated provider responses. Missing evidence continues to block the affected stock.
