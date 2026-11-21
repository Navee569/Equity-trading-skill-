# Dated stock evidence recovery — 21 November 2026

This change repairs Gemini evidence processing. It does not change entry signals,
thresholds, allocation, risk limits, portfolio identities, or PAPER_ONLY.

## Root causes and repairs

- The old circuit adapter understood static price bands only. NSE's exact dated
  PR archive also contains `bhDDMMYYYY.csv`, documented by its own `readme.txt`
  as the list of securities that hit their price bands during that session.
  The new reader validates the archive, member dates, schema and traded-price
  coverage. Missing reports or stock rows remain unknown. Upper/lower touches
  in one session count once. The 126-, 120- and five-session windows stay separate.
- Current ticker names and EQ-only history lost legitimate earlier cash records.
  Exact dated NSE security masters bind historical symbols and EQ/BE/BZ series
  to the current instrument's ISIN. No name guessing, different-ISIN parent
  history, or pre-listing candles are accepted. Four parallel requests bound
  initial backfill; immutable raw files make later checks incremental.
- Corporate-action collection previously discarded usable split/bonus ratios.
  The new collector corroborates NSE purposes with Upstox event dates, types and
  exact ratios, then reconstructs 260 candles from official *raw* NSE OHLCV.
  Prices and volumes receive reciprocal factors before each ex-date. Original
  provider candles and ledgers stay unchanged; existing adjusted broker history
  cannot be adjusted a second time. Ordinary buyback record dates do not change
  every shareholder's share count or require artificial candle rescaling.
- Gemini Swing, Positional and ORB research consume the verified candle view.
  Gemini EOD monitoring uses it too, with the existing position-factor fallback
  retained when a recovered view is absent. Legacy candle/position policies stay
  unchanged. Fresh provider marks must agree with the recovered official close.
- Current official NSE listing dates distinguish a genuine short listing history
  from an unexplained retrieval gap. The 260-observation rule is unchanged.
- Additional evidence is appended beside the original audit, bound to its SHA256,
  with dated raw-source checksums and actual capture times. Earlier replay clocks
  cannot see later recovery. Research checkpoint revisions include new evidence.
  Per-stock source diagnostics identify each remaining false evidence flag.

## Genuine source validation

All 260 exact dated NSE PR archives were downloaded and retained. Authenticated
Upstox corporate-action collection uses the existing private read-only secret.
The original 20 November eligibility audit is preserved byte for byte.

Before: 229 unverified circuit histories; 34 unverified adjustment histories.
The completed source recovery verifies 491 circuit histories and recovers 28
price histories. The four remaining circuit gaps are VAML, VEDPOWER, VISL and
VOGL: their listing age cannot supply 126 genuine prior cash sessions. Overall,
485 records have all source flags verified; that is not a count of trading
signals. Six corporate valuation cases remain explicitly unresolved below.
Final research results are recorded in private validation receipts.

All 18 short broker histories begin on the dates in the genuine NSE listing
master. Their insufficient listing age remains an entry-eligibility restriction.

## Remaining evidence requirements

The following events cannot be made safe by setting a positive boolean:

| Stock | Known event | Remaining requirement |
|---|---|---|
| ADANIENT | Rights, 17 November 2025 | Complete corroborating event and verified historical adjustment |
| HEGAM | Demerger, 7 September 2026 | Complete corroborating event and verified demerger valuation adjustment |
| HINDUNILVR | Demerger, 5 December 2025 | Complete corroborating event and verified demerger valuation adjustment |
| VEDL | Demerger, 30 April 2026 | Complete corroborating event and verified demerger valuation adjustment |
| NATCOPHARM | Rights, 1 October 2026 | Verified rights valuation/adjustment evidence; split/bonus math is insufficient |
| OLAELEC | Rights, 13 October 2026 | Verified rights valuation/adjustment evidence; split/bonus math is insufficient |

NSE reports these events. The corresponding Upstox event sets disagree or the
required valuation adjustment is unsupported. These six remain explicitly
blocked. Real quote outages, expiring credentials, risk limits, market schedules
and duplicate-order checks must also continue to block unsafe paper entries.
This change cannot promise that every future non-entry is a failed price signal.

## Validation and preservation

The new focused regression module covers archive schema/date/scope, missing rows,
provider outages, historical identity, ratio disagreement, independent circuit
windows, exact share factors, immutable originals, corrupt evidence, replay
cutoffs and restart/retry behavior. Synthetic fixtures verify code behavior;
they do not certify real strategy performance.

Final native Windows suite, Linux image tests, Compose validation, deployment
SHA, independent account reconciliation, original-source hashes and research
results are retained in the private deployment receipts. Only affected services
are recreated; no VM restart, volume deletion, account reset, forced buys or
out-of-schedule positional research is part of this repair.

Native Windows validation: `python -m unittest discover -s tests -v` using
Python 3.11: **1,824 tests, 20 skipped, zero failures/errors**, 240.589 seconds.
The final focused recovery module has **52 passing tests**. Syntax compilation
and `positional_eligibility_auto --help` pass. The skipped Windows symlink test
remains skipped; the equivalent Linux path is validated in the image tests.

The development validation batch is retained, with an append-only availability
marker preventing its initial job-start timestamps from being used as completed
source capture times. Later circuit improvements create new immutable carriers;
retries neither overwrite old proof nor let an earlier replay see future data.
## Follow-up: known closed days and monthly schedule

The production readiness check exposed a second independent bug in
`market_scanner.trading_day`: during weekday trading hours on an actual Saturday,
the missing-live-proof guard ran before the known-weekend exclusion. This caused
`is_month_end` for the preceding Friday to raise
`MONTH_END_CALENDAR_UNVERIFIED` while trying to skip the Saturday.

Known closed days now return their calendar reason after authenticated
special-session proof is checked. A published special session without matching
live proof still reports unverified, and an ordinary weekday still requires its
live proof. No session hours, order timing, or trading-day admission is extended.
Five focused regression cases cover the weekend, month-end iteration, ordinary
weekday outage, confirmed special session, and unconfirmed published special
session. Final full-suite and exact deployment results are in the private receipt.
Final calendar-follow-up native Windows validation: **1,829 tests, 20 skipped,
zero failures/errors**, 263.820 seconds. All five new closed-day/special-session
regressions pass. Python syntax compilation also passes.
