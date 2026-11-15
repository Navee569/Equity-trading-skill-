# Gemini partial findings 7–9: net comparison, market regime, risk display

Date: 15 November 2026. Paper-only implementation branch:
`fix/gemini-partial-07-09-net-regime-risk-2026-11-15`.

Parent: `0777835761710e34e996949f1a6838f64663218c`.

## Transition from findings 4–6

The P04–P06 previous branch contained partial original SELL and capital
source proofs but the signed `NSE_CALENDAR` document's exact schema did
not admit its own holiday list. This branch adds `NSE_CLOSURES` as a
separate optional, individually signed original official-source kind and
requires weekday holiday/closure proof for a structurally complete window.
The chronological capital exporter also now supports original SNAPSHOT-backed
AMEND and EXPIRE events and records previously omitted zero-cash REJECT
events. A rejected never-funded proposal cannot release somebody else's
reservation. The raw-journal crosscheck requires these genuine source rows.

These are **source contracts**, not a substitute for complete real
historical data. Certain historical trailing-stop and special-session
exit decisions still cannot be certified without the original chronological
source observations and policy-state transitions. Do not mark the historical
performance study as complete while such SELLs remain unverified.

## Finding 7 — net after-cost and out-of-sample comparison

The original Stage 5 comparison only calculated a *combined* three-sleeve
marked-equity curve. `gemini_stage5_replay.replay` now emits, for each
baseline/Gemini paper sleeve independently:

- exact session-by-session sleeve cash, mark, equity, source Nifty500 TRI,
  exposure, modeled fees, cumulative turnover and closed flat-to-flat trades;
- the same original signed fill and Level-1 price mechanics as before,
  at 0, 15, 30 and 50 basis points slippage on each side;
- original 2026-03 public model by default, explicitly labeled as a
  counterfactual for historical pre-2026 dates, **not** actual Upstox
  account charges.

`gemini_historical_tariffs.py` adds optional strictly isolated historical
rate models from a separately reviewer-signed `BROKER_TARIFF_HISTORY`
original-source document. Each original effective-dated entry binds its
policy version, account/official tariff receipt SHA, source locator,
publication time, date interval, per-component rates and tax-base review.
Missing historical periods, overlaps, future-published sources and unknown
rates reject the replay. The live tariff policy and previous paper fills
remain unchanged. Signed rates still require independent reconciliation
with actual broker contract notes. Pre-GST historic tax-base interpretation
must be explicitly reviewed; do not certify exact original account fees
from rate tables alone.

`gemini_historical_net_acceptance.assess` produces:

- Nifty 500 **TRI** benchmark return from the preceding completed signed
  session, never from the next session or a price-index substitute;
- independently paired baseline/Gemini net after-modeled-cost returns,
  Sharpe, drawdown, TRI excess and 30-bps stress for each named validation/
  locked OOS period;
- deterministic 1,200-replicate paired *circular block* bootstrap,
  10 trading days per block, Bonferroni simultaneous confidence bounds
  across the six planned strategy/holdout hypotheses;
- explicit false acceptance if any required signed issuer, trading calendar,
  original BUY, SELL, cross-sleeve pending reservation, account fees or
  pre-registered statistical-policy proof is absent;
- actual loss/profit to stop and drawdown remain model projections,
  not expected guaranteed future returns.

The conservative reference acceptance rule is intentionally distinct from
Gemini's original strategy decision rules. It requires positive after-cost
locked return, positive TRI excess, noninferior Sharpe, positive paired
confidence lower bound, 30-bps positive performance and complete signed
OOS sessions. It is a research gate, **not an investment recommendation**.

With the repository's current unsigned/unprovided original account notes
and history, `HISTORICAL_NET_EDGE_NOT_INDEPENDENTLY_CERTIFIED` is the
correct outcome; positive hypothetical return numbers must not override it.
No actual account-specific historical fee schedule, original full issuer
dataset or independently authenticated statistical preregistration was
included by the user in this source-only task.

### Source input form

The optional `BROKER_TARIFF_HISTORY` signed document has the exact shape:

```json
{
  "schema":1,
  "kind":"BROKER_TARIFF_HISTORY",
  "schedules":[{
    "policy":"original-upstox-era-2020",
    "effective_from":"2020-01-01",
    "effective_through":"2020-12-31",
    "broker":"UPSTOX",
    "original_contract_note_or_official_tariff_sha256":"<actual 64hex>",
    "published_at":"2019-12-31T15:30:00+05:30",
    "tax_base_evidence":"GST_FULL_COMPONENT_TAX_BASE_REVIEWED",
    "source_locator":"<original issuer source URI>",
    "exchange_bps":"<issuer rate>",
    "sebi_bps":"<issuer rate>",
    "ipft_bps":"<issuer rate>",
    "gst_pct":"<applicable independently reviewed indirect-tax rate>",
    "dp_sell_inr":"<issuer rate>",
    "brokerage_cap_inr":"<issuer rate>",
    "intraday_brokerage_bps":"<issuer rate>",
    "delivery_brokerage_pct_cap":"<issuer rate>",
    "intraday_stt_sell_bps":"<issuer rate>",
    "delivery_stt_bps":"<issuer rate>",
    "intraday_stamp_buy_bps":"<issuer rate>",
    "delivery_stamp_buy_bps":"<issuer rate>"
  }]
}
```

