# Remaining four adjustment cases: genuine evidence fetch, 24 December 2026

Status: evidence collection completed for the documented endpoints; no claim
that all four price-adjustment gaps are fixed. Safety exclusions remain active.
No application source was changed during this follow-up fetch. All preceding
uncommitted repairs remain preserved.

## Exact successful requests

At 09:21 IST all four authenticated Upstox corporate-action requests and all four
original NSE-hosted document requests returned HTTP 200. The private receipt
retains exact URLs, capture times, sizes and SHA-256 hashes. No token or request
Authorization header was retained or printed.

| Stock | Authenticated Upstox result | Genuine NSE document fetched | Why it is insufficient for a verified price-history adjustment |
|---|---|---|---|
| HEGAM / INE545A01024 | Only a Dividend event | CML76106, 1 September 2026 | Proves BE-series/call-auction arrangements from 7 September, not a demerger valuation or adjusted history |
| NATCOPHARM / INE987B01026 | Rights Issue 2:21 plus dividends | Issuer's 29 October basis-of-allotment publication | Proves rights issuance; no verified event-specific historical price-adjustment record has been obtained |
| OLAELEC / INE0LXG01040 | Rights Issue 2:25 | Issuer's 7 October rights terms | Confirms partly-paid shares: total 27, application 16.20, later call 10.80; it is not an already-adjusted historical price series |
| VEDL / INE205A01025 | Two Dividend events | CMTR73856, 22 April 2026 | Proves the 30 April special pre-open schedule and conditional price discovery; does not report the final auction outcome or a historical adjustment factor |

The Upstox replies contain `name`, `expiry_date`, `amount`, `ratio` and
`event_details`; none supplies a price-adjustment factor. The rights replies
contain Premium=0.0 alongside descriptive text mentioning premiums of 748
(NATCO) and 17 (OLA). Those zero placeholders must not be interpreted as free
rights or a validated subscription price. Neither Upstox demerger event is
present in these current replies; the NSE events remain authoritative blockers.

The documented Upstox corporate-actions API provides event details, not a
promise of rights/demerger-adjusted OHLCV:
https://upstox.com/developer/api-documentation/get-corporate-actions/
NSE's public equity chart explicitly describes its historical graph prices as
unadjusted for corporate actions:
https://www.nseindia.com/get-quote/equity/INSECTICID/Insecticides-%28India%29-Limited
This is a documented limitation of that chart, not a claim about every NSE data
product or an assertion that an applicable adjustment record does not exist.

The already retained genuine 260-session Upstox replies were compared with
original NSE last-cum OHLCV in the preceding check; all four matched the raw
unadjusted data. Re-fetching raw prices does not itself establish adjustments.
No opening-price ratio, tax allocation, unexplained theoretical factor or
other issuer's derivatives circular has been promoted into verified evidence.

## Retained originals

Local ignored folder:
`trader/simulations/adjustment-audit-20261223/followup-20261224/`.
Private VM host copies, outside the application checkout:
`/home/navinaveen569/equity-adjustment-audit-20261223/followup-20261224/`.

The `receipt.json` SHA-256 is
`577da2fedc63fe57a19b35bc79f18ad73def86dc015133c7d4d4b51dc23191de`.
All eight retained response/document hashes were checked again when copied.

Original primary document URLs:

- https://nsearchives.nseindia.com/content/circulars/CML76106.pdf
- https://nsearchives.nseindia.com/corporate/NATCOPHARM_29102026171312_PaperPublications_BasisOfAllotment.pdf
- https://nsearchives.nseindia.com/corporate/OLAELECTRIC_07102026185359_OutcomeRightsIssueOctober072026.pdf
- https://nsearchives.nseindia.com/content/circulars/CMTR73856.pdf

Local PDF extraction used a reader installed only under the ignored analysis
folder; no project/runtime dependency or VM installation was changed. NATCO's
cover letter extracts correctly, but newspaper pages have broken text/font
mapping; keyword absence there is not accepted as proof of absent terms.
The original PDF remains intact. Other PDFs yielded readable extracted text.

## What would close the remaining valuation cases

An applicable original NSE/Upstox event-specific adjustment record, or a
verifiably adjusted series, must identify the security, event/ex-date, scope,
method, historical price basis and source/capture provenance. Rights evidence
must account for issue price and payment terms; demerger evidence must establish
parent-versus-resulting-entity valuation and any associated capital change.
Any new recovery implementation must consume and validate that actual evidence
before a positive eligibility overlay is generated. Event summaries alone do
not meet the existing price-adjustment verification gate.

BOSCH's earlier genuine isolated recovery remains a separate PASS, subject to
its deferred regression and production validation. CAMS/HUL's first-session
boundary calculation also remains separate. None establishes a PASS for these
four independent events.

No regression suite, commit, push, deployment, restart, production ledger edit,
forced order or safety exemption was performed.
## Additional documented Upstox route checked

The documented V2 historical-candle endpoint (deprecated, not adopted by the
application) was also queried read-only for each ISIN. All four returned HTTP
200 with 247 daily bars for 24 December 2025–23 December 2026, within its
one-year daily request limit. The V3 check retains the full required 260 bars;
the shorter V2 query is diagnostic only, never a substitute scoring window.

