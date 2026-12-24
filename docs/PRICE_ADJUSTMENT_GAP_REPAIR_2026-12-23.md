# Point 5: seven price-adjustment gaps

Status: PARTIAL. Local source repairs and a calculation using genuine retained
NSE/Upstox responses are complete. No production eligibility recovery proof was published,
no production flag was changed, and no regression suite was executed. Points
1–4 remain uncommitted and deliberately await their requested validation gate.
This document does not certify any production fix.

## Source repairs

- Match NSE and Upstox capital events by both ex-date and event kind. A genuine
  same-day split and bonus may compose only when both numerical ratios agree.
  Missing, duplicate, additional or contradictory provider events still block.
- Use one strict provider ex-date parser for classification and ratio matching.
  Conflicting explicit ex-dates fail closed; expiry is only the existing fallback
  when no explicit ex-date exists. Another year's event cannot prove this ratio.
- A capital event exactly on the first actual session has no earlier candle in
  that scoring window to rescale. Recovery now excludes that boundary event from
  factor requirements only after checking actual report boundaries, unique
  ordered dates, stock-row presence and report/bar date agreement. A false later
  cutoff or mismatched candle fails closed. Existing 260-session, original-archive
  hash, identity, capture-time and future-event blackout gates remain in force.
  This is a price-history calculation rule; it does not waive event risk rules.
- Recovery retry summaries now carry an algorithm revision. A failure cached by
  the older algorithm cannot suppress the first attempt with this repaired code.
  Normal same-revision retry throttling remains in place.

## Genuine source calculation, as of 23 December 2026

The actual last 260 Upstox Nifty 500 benchmark sessions span 5 December 2025 to
23 December 2026. Existing original NSE PR ZIP archives were parsed read-only
for those exact sessions. Current authenticated Upstox corporate-action replies
and the original NSE action response were retained privately with hashes.
No changed source was deployed or executed inside the production container.

| Stock | Result using retained genuine data | Remaining requirement |
|---|---|---|
| CAMS | 260 actual bars accepted unchanged; split is exactly the first session | Full local recovery-overlay and integration regression checks are deferred; this does not certify its missing older-window ratio proof |
| HINDUNILVR | 260 actual bars accepted unchanged; demerger is exactly the first session | Same deferred integration checks; a longer history spanning pre-event bars still requires genuine valuation proof |
| BOSCHLTD | Local recovery and the existing eligibility loader now pass with all 260 original archive hashes verified; split 5 and bonus 4 compose to 20 | Regression and production validation remain deferred; the dated original audit retains INE323A01026 and the action response is separately bound to INE323A01034 through pinned NSE evidence |
| HEGAM | Follow-up genuine Windows recovery now verifies all 260 raw NSE sessions through dated same-ISIN masters; zero missing sessions | Genuine demerger valuation/adjusted history remains required. No positive adjusted-price flag was set; regression and production validation remain deferred |
| NATCOPHARM | Genuine rights event is identified; adjustment remains blocked | Authoritative price-adjustment factor or verifiable adjusted series for the 1 October 2026 rights event, including entitlement terms |
| OLAELEC | Genuine rights event is identified; adjustment remains blocked | Authoritative price-adjustment factor or verifiable adjusted series for the 13 October 2026 partly-paid rights event, including payment/call terms |
| VEDL | Genuine demerger identified; adjustment remains blocked | Authoritative demerger-adjusted series or valuation evidence for 30 April 2026 |

NATCO/OLA subscription ratios, tax-cost allocation, resulting-company share
ratios, and ex-day opening-price gaps are not historical price-adjustment proof.
None was converted into a fabricated factor. An old CAMS summary retains a
response hash but not its original ratio-bearing response; that missing response
was not reconstructed.

Official identity and action references:

- [BOSCH dated ISIN change](https://nsearchives.nseindia.com/content/circulars/CML78084.pdf)
- [BOSCH split/bonus adjustment](https://nsearchives.nseindia.com/content/circulars/FAOP78078.pdf)
- [CAMS dated ISIN change](https://nsearchives.nseindia.com/content/circulars/CML71534.pdf)
- [OLA partly-paid listing terms](https://nsearchives.nseindia.com/content/circulars/CML77272.pdf)
- [Upstox corporate-action endpoint](https://upstox.com/developer/api-documentation/get-corporate-actions/)

## Retained results and checks

Ignored local evidence folder:
`trader/simulations/adjustment-audit-20261223/`.
Private VM evidence copies are outside the application checkout at
`/home/navinaveen569/equity-adjustment-audit-20261223/raw/`.
Original production paper accounts, staged trades, settings, volumes and dated
base audits were not modified. Remote activity read sources and created separate
private scratch evidence copies only.

- `raw/seven-260-nse-sessions.json`: 289365 bytes, SHA-256
  `48bbec7b313142c72438fc67c464c5f070432412d0aa13b18849176af0596c76`.
- `raw/BOSCHLTD-260-nse-sessions.json`: 95483 bytes, SHA-256
  `05063708ef92c3fcf8d5ebc48a903f26f13a5a88fbfacbd73800aca10b468e02`.
- `genuine-calculation-results.json` records per-stock results. The diagnostic
  script checks the NSE raw response hash, actual benchmark/report dates,
  retained 260-session candles, numerical factors and input non-mutation.
  It does not publish a proof or clear an eligibility flag.
- Executed locally with Windows Python 3.11:
  `$env:PYTHONPATH = (Get-Location).Path` followed by
  `& 'C:\Users\prave\AppData\Local\Programs\Python\Python311\python.exe' trader/simulations/adjustment-audit-20261223/verify_genuine.py`.
  Exit 0. CAMS/HUL calculation passed; BOSCH new-ISIN diagnostic passed; the
  five production-identity/evidence cases remain blocked as listed above.
- Added `tests/test_price_adjustment_gap_repair.py`: 18 deferred regression
  methods covering compound events, mismatches, duplicates, window boundaries,
  missing rows, date selection and provider failure. Not executed by request.
- Syntax parsing passed for all 20 changed/new Python files. `git diff --check` passed. Editor diagnostics were unavailable from the tool integration. These are the only additional local checks;
  their results must be recorded separately from regression execution.

No commit, push, regression-suite run, deployment, restart, forced order or
paper-ledger mutation is part of this work. Point 5 must remain open.
## Follow-up on 24 December: BOSCH identity repair and four source blockers

`positional_action_identity.py` now supports the explicitly reviewed BOSCH
transition. It requires all three original sources, pinned to their actual
SHA-256 digests: CML78084.pdf, the 21 December NSE security file proving the
old ISIN, and the 23 December security file proving the new ISIN. The matching
official split event and effective date are required. Other ticker/ISIN pairs
are never inferred. Missing, altered, ambiguous or prematurely used evidence
fails closed. Returned proof data is copied so callers cannot mutate the
reviewed source registry accidentally.

Corporate-action queries use the corroborated new ISIN while the original
membership/audit ISIN remains unchanged. The adjustment calculator requires
and validates the transition proof whenever the provider ISIN differs. Proof
consumption and reuse of archived factors revalidate the original evidence.
The source retry algorithm revision is now 3, so an earlier cached failure
cannot hide this repair. No membership, holdings, orders or policy is rewritten.

Price recovery also uses the established dated same-ISIN security resolver for
its full 260-session window, rather than using identity resolution only for
126-session circuits. Missing exact masters/rows still remain unknown. Each
price proof verifies its 260 original archive hashes before publication and
checks that the original base audit bytes did not change during generation.

### Executed genuine-data checks (not a regression suite)

1. Windows command, with repository root on PYTHONPATH:
   `& 'C:\Users\prave\AppData\Local\Programs\Python\Python311\python.exe' trader/simulations/adjustment-audit-20261223/verify_bosch_identity.py`
   Exit 0. An isolated copy of the original 496-stock dated audit plus all 260
   original NSE ZIPs was used. Recovery passed through the existing eligibility
   loader. Original audit ISIN and bytes remained unchanged. Only the isolated
   recovery overlay was written. The resulting JSON is
   `bosch-isolated-recovery-results.json`.
2. Windows command:
   `& 'C:\Users\prave\AppData\Local\Programs\Python\Python311\python.exe' trader/simulations/adjustment-audit-20261223/verify_unadjusted_histories.py`
   Exit 0. Fresh authenticated Upstox histories returned all 260 sessions for
   NATCOPHARM, OLAELEC, VEDL and HEGAM. Last-cum-session OHLCV matches the original
   unadjusted NSE archive exactly for every one. The provider did not supply an
   already-adjusted series for these events. Results and response hashes are in
   `four-unadjusted-history-results.json`.

| Stock | Event date | Last-cum date | Upstox close = original NSE raw close | Remaining input |
|---|---|---|---|---|
| NATCOPHARM | 2026-10-01 | 2026-09-30 | 827.50 | Applicable authoritative rights adjustment/validated adjusted series |
| OLAELEC | 2026-10-13 | 2026-10-12 | 35.68 | Applicable partly-paid rights adjustment/validated adjusted series including call terms |
| VEDL | 2026-04-30 | 2026-04-29 | 773.60 | Applicable demerger valuation/validated adjusted series |
| HEGAM | 2026-09-07 | 2026-09-04 | 728.25 | Applicable demerger valuation/validated adjusted series; full dated NSE symbol-chain validation subsequently passed |

Official NSE index notices describe special pre-open/index treatment for HEG;
they do not provide the required adjusted stock OHLCV series:
https://www.niftyindices.com/Press_Release/ind_prs03092026.pdf
The general NSE derivatives rights formula is not an event-specific certified
cash-equity adjustment. It was not applied as a substitute for missing evidence.
The OLAPP listing notice confirms partly-paid shares, so treating that rights
issue as an ordinary fully-paid split would be wrong.

A bulk scratch copy of historical NSE files exceeded the container's bounded
temporary filesystem. It was removed strictly within the newly created scratch
folder. A subsequent master-only backfill also reached that limit; its downloaded
bytes were retained privately outside the application checkout, and that new
scratch folder was removed. This backfill did not complete and is not accepted
as verified HEGAM history. Original application data was neither deleted nor
changed. The BOSCH genuine archive check ran locally on Windows instead.

The source archive used locally is `genuine-260-price-archives.tar`,
164433920 bytes, SHA-256
`5596be7c84a9286a63803fd7e5546e7f70ee2957915e96f16a7d188a23837782`.
It contains exact original source ZIPs, not recreated candles.

There are now 26 deferred regression methods in
`tests/test_price_adjustment_gap_repair.py`. None was executed. Syntax parsing
and whitespace checks are recorded separately below. No commit, push,
deployment, production eligibility mutation, forced order or restart occurred.

Latest verdict: BOSCH source repair and genuine isolated recovery PASS;
HEGAM/NATCOPHARM/OLAELEC/VEDL remain BLOCKED on the exact original evidence above.
Point 5 overall remains PARTIAL. Regression and operational validation are open.
Final local checks: AST syntax parsing PASS for all 21 changed/new Python files; git diff --check PASS. Editor diagnostics were unavailable from the tool integration. HEAD remains 49be06cc351fe39c81805281b2ff92d50b77340e.

Latest evidence fetch and completed HEGAM 260-session identity recovery are recorded in PRICE_ADJUSTMENT_EVIDENCE_FETCH_2026-12-24.md. All four valuation exclusions remain open.

Release validation update (24 December): the user subsequently authorized regression tests, commit and deployment. Focused tests now ran; see POINT6_MACRO_REPAIR_VALIDATION_2026-12-24.md for exact results and the independently reproduced existing full-suite failures. Earlier NOT RUN/deployment-deferred statements above record the earlier state. The four genuine valuation evidence gates remain OPEN.
