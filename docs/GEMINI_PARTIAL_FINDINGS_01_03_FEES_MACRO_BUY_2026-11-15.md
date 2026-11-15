# Additional Gemini implementation — partial findings 1–3

**Parent:** `fix/gemini-point7-dashboard-version-risk-comparison-2026-11-15`, `46c0b50f5dea6440c77e46335275362e91c2847f`  
**Working branch:** `fix/gemini-partial-01-03-fees-macro-historical-buy-2026-11-15`  
**Date:** 15 November 2026  
**Scope:** (1) actual Upstox contract-note/IPFT fee verification, (2) annual official RBI/Union Budget schedule refresh, (3) F03/F10 historical BUY evidence for baseline AI/1m and Gemini macro/1m/risk gates.  
**Safety:** Additive paper-only source and standalone read-only audits. No legacy account mutation, changing pending orders, disabling SELL risk controls, live broker routing, container launch, merge or deployment.

## Finding 1 — Original broker contract-note fees and IPFT

Existing `gemini_costs_stage5.py` models NSE cash fees through a versioned 2026 public tariff, with `ipft_bps=0` explicitly awaiting account-specific reconciliation. This branch intentionally **does not retroactively change that immutable cost-policy version** because that would silently revalue real paper fills, legacy orders and simulated position costs.

New `india_trader/gemini_account_contract_note_audit.py` provides:

- A private, strictly read-only audit with an **original** Upstox contract note (PDF or original issuer document) plus a separately reviewed, itemized transcription of that note's actual fill IDs, order IDs, ticker, quantities, price, direction, segment and charge components.
- Original note SHA256 matching, owner-private bounded files, no symlink traversal, chronology, exact note-day order fills, duplicate-fill rejection and a hashed account reference (never raw client account number in output).
- Eight **separately itemized** amounts: brokerage, STT, exchange, SEBI, IPFT, stamp, DP and GST. A total-only match or IPFT hidden inside exchange fees **does not** establish an independently reconciled Upstox tariff. The audit fails closed on missing separate IPFT.
- Uses the same `gemini_costs_stage5.apply_fill` and `reconcile_contract_note` methods to compare the existing immutable public tariff to **real source-backed fills**, not fictitious paper orders. Also performs an independent NSE cash IPFT `₹0.01/crore` (`0.00001` bps) sensitivity, sourced from another Indian broker's publicly disclosed methodology and therefore **not an Upstox account-specific rate**.
- A reproducible, owner-private report including original note bytes SHA, itemization SHA, model fee-book digest, component differences, IPFT sensitivity and explicit flags: broker authenticity not independently certified, original operator transcription still subject to independent review, and **new fee schedule not automatically activated**.

The user still must supply actual broker-issued notes and independently validate that the transcribed lines represent the issuer PDF. Merely attaching a file claiming to be a contract note cannot prove source authenticity. A signed/official broker ledger import or independent finance review must approve a new distinct fee-policy version before any newly placed paper order may use the independently verified rate.

### Example (private file paths only; DO NOT check actual notes into Git)

```bash
python -m india_trader.gemini_account_contract_note_audit \
  --original-note /private/upstox/original-note.pdf \
  --itemized-receipt /private/upstox/explicitly-reviewed-itemization.json \
  --output /private/qa/upstox-f01-note-audit.json
```

Required itemization fields:

```text
schema=1; broker=UPSTOX; account_reference_sha256=<sha256>
note_number=<original issuer note id>; note_date=YYYY-MM-DD
original_contract_note_sha256=<sha256 actual original bytes>
original_contract_note_filename=<original source basename>
source_type=ORIGINAL_BROKER_ISSUED_CONTRACT_NOTE
operator_transcribed_from_original=true
verified_at=<ISO 8601 with timezone>
fills=[{fill_id, order_id, ticker, product I|D, side BUY|SELL,
        timestamp, quantity, price_inr}, ...]
charges={brokerage_inr, stt_inr, exchange_inr, sebi_inr,
         ipft_inr, stamp_inr, dp_inr, gst_inr}
reported_total_fees_inr=<official note>
ipft_disclosure=EXPLICIT_SEPARATE_COMPONENT
```

If Upstox contract notes show IPFT included inside an aggregated exchange
charge, `ipft_disclosure=INCLUDED_IN_EXCHANGE_FEE` intentionally refuses
full itemized-match certification. Separate original issuer evidence is
required; the program must not infer IPFT was zero.

## Finding 2 — Future RBI MPC/Union Budget publication refresh

Old `orb_macro_blackout.py` hard-coded the March 23 2026 RBI MPC annual
schedule (covering April 2026–February 2027) and used a reviewed local
Budget file. Its RBI press URL was outdated.

New `india_trader/orb_macro_official_sync.py`:

- Retrieves the **official RBI monetary policy index** at
  `https://www.rbi.org.in/Scripts/AnnualPolicy.aspx` and discovers the
  latest published annual MPC meeting schedule link on the RBI host.
- Fetches a specific RBI press release, not a generic financial news site,
  and independently parses **six month-ordered** April/June/August/October/
  December/February MPC meetings (including all meeting days). Both official
  year styles, e.g. 2027-2028 and 2027-28, are accepted. Partial/duplicate/
  out-of-fiscal-year schedules fail closed.
- The 2026-27 press link is now the actual official
  `https://www.rbi.org.in/Scripts/BS_PressReleaseDisplay.aspx?prid=62422`.
- Enforces HTTPS official host allowlists, bounded HTML downloads, no
  redirects to untrusted hosts, and no parsing from script/style content.
  Source URL, actual fetched-byte SHA256, observation timestamp and exact
  meeting dates are stored in an atomic, owner-private JSON source cache.
- Budget dates are never guessed as February 1. If an operator configures
  `DAY_TRADER_OFFICIAL_BUDGET_ANNOUNCEMENT_URL` to a **specific published
  official PIB/India Budget announcement**, the refresher extracts one
  unambiguous explicitly published Budget presentation date. If a conflicting
  or missing date exists, the normal 24 Jan–7 Feb conservative BUY denial
  remains intact. No generic web search or news prediction is treated as
  official Budget authority.
- New paper `macro_source` service runs the refresher every 24 hours
  in `compose.yaml`; it is included in both F11 isolated paper workers
  and their process-status contract. It **does not** send orders or execute
  an intraday BUY. Existing protective SELLs do not call this gate.
- The actual `entry_clear` gate reads this cache without network I/O,
  accepts official upcoming fiscal meetings only while cached dates are
  valid, retains initial pinned 2026-27 dates as an explicit fallback,
  and fails closed beyond verified schedules.

Future source publication, remote availability and unannounced extraordinary
MPC decisions are external facts that the code cannot predict. This is a
periodic official-source refresh plus strict source-evidence denial
mechanism, **not** a claim that the RBI/PIB has published any 2027/28 future
schedule or Budget date as of the implementation date.

### Operator examples

```bash
python -m india_trader.orb_macro_official_sync once --root .
python -m india_trader.orb_macro_official_sync run --root . --interval-hours 24
```

The optional official Budget announcement URL may be configured as an
environment variable when officially published. Do **not** put broker
tokens, account numbers or arbitrary external news URLs here.

## Finding 3 — Original historical BUY decision-gate provenance

The earlier F03 replay correctly validated signed source prices and generated
signals but explicitly classified historical intraday BUYs as partially
audited (baseline AI4/next completed 1m/Replay and Gemini final index/macro/
1m/risk checks missing). A best-bid/ask archive alone is insufficient.

Changes:

- `gemini_point3_provenance.py` now supports optional eighth kind
  `ENTRY_DECISION_TRACE` in the **same independently reviewed,
  Ed25519-signed, trust-store anchored archival manifest** as the original
  seven price/corporate/market-source kinds. The original seven are still
  required; signal-only historical research remains compatible.
- `gemini_historical_buy_gate_audit.py` checks per historical `fill_id`,
  profile, strategy/horizon, ticker, order ID, original source packet SHA,
  regenerated source-signal digest, same-session signal/decision/fill
  chronology and the actual F10-signed Level1 quote source.
- Validates a signed, original completed one-minute broker bar, exact
  packet digest, timestamp and freshness. **Baseline only** additionally
  requires the next completed one-minute bar after AI selection to close
  above the breakout high with matching 5m and quote confirmation. **Gemini**
  intentionally keeps fresh one-minute evidence **without** restoring this
  discarded legacy price-above-breakout filter; its verified five-minute
  first-qualified signal and broker quote determine breakout entry.
- For original baseline AI4: checks signed original AI SELECT transcript,
  signal ID, final judge AI4, replay PASS, original source trigger timestamp,
  model decision window and 5-minute TTL.
- For Gemini: recomputes the original 10-second broker bid/ask, spread
  and opening gap gate; checks an original signed macro decision receipt
  (RBI policy-day exclusion, official Budget exclusion, neighboring midweek
  official NSE session state and fresh -1.5% Nifty500 index guard).
- Recomputes arithmetic of a signed pre-fill paper risk record:
  open-position count, cash less pending reservations across sleeves,
  expected fees, symbol/sector limits, nominal/daily risk budgets and actual
  fill price/quantity.
- `audit_replayed_buy_signals` conditionally upgrades a **particular
  intraday BUY** to `SOURCE_SIGNAL_LEVEL1_AND_SIGNED_ENTRY_GATES_MATCHED`
  only when the additional original source exists and passes. Missing
  eighth-kind evidence **does not** change the earlier incomplete audit
  outcome. Contradictory signed decision records hard-fail.