Every V2 last-cum OHLCV row agrees with the retained unadjusted V3/NSE row:
HEGAM 728.25, NATCO 827.50, OLA 35.68 and VEDL 773.60 closes. Changing API
version therefore did not provide the missing adjusted history. Exact original
replies and hashes are retained in `*-v2-history.json` and `v2-receipt.json`.

Official route documentation:
https://upstox.com/developer/api-documentation/get-historical-candle-data/

This raises the successful fresh request count to 12: four action replies,
four original documents and four V2 histories. None is being mislabeled as an
applicable verified adjustment record. There is no credential/login failure in
these requests, and another copy of the same token would not supply that record.
## Additional genuine NSE adjustment anchors and circular indices

Six original dated NSE adjusted 52-week high/low CSVs were located and fetched
successfully: effective 23 April, 30 April, 7 September, 1 October, 13 October
and 23 December 2026. Each has an explicit effective-date row, exact six-column
header and a disclaimer specifying bonus, split and rights adjustments. The
original report header and dates were parsed separately from data rows; treating
the disclaimer as the CSV field header is invalid and was not used as evidence.
The report does not state demerger adjustment coverage.

Source example:
https://nsearchives.nseindia.com/content/CM_52_wk_High_low_23122026.csv
Official report scope:
https://www.nseindia.com/all-reports

The retained `adjusted-extremes-results.json` compares these reports to original
NSE daily archives for the *same high date*. This is a real-source calculation,
not a regression test and not an eligibility overlay.

| Stock | Original raw high | Official adjusted-report high | Result |
|---|---|---|---|
| NATCOPHARM, 12 May | 1226.80 | 1214.65 | An adjustment is present, but the precise event factor/method is not supplied by these rounded extrema |
| OLAELEC, 9 June | 49.05 | 49.05 | No historical change shown for this pre-rights anchor; does not certify partly-paid rights adjustment |
| VEDL, 21 April | 795.00 | 795.00 | Pre-demerger high remains raw; report scope does not certify this demerger |
| HEGAM/HEG, 1 September | 753.90 | 753.90 | Pre-demerger high remains raw; report scope does not certify this demerger |

For NATCO, a *diagnostic, unaccepted* candidate formula based on last-cum close
827.50, fully-paid issue price 750 and 2:21 terms gives factor
0.9918560357283593852620517536 and adjusted high 1216.808984631551293839485091.
That does not reconcile to NSE's published 1214.65. Neither that candidate nor
the ratio inferred from a rounded high was promoted to a certified factor.
This discrepancy does not by itself establish which data source/method is at
fault; the actual applicable event-level record is needed to reconcile it.

The dated official circular API was queried directly, avoiding reliance only
on search-engine indexing. Original JSON responses retain all 327, 250, 381 and
281 circular records in their respective NATCO, OLA, HEG and VEDL date windows.
Relevant titles concern MWPL/SLB limits, rights-entitlement listing, symbol/series
changes and VEDL derivatives settlement/reintroduction. Four additional original
VEDL circular PDFs were fetched and read:

- https://nsearchives.nseindia.com/content/circulars/FAOP73962.pdf
- https://nsearchives.nseindia.com/content/circulars/FAOP73857.pdf
- https://nsearchives.nseindia.com/content/circulars/CMPT73926.pdf
- https://nsearchives.nseindia.com/content/circulars/CMPT73864.pdf

They expire existing derivatives contracts and describe subsequent contract
setup/settlement or margin changes. Their titles containing "Adjustment" do not
make them a historical cash-equity price-adjustment factor. No such substitution
was made. Separate attempts to read the old public historical/cm/equity route
returned HTTP errors; those failed attempts do not prove the data does not exist
on another route.

The originals and their receipts are retained privately with the earlier
responses. No credentials, production state or affirmative adjustment flag was
written as part of these checks.
## Completed HEGAM raw history recovery

The isolated Windows recovery completed successfully. All 260 sessions from
5 December 2025 to 23 December 2026 are now present under the same genuine ISIN,
INE545A01024, through the existing dated NSE identity resolver. It validated
196 required historical security-master originals plus all 260 original price
archives, including the previous-day source where required for the rename.
There are zero missing sessions. Five truncated files from the interrupted
scratch export were rejected and replaced through normal original-source
collection; none was treated as evidence.

Executed Windows command, with repository root on PYTHONPATH:
`& 'C:\Users\prave\AppData\Local\Programs\Python\Python311\python.exe' trader/simulations/adjustment-audit-20261223/recover_hegam_identity.py`
Exit 0. It used the established resolver and original-source hash validator.
Result: `RAW_IDENTITY_HISTORY_VERIFIED`, 260/260, history SHA-256
`435c284fdf2347c1b4db0914dd969b006d293e0db8a1377ef731f23c292d18a5`.

The result and original sources are retained locally in
`hegam-identity-recovery-results.json`, `HEGAM-verified-identity-history.json`
and `isolated-hegam-history/`. This closes the raw history/dated symbol-chain
subproblem only. It deliberately retains adjusted_prices_verified=false.

