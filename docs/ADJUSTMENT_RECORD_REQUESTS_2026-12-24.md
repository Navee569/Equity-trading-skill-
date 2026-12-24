# Provider requests for the four remaining adjustment records

Status: prepared locally for review; NOT SENT. No provider response or ticket
number exists for these requests yet. No adjustment record has been fabricated.

Official recipient verification, checked 24 December 2026:

- Upstox support: support@upstox.com — https://upstox.com/contact-us/
- NSE Data & Analytics: marketdata@nse.co.in — https://www.nseindia.com/nse-data-and-analytics/contact-us

These are technical data inquiries for private paper research, not trading
instructions, regulatory complaints or authorization to buy a subscription.
No token, login credential, account ledger, PAN or account identifier is included.

## Request 1 — Upstox API/data team

To: support@upstox.com
Subject: Request corporate-action adjustment records / documented adjusted-history route for four NSE securities

Hello Upstox Support,

Please route this inquiry to the developer API/market-data team. I use your
read-only data for private, paper-only research and need to verify historical
price adjustments for these NSE cash-equity events:

| Security | ISIN | Ex-date | Event |
|---|---|---|---|
| NATCOPHARM | INE987B01026 | 2026-10-01 | Fully-paid rights, 2:21; issue price INR 750 |
| OLAELEC | INE0LXG01040 | 2026-10-13 | Partly-paid rights, 2:25; total INR 27, application INR 16.20, later call INR 10.80 |
| HEGAM, previously HEG | INE545A01024 | 2026-09-07 | Graphite-business demerger and associated scheme; this is the continuing parent security |
| VEDL | INE205A01025 | 2026-04-30 | Demerger |

The endpoints inspected are:

- GET /v2/fundamentals/{isin}/corporate-actions
- GET /v3/historical-candle/NSE_EQ%7C{isin}/days/1/{to}/{from}
- GET /v2/historical-candle/NSE_EQ%7C{isin}/day/{to}/{from}

Authenticated requests succeed. The action replies contain rights terms for
NATCOPHARM and OLAELEC but no price-adjustment factor; current HEGAM and VEDL
replies contain dividends without the demerger event. The daily bars match
original unadjusted NSE last-cum OHLCV at the four event boundaries. This is not
a login or order-execution problem.

Please provide either:

1. Your original event-level adjustment records for these securities, including
   factor direction, full precision, effective dates, price-adjustment method,
   rounding rules and treatment of volume/share quantities; or
2. A documented API/export for verified adjusted daily OHLCV covering
   2025-12-05 through 2026-12-23, identifying which corporate actions it adjusts,
   the historical adjustment basis and its as-of/publication provenance.

For OLAELEC, please explicitly document how unpaid calls and the partly-paid
security affect the parent history. For HEGAM and VEDL, please identify the
parent valuation basis and treatment of the resulting entities/other capital
changes. A bonus/split share ratio alone cannot verify these events.

There is also a NATCOPHARM precision question. NSE's adjusted-extrema file
changes the pre-event high/low from 1226.80/789.00 to 1214.65/781.19 effective
1 October. With last-cum close 827.50 and the 2:21 at 750 terms, the theoretical
inverse factor is 1.008210833002251357436101179. Rounding it to 1.01 and dividing
both old extrema reproduces NSE's reported extrema. This is an unconfirmed
rounding explanation, not a claimed adjustment certificate. Please confirm
the applicable price-history method and whether that summary's precision is
appropriate for daily-bar back-adjustment.

Public references:

- https://nsearchives.nseindia.com/content/CM_52_wk_High_low_30092026.csv
- https://nsearchives.nseindia.com/content/CM_52_wk_High_low_01102026.csv
- https://nsearchives.nseindia.com/corporate/OLAELECTRIC_07102026185359_OutcomeRightsIssueOctober072026.pdf
- https://nsearchives.nseindia.com/content/circulars/CML76106.pdf
- https://nsearchives.nseindia.com/content/circulars/CMTR73856.pdf