- Even fully matched signed original decision receipts are **not**
  independently verified broker order delivery, reproducibility of a
  nondeterministic AI model, or statistically supported strategy alpha.
  Any fill/replay result remains descriptive until independent broker
  receipt, trading calendar, fee and full sell-causality acceptance.

An eighth-kind normalized source document must follow the original F10
`{schema:1,kind:"ENTRY_DECISION_TRACE",sessions:{YYYY-MM-DD:{
TICKER.NS:[{...trace...}]}}}` and be included with the original raw issuer
file bytes and independently trusted Ed25519 reviewer signature.
Each trace pins its `original_source_packet_sha256` to the raw issuer
receipt SHA from the signed manifest, and includes source-packet-digested
1m, AI4, macro and pre-fill risk records with the exact schema demonstrated
in `tests/test_partial_01_03_fee_macro_buy_proofs.py`.

**No original historical AI outputs, private one-minute feed packets, raw
decision ledgers or broker notes were supplied in this task.** Their
authentication and end-to-end historical BUY acceptance are intentionally
**pending external evidence**, not fabricated source certificates.

## Source files changed or added

1. `india_trader/gemini_account_contract_note_audit.py` (new F01 note audit)
2. `india_trader/orb_macro_official_sync.py` (new official calendar updater)
3. `india_trader/orb_macro_blackout.py` (cache-aware paper BUY restriction)
4. `compose.yaml` (official macro refresher worker; no deployed change)
5. `india_trader/gemini_stage5_parallel_compose.py` (F11 graph compatibility)
6. `tests/test_point5_f11_parallel_workers.py` (graph size update)
7. `india_trader/gemini_point3_provenance.py` (optional eighth signed kind)
8. `india_trader/gemini_historical_buy_gate_audit.py` (new source-bound trace checks)
9. `india_trader/gemini_point3_signal_research.py` (historical BUY audit integration)
10. `tests/test_partial_01_03_fee_macro_buy_proofs.py` (new fixtures)

## Codex delegated acceptance — NOT executed in this session

```bash
python -m compileall -q india_trader tests
python -m pytest -q tests/test_partial_01_03_fee_macro_buy_proofs.py
python -m pytest -q tests/test_orb_macro_stage4.py
python -m pytest -q tests/test_orb_gemini_stage4_broker_ledger.py
python -m pytest -q tests/test_gemini_costs_stage5.py
python -m pytest -q tests/test_gemini_stage5_fee_audit.py
python -m pytest -q tests/test_f01_gemini_paper_fee_integration.py
python -m pytest -q tests/test_point3_f03_f10_signed_historical.py
python -m pytest -q tests/test_point5_f11_parallel_workers.py
python -m pytest -q
docker compose -f compose.yaml config -q
cd frontend && npm ci && npm run build
```

Codex should additionally test:
- real RBI annual index and press-release HTML, download failures and
  untrusted redirects; newly published next-fiscal-year schedule with
  six verified meeting groups; missing annual source and no silent stale
  fallback after expiration;
- Budget announcement URL with false publication text, duplicated dates
  and missing official release; no FEB-1 guessed default;
- genuine Upstox original note with separate IPFT disclosure and matching
  source line items; source-preserving counterfactual model when note shows
  IPFT embedded in exchange fees;
- eighth signed historical source with true original raw packets and
  trusted reviewer; missing baseline AI, stale 1m, forged hash, wrong
  quote, budget policy day, exhausted cash and invalid sector cap;
- existing paper ledger balances, preexisting fee records, open positions,
  legacy policies and protective SELLs remain byte-for-byte unchanged.

## Acceptance accounting

| Finding | Implemented mechanics | Remaining source-based requirement |
|---|---|---|
| 1. Account-specific fees/IPFT | Original-note import workflow, hash-bound itemization, charge-by-charge reconciliation and IPFT sensitivity | **Real original Upstox notes and independent authenticity/field review**; no actual account tariff certified or activated |
| 2. RBI/Budget | Official-source refresh and periodic PAPER worker, cache-bound future schedule, guarded Budget announcement | Actual later RBI/PIB releases and future calendar outage QA; no unpublished Budget date inferred |
| 3. Historical BUY gate | Optional eighth signed original trace, numerical AI/1m/macro/risk checks integrated with F03 signal audit | **Original raw historical decision/AI/1m packets and independent reviewer trust**; no complete past execution or alpha certification |

**Current delivery:** Source modules/tests/docs committed to isolated branch.
Codex and external evidence acceptance still pending; no deployment,
merges, broker orders or paper capital mutation in this task.