## Final genuine-input evaluation

Executed Windows command:
`& 'C:\Users\prave\AppData\Local\Programs\Python\Python311\python.exe' trader/simulations/adjustment-audit-20261223/check_remaining_genuine_blocks.py`
Exit 0. It evaluated the new real Upstox replies against the original NSE event
records and the now-complete genuine histories. No synthetic fixture or
regression suite was executed. All four retain the applicable safety exclusion:

| Stock | Genuine sessions available | Remaining actual reason |
|---|---|---|
| HEGAM | 260, dated NSE identity chain also verified | DEMERGER_VERIFIED_PRICE_ADJUSTMENT_REQUIRED |
| NATCOPHARM | 260 | RIGHTS_VERIFIED_PRICE_ADJUSTMENT_REQUIRED; the candidate factor also fails reconciliation with the official adjusted high |
| OLAELEC | 260 | RIGHTS_VERIFIED_PRICE_ADJUSTMENT_REQUIRED; applicable partly-paid adjustment remains unverified |
| VEDL | 260 | DEMERGER_VERIFIED_PRICE_ADJUSTMENT_REQUIRED |

The record is `followup-20261224/remaining-genuine-blocks.json`. No price-factor
certification was obtained. Actual evidence fetch and the HEGAM history repair
are complete; the requested four valuation-gap closures are NOT complete.
There is no factual basis to mark them PASS or to weaken their existing guard.

Remaining unavailable input: the applicable original NSE/Upstox adjustment
factor/method or an independently verifiable adjusted daily series for each of
these exact four events. The successful raw/action API responses are not that
input. With such an original record, recovery implementation and genuine-data
verification can proceed; an assumption or a different token cannot replace it.
## Further NATCOPHARM investigation: numerical mismatch explained, method open

Four additional original NSE adjusted-extrema reports, effective 25, 28, 29 and
30 September 2026, retain high 1226.80 and low 789.00. The report effective
1 October changes them to 1214.65 and 781.19. Original copies and hashes are in
`natco-pre-event-receipt.json`. The transition is on the stated ex-date rather
than an unexplained change several days earlier.

The last-cum close 827.50 was rechecked against the original 30 September NSE
price row. The rights ratio 2:21 and issue price 750 give a theoretical price
820.7608695652173913043478261 and inverse factor 1.008210833002251357436101179.
Rounding that inverse factor to two decimals, 1.01, reproduces BOTH published
summary values after cent rounding:

- 1226.80 / 1.01 -> 1214.65.
- 789.00 / 1.01 -> 781.19.

This numerically reconciles the summary discrepancy under a rounding hypothesis.
The earlier full-precision-versus-summary difference does NOT establish a bad
Upstox price, wrong NSE value or wrong rights terms. NSE's actual rounding
method for this report has not been obtained, and this observation alone does
not certify a full daily-history adjustment factor. No backend verification
standard or exclusion was weakened.

The raw low 789.00 was independently confirmed in the original NSE archive:
https://nsearchives.nseindia.com/archives/equities/bhavcopy/pr/PR300925.zip
SHA-256 `7908cb66063bfa344f6f79be228c00eea56d77171ceda163278c38eaeb499aa3`.
Its exact legacy member is `Pd300925.csv`. The newer full-report parser rejects
this archive's older mixed-case/six-digit filenames; an isolated original-price
row inspection was used for this diagnostic only. No circuit count or recovery
flag was accepted from that inspection. Original bytes remain retained.

The V3 historical endpoint documentation was rechecked and exposes no documented
adjusted-history selector or event-factor response. The backtesting overview
also did not identify an adjustment-record route. This is a statement about the
routes actually inspected, not every possible Upstox service.
A narrowly scoped check of existing NSE/Upstox correspondence found no matching
provider-issued adjustment record outside marketing newsletters. No message or
support request was sent and no email/account setting was changed.

Current outcome remains:

- NATCOPHARM: summary mismatch numerically explainable; applicable documented
  adjustment method/factor or verified adjusted series still required.
- OLAELEC: applicable partly-paid rights adjustment still required.
- VEDL and HEGAM: applicable demerger valuation/adjusted history still required.
- HEGAM's completed 260-session raw identity/history recovery remains valid.

The requested complete four-stock closure is blocked on these unavailable
provider/exchange records. Reusing a raw response or treating the inferred 1.01
as a provider-issued factor would not meet the user's no-bypass requirement.
No new application source change, regression execution, commit, push, deployment
or production account modification occurred during this further investigation.
A guarded original-valuation recovery path has since been added locally. See VALUATION_RECOVERY_IMPLEMENTATION_2026-12-24.md for its source contract, actual checks and limits. No valuation certificate has been registered; all four actual exclusions remain active.

Release validation update (24 December): the user subsequently authorized regression tests, commit and deployment. Focused tests now ran; see POINT6_MACRO_REPAIR_VALIDATION_2026-12-24.md for exact results and the independently reproduced existing full-suite failures. Earlier NOT RUN/deployment-deferred statements above record the earlier state. The four genuine valuation evidence gates remain OPEN.