Placeholder strings are documentation only; they are NOT source data
and will be rejected by the parser. Place actual verified normalized
documents *and original raw issuer bytes* in the usual trust-store
anchored F10 manifest. The independent reviewer key remains outside it.

`NSE_CLOSURES` is a separate signed original-source document:
`{schema:1,kind:"NSE_CLOSURES",sessions:{"YYYY-MM-DD":
{published_at,source_packet_sha256,reason}}}`. Each closure must be
independently verified against a published official NSE holiday/cash
schedule, not inferred from missing five-minute bars.

### Standalone read-only research commands

```bash
python -m india_trader.gemini_point3_signal_research \
  --archive-root /private/signed-source-data \
  --manifest /private/signed-source-data/manifest.json \
  --trusted-reviewers /private/independent-review/trust.json \
  --paper-tape /private/original/replay-evidence.json \
  --output /private/research-2026-source-audit.json

python -m india_trader.gemini_historical_net_acceptance \
  --signed-source-research /private/research-2026-source-audit.json \
  --output /private/research-2026-compact-net.json
```

These are example paths only. Both commands refuse replacement of an
existing output file. The compact report is regenerated independently
from the raw research result, not trusted from a self-attested summary.

## Finding 8 — benchmark and market regime comparison

`gemini_historical_regime_review.snapshot` calls the pinned strategy
pure source functions on the latest signed as-of session:

- **Gemini intraday** — preceding completed Nifty500 SMA50 and India
  VIX 12–24 filter (UPSTOX archival source required).
- **Gemini swing** — Nifty500 close/SMA200, SMA50/SMA200 and VIX 28
  risk-on/off.
- **Gemini positional** — original Nifty500 close vs SMA200.
- **Baseline** — identifies legacy benchmark separately; if original
  legacy regime cannot independently be reproduced, it stays
  `NOT_INDEPENDENTLY_REPRODUCED` rather than borrowing Gemini's rule.

The Compare workspace includes an always-available current paper
strategy-regime table sourced from `/api/overview`, and an independently
sourced historical horizon/profile regime view when an operator supplies
a compact archived result. Missing intraday macro is *not* risk-on.

## Finding 9 — original per-position nominal and emergency risk

The Compare workspace now projects each currently saved paper holding
from the authenticated current overview and displays:

- source ticker, owning strategy, quantity, average acquisition basis,
  original frozen nominal stop and indicative rupee loss;
- original stored catastrophe stop and corresponding separate INR loss;
- remaining modeled entry fees if source-recorded, active exit-policy mode,
  original strategy version, and separately saved trailing threshold;
- explicit unknown when the original paper ledger has no appropriate
  catastrophe/nominal threshold. It does not synthesize a 5-ATR stop
  for an older strategy or conflate a saved nominal stop with an exchange
  guaranteed maximum loss.

These are *threshold exposures*, not worst-case liability: gaps, stale
quotes, lower circuits, unfilled protective exits, taxes and extra
liquidation fees may make actual realised losses worse. A stale current
dashboard snapshot is prominently marked and never treated as
freshly verified execution authority.

## Endpoint and operator configuration

The existing bearer-authenticated, no-store
`GET /api/strategy-comparison` now includes
`historical_net_and_regimes`. It loads only an operator-configured
absolute, size-bounded, non-symlinked local JSON document:

```bash
DAY_TRADER_GEMINI_HISTORICAL_NET_REPORT=/private/research-2026-compact-net.json
```

A browser cannot supply the file path, original raw market evidence,
broker tokens, contract notes or order instructions. The API deliberately
returns modeled-only/no certification even if an operator attempts
to set a forged `status=PASSED` in a local JSON file.

## Codex validation delegated, NOT executed

```bash
python -m compileall -q india_trader tests
python -m pytest -q tests/test_partial_07_09_net_regime_risk.py
python -m pytest -q tests/test_partial_04_06_exit_provenance_capital.py
python -m pytest -q tests/test_point3_f03_f10_signed_historical.py
python -m pytest -q tests/test_point7_dashboard_review.py
python -m pytest -q tests/test_gemini_stage5_replay.py
python -m pytest -q
cd frontend && npm ci && npm run build
```

Additional independent QA should test original signed 2005–2026 tariffs,
pre-GST tax bases, original fee notes, intraday regime broker source,
Nifty500 TRI first-day partition lookahead, cross-sleeve pending
reservations, special-session SELLs, old legacy positions lacking a
catastrophe field, mobile table overflow and 2024/2025 locked OOS
return bounds with adverse slippage.

**Source implementation is added; source-authenticity acceptance and
Codex regression/deployment validation have not been performed.**
Do not merge, deploy, claim real broker profitability, reprice real
accounts or enable live trading from these reports.
