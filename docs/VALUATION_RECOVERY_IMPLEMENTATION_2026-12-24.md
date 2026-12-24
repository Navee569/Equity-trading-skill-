# Four-stock valuation recovery implementation — local changes

Status: guarded recovery path implemented locally; NOT a completed four-stock
closure. Positive recovery remains blocked because no qualifying original
valuation record has been obtained. Regression execution and deployment are
intentionally deferred. All previous uncommitted repairs remain preserved.

## Source changes

`india_trader/positional_valuation_records.py` introduces reviewed original-source
registrations for the four exact security/event identities:

| Ticker | ISIN | Ex-date | Required method |
|---|---|---|---|
| NATCOPHARM.NS | INE987B01026 | 2026-10-01 | FULLY_PAID_RIGHTS |
| OLAELEC.NS | INE0LXG01040 | 2026-10-13 | PARTLY_PAID_RIGHTS |
| HEGAM.NS | INE545A01024 | 2026-09-07 | CONTINUING_PARENT_DEMERGER |
| VEDL.NS | INE205A01025 | 2026-04-30 | CONTINUING_PARENT_DEMERGER |

The registration schema is internal application review metadata, NOT a claim
that NSE/Upstox supplies an invented certificate endpoint or JSON format.
`REVIEWED_RECORDS` is deliberately empty. A runtime JSON `reviewed=true` or
`adjusted_prices_verified=true` field cannot authorize a factor. A registration
requires review of actual original exchange/provider bytes and their precise,
event-specific price-history interpretation before being pinned in source.

The genuine rights terms already obtained are enforced independently: NATCO
2:21 at 750 fully paid; OLA 2:25 at total 27, application 16.20 and later 10.80.
These are issuer/NSE terms, not price-adjustment factors. Relevant sources:

- https://nsearchives.nseindia.com/corporate/NATCOPHARM_29102026171312_PaperPublications_BasisOfAllotment.pdf
- https://nsearchives.nseindia.com/corporate/OLAELECTRIC_07102026185359_OutcomeRightsIssueOctober072026.pdf
- https://nsearchives.nseindia.com/content/circulars/CML77272.pdf

Each future reviewed record must bind:

- Exact ticker, ISIN, ex-date, applicable window and publication time.
- Continuing-parent price-only basis and the complete event scheme. HEGAM's
  associated amalgamation cannot be omitted from the claimed scheme coverage.
- Documented factor direction/precision and applicable rounding for DAILY OHLC
  history, not just a 52-week summary, SPOS schedule, tax allocation or share ratio.
- Exact rights entitlement and payment terms, including unpaid calls.
- Original official HTTPS source URLs, media types and SHA-256 byte pins.

Originals are cached append-only under the ignored runtime directory
`trader/state/overnight/valuation-record-evidence/<sha256>.original`.
The downloader bounds file sizes, verifies hashes before caching, rejects
symlinks/unsafe source origins and redirects, and never persists credentials.
Read-only Upstox credentials are attached only to a reviewed fundamentals route
through the built-in no-redirect transport. Credentialed custom transports are
rejected. API access denial is reported separately from absent originals.

## Recovery and consumption integration

`positional_evidence_recovery.adjusted_bars` now consults the registered original
valuation path for rights/demergers instead of an unconditional rejection that
could never consume a usable record. Missing registrations still return the
original RIGHTS/DEMERGER_VERIFIED_PRICE_ADJUSTMENT_REQUIRED exclusions.

- The NSE ex-date and canonical provider event kind must agree. If a broker
  rights event is present, its actual entitlement ratio must match; inverse
  or different ratios are rejected. Monetary placeholder zeros never determine
  the issue price.
- These four recipes support price-only exact-ratio adjustment or an explicitly
  documented final cent/half-up price rounding rule. No unconfirmed method is
  inferred or selected automatically. Unrecognized methods remain blocked.
- Actual original NSE traded volumes remain unchanged for rights/demergers.
  Their price multiplier is not reused as a free-share/split volume multiplier.
- An additional capital event in the same required window is rejected until
  its complete composition and rounding scope is supported; no double-counting.