Please confirm whether these adjustment records are available through my
existing read-only API access. If not, identify the appropriate data product
or escalation route. If additional paid access is necessary, please provide
coverage, sample schema and a quote; this inquiry does not authorize a purchase.
A written confirmation of any unsupported event or unavailable record would
also help us keep those research cases safely excluded.

Thank you.

## Request 2 — NSE Data & Analytics

To: marketdata@nse.co.in
Subject: Request authoritative corporate-action adjustment data and rounding methodology — four NSE cash-equity events

Hello NSE Data & Analytics,

I am conducting private, paper-only research. Please identify the authoritative
data product or original records needed to verify historical cash-equity price
adjustments for the following events:

| Security | ISIN | Ex-date | Event |
|---|---|---|---|
| NATCOPHARM | INE987B01026 | 2026-10-01 | Rights 2:21, fully-paid issue price INR 750 |
| OLAELEC | INE0LXG01040 | 2026-10-13 | Partly-paid rights 2:25, total INR 27; INR 16.20 on application and INR 10.80 later |
| HEGAM / former HEG | INE545A01024 | 2026-09-07 | Demerger and associated scheme, continuing parent security |
| VEDL | INE205A01025 | 2026-04-30 | Demerger |

We have genuine original NSE daily price archives and relevant public action,
listing and special pre-open circulars. The continuing HEGAM identity has been
traced through dated NSE security masters for all 260 required sessions. We
still need the applicable valuation/adjustment evidence; we are not treating
an opening-price gap or a tax-cost allocation as a verified price-history factor.

Please provide, or identify how to obtain:

- Event-level price-adjustment factors, their direction and full precision,
  effective dates, method version and publication/as-of provenance; or a
  verified adjusted daily OHLCV series for 2025-12-05 through 2026-12-23.
- Separate treatment of price adjustments and volume/share quantities.
- Applicable partly-paid rights/call treatment for OLAELEC.
- The final applicable parent valuation/price-discovery records and method for
  the HEGAM and VEDL demergers, including relevant associated capital changes.
- Whether any identified product covers these exact four historical events.

Please also clarify the NATCOPHARM adjusted 52-week extrema methodology:

- Effective 30 September 2026: high 1226.80 dated 12 May 2026, low 789.00 dated
  30 September 2025.
- Effective 1 October 2026: high 1214.65 and low 781.19 for those same dates.
- Original NSE last-cum close on 30 September 2026: 827.50.
- The 2:21 at 750 terms imply theoretical inverse factor
  1.008210833002251357436101179. Rounding it to 1.01 reproduces both published
  adjusted extrema after cent rounding. Please confirm whether this is the
  official calculation/rounding rule, and whether the same factor is valid for
  full daily historical OHLCV rather than only the extrema report.

The observed numerical match is a hypothesis; we have not assumed it is your
published method or cleared any verification exclusion on that basis.

Public source references:

- https://nsearchives.nseindia.com/content/CM_52_wk_High_low_30092026.csv
- https://nsearchives.nseindia.com/content/CM_52_wk_High_low_01102026.csv
- https://nsearchives.nseindia.com/archives/equities/bhavcopy/pr/PR120526.zip
- https://nsearchives.nseindia.com/archives/equities/bhavcopy/pr/PR300925.zip
- https://nsearchives.nseindia.com/content/circulars/CML76106.pdf
- https://nsearchives.nseindia.com/content/circulars/CMTR73856.pdf

Please provide the relevant records/method documentation or the appropriate
contact/product route. If this requires licensed access, please first provide
the historical coverage, sample schema and quotation. No subscription purchase
or activation is authorized by this inquiry.

Thank you.

## Handling provider replies

Preserve original replies/files privately with their source, received/publication
time and hashes. Validate security identity, event date, factor direction,
precision and complete historical coverage. A response describing only generic
adjustment theory or another security is insufficient. A quote or subscription
confirmation does not itself verify any of the four events.

All four valuation gaps remain open pending applicable evidence and subsequent
local source integration. Do not clear safety flags, change strategies, alter
paper accounts, commit, run regression tests or deploy on the strength of a
pending support request. No messages have been sent.