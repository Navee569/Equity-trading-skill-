# Recover missing eligibility sectors without rewriting historical audits

Date: 21 November 2026. PAPER_ONLY. No signal, market-regime, circuit,
position, cash, fee, or risk-policy thresholds are changed.

## Confirmed cause

The 19 November credential fix mounted/resolved the existing read-only Upstox
credential. It enabled source collection, but did not certify every constituent.
The 20 November audit contains all 495 stock records, including 45 blank sectors.
`build()` returned `ALREADY_AUDITED` as soon as record counts matched, so those
failed company-profile requests were never retried. The unattended worker also
waited until the current day's EOD time before attempting any work, including
repairs of the previous, already finalized session.

On 21 November, fresh authenticated company-profile requests returned valid
sectors for all 45 missing symbols. The original audit and caches were left
unchanged during diagnosis. Original HTTP failure codes were not retained;
therefore the initial failure cannot honestly be attributed to throttling,
a provider outage, or another specific transport error.

## Correction

- Retry only missing sectors, with fresh credential resolution on each attempt.
- Preserve the original dated JSON byte for byte. Publish one immutable recovery
  document per missing stock beneath `eligibility/sector-recovery/YYYY-MM-DD/`.
- Bind each recovery to the original audit SHA256, ticker, ISIN, real capture
  time, exact Upstox endpoint, and response SHA256. Never infer sector from the
  NSE Industry field or introduce a common UNKNOWN concentration bucket.
- Overlay only sector/provenance fields. Circuit, surveillance, adjustment,
  portfolio and trading-policy fields remain unchanged.
- Historical replay before a recovery's capture time still sees the original
  missing sector. These responses do not certify historical point-in-time data.
- Stop a batch on HTTP 401/403/429; retain safe failure codes and retry later.
  At most 50 symbols are attempted per cycle, spaced by 0.3 seconds.
- Before today's EOD, the unattended collector may retry an existing finalized
  audit; it cannot create a future or incomplete current-session audit.
- The completed-universe checkpoint stores an evidence fingerprint. Changed
  recovered evidence invalidates only the completed Gemini research step,
  reusing saved histories. Completed legacy research is preserved on this refresh.
- During the existing 00:30-08:45 research window, newly published recovery
  documents wake a completed universe pass to reconsider research using its
  saved histories. Existing staging, duplicate-order and risk gates remain active.
- Coverage status is retained for compatibility, with separate evidence-quality
  counts and Swing per-stock sector provenance. Record count is not trade readiness.

## Independent limitations remain

The original 20 November audit also reports 229 unverified circuit histories
and 34 unresolved price-adjustment/event checks (overlapping populations).
All 495 Upstox corporate-action requests had returned records; these counts
are not a recurrence of the missing-token failure. Static NSE NO BAND reports
cannot establish a flexing dynamic-band history, and known split/bonus or
unclassified capital events do not prove raw historical prices are adjusted.
These checks stay blocked. Fewer than 260 completed daily bars also remain
ineligible for Swing; no missing pre-listing history is invented.

The saved Nifty 500 regime is RISK-OFF because SMA50 is below SMA200.
Recovering sectors cannot authorize a BUY while that gate remains closed.

Primary source references:

- [Upstox company profile](https://upstox.com/developer/api-documentation/get-company-profile/)
- [Upstox rate limits](https://upstox.com/developer/api-documentation/rate-limiting/)
- [NSE dynamic operating ranges](https://www.nseindia.in/static/trade/price-band-operating-range-flex-faqs)

## Validation and rollout

Regression coverage includes recovery after a partial immutable audit, honest
historical visibility, unchanged safety flags, source provenance corruption,
missing/expired credentials, absent sector responses, bounded recovery,
HTTP throttling and later recovery, symlink refusal, and automatic research
refresh only when new evidence appears. Source fixtures are synthetic and
cannot certify strategy performance.

Deploy the validated integrated-branch commit. Recreate only services consuming
these changed modules, preserve all volumes and original ledgers/research files,
then collect genuine sectors and rerun Swing research through the existing
research-only path. Do not force a trade or an off-cycle positional scan.

The initial full Windows suite also exposed an independent test-harness issue:
restoring an environment with empty `GIT_CONFIG_VALUE_*` entries removes them
from the native Windows child environment while retaining their declared count.
The vendored-source LF attribute test then failed with Git exit 128 across its
16 path subtests. A minimal reproduction returned 0 before restoration, 128
afterward, and 0 with the complete environment passed explicitly. The test now
passes that complete mapping to Git; vendored files, attributes, credentials
and trust settings are unchanged. No test is skipped to hide this failure.

Final native Windows gate: 1,772 tests ran in 194.646 seconds, OK with 20
skipped and no failures/errors. Focused recovery tests: 15 run, one Windows
symlink-privilege skip; Stage 2: 62 passed; Stage 3: 58 passed; credential wiring:
7 passed; vendored-source integrity gate: 13 passed. Compile, CLI help and
`git diff --check` passed. The recovery symlink test must run on Linux too;
a Linux pass does not certify unavailable Windows symlink privilege.

Affected runtime consumers are `positional_evidence`, `universe`, `overnight`,
`swing_monitor`, `positional_monitor`, `intraday_orb_preselect`, `scanner`, and
`paper`. They share the changed audit reader directly or through entry checks.
Update these consumers together after the Docker test gate so research cannot
accept a recovered sector while an old BUY checker still sees it missing.
Other services do not require replacement. Rollout receipts and genuine
provider results are retained privately under the VM diagnosis directory.

The production research-only verification caught the second stale checkpoint:
its original COMPLETE fast path returned before screening the recovered sectors.
Regression tests now exercise the real checkpoint (not only the outer scheduler),
verify a new Gemini screen without refetching prices or changing ledger bytes,
and verify an unchanged legacy screen remains cached.