- Existing split/bonus logic retains its original price/share-volume behavior.
- Only pre-ex-date bars change; raw source rows and the final post-event mark
  remain untouched. The first-session event boundary rule remains intact.

On load/restart and archived-proof consumption, the original files, reviewed
method, exact factors, volume basis, window and publication time are revalidated.
Publication must be no later than the proof's actual capture time, not merely
before the current load time. The four known event requirements cannot be
removed from a price proof or relabeled as a split to evade the valuation check.

Source retry algorithm revision is 4. Retry summaries also bind the current
reviewed-record fingerprint. Registering a genuine original record invalidates
an older six-hour cached failure without discarding immutable earlier audits.

This work does not implement corporate-action entitlements in a held-position
ledger or place trades. It repairs historical-price recovery only. No ledger,
account, quantity, balance, reservation, strategy signal, risk limit or legacy
exit policy was edited. No production application code was changed or run.

## Checks actually performed

1. AST syntax parsing passed for changed/new Python sources; `git diff --check`
   passed. Editor diagnostics were unavailable from the tool integration.
2. An isolated local recovery attempt used the retained original NSE action
   response, actual 260-session histories and fresh authenticated Upstox replies.
   Response hashes were checked against their retained receipt. No synthetic
   fixture or regression-suite runner was invoked.

Windows command, repository root on PYTHONPATH:
`& 'C:\Users\prave\AppData\Local\Programs\Python\Python311\python.exe' trader/simulations/adjustment-audit-20261223/check_valuation_registration_gate.py`
Exit 0. Results are retained in
`trader/simulations/adjustment-audit-20261223/followup-20261224/valuation-registration-gate-results.json`.

| Stock | Genuine sessions present | Actual recovery result |
|---|---|---|
| NATCOPHARM | 260 | RIGHTS_VERIFIED_PRICE_ADJUSTMENT_REQUIRED |
| OLAELEC | 260 | RIGHTS_VERIFIED_PRICE_ADJUSTMENT_REQUIRED |
| HEGAM | 260, dated identity chain independently verified | DEMERGER_VERIFIED_PRICE_ADJUSTMENT_REQUIRED |
| VEDL | 260 | DEMERGER_VERIFIED_PRICE_ADJUSTMENT_REQUIRED |

No affirmative eligibility flag or production proof was written. The positive
registered-record path has not been certified with genuine records because none
is available. Passing source-data rejection checks is not a complete recovery
PASS for these four securities.

`tests/test_valuation_record_recovery.py` contains 20 deferred test methods for
source pins, corrupted/missing originals, event/payment terms, factor tampering,
volume isolation, rounded prices, source windows, publication/capture ordering,
compound events, source transport and cache revision. Synthetic fixtures are
explicitly labeled and never populate the production registry. None was run.

## Remaining work and strict verdict

Original provider/exchange valuation records are still required for all four
exact events. NATCO's 1.01 rounding explanation remains unconfirmed as a DAILY
OHLC method and is not registered. The existing NSE/Upstox summaries/raw prices
are not substitutes for these missing originals. The two provider requests in
ADJUSTMENT_RECORD_REQUESTS_2026-12-24.md remain unsent; no response or ticket is
being claimed.

After authentic records arrive, their method/precision/coverage must be reviewed,
registered, and used in a genuine isolated positive recovery and restart/load
check. Methods incompatible with the supported contract require further source
work. Regression validation remains deferred under the user's instruction.

Verdict: PARTIAL — local guarded implementation prepared, four actual valuation
gates OPEN, genuine positive-path validation OPEN, regressions NOT RUN,
commit/push/deployment NOT PERFORMED. No four-stock completion claim is made.
Final static checks: all 23 changed/new Python files parsed successfully; git diff --check passed. The new deferred test file contains 20 methods. No regression runner was invoked. Editor diagnostics were unavailable. HEAD remains 49be06cc351fe39c81805281b2ff92d50b77340e.

Release validation update (24 December): the user subsequently authorized regression tests, commit and deployment. Focused tests now ran; see POINT6_MACRO_REPAIR_VALIDATION_2026-12-24.md for exact results and the independently reproduced existing full-suite failures. Earlier NOT RUN/deployment-deferred statements above record the earlier state. The four genuine valuation evidence gates remain OPEN.
