# Gemini partial findings 4–6 — source implementation and Codex handoff

**Date:** 15 November 2026  
**Parent SHA:** `d8d6cb5db5fde0664f1d0cbbc2459df0381252a4`  
**Working branch:** `fix/gemini-partial-04-06-exit-provenance-capital-2026-11-15`  
**Scope:** (4) historical SELL causality, (5) signed source-history coverage and completeness, (6) historical shared-capital BUY reservation lifecycle.  
**Safety:** PAPER_ONLY. Additive original event telemetry and offline historical audits. No real orders, deploy, merge, changes to historical balances, fee-policy migrations or changes to the decision to buy/sell.

## Source-level implementation

### Point 4 — distinguish SELL opportunity from actual historical causal proof

`gemini_point3_exit_audit.audit_sell_causality` still independently generates structural and quote/time-based **potential** exits. Unlike the earlier version, however, that alone no longer authorizes an historical SELL to count as independently reconstructed. The new `gemini_historical_sell_gate_audit.check_exit_trace` requires:

- the original PAPER SELL's exact `fill_id`, `order_id`, profile/horizon/version, position opening timestamp, pre-SELL quantity and entry-signal session;
- a specific original decision packet independently bound to the F10 signed reviewer archive and its retained raw issuer bytes;
- hashes for the original position, exit policy and source observation;
- as-of trigger, decision and execution chronology, with the actual SELL Level-1 quote verified against the same independent archive;
- no reuse of the same signed evidence for two different source fills;
- exact recomputation of the policy threshold for baseline swing initial stop/T1, Gemini intraday 0.6–2% initial bracket and 2R target, Gemini swing initial ATR catastrophe guard and Gemini positional 20% catastrophe guard;
- genuine past-only independent EOD/weekly/monthly SELL proposals with the exact action, session and source reason;
- a signed and separately reconstructible normal intraday 15:05-or-later flattening decision.

A **signed threshold alone is NOT enough** to pass the quote-stop audit. Non-reconstructible baseline AI, T2 sequencing, full Gemini trailing high-water and policy-fee state, or special-session flat time deliberately remain **UNVERIFIED**. They require the actual broker quote stream, policy state transition history and exchange session window evidence. No candle-high substitution or assumed exit fill is allowed.

`auto_paper_broker.LocalPaperBroker` now logs the original *pre-mutation* SELL position/policy snapshot and SHA256 in the same simulated-fill event, so subsequent paper runs retain useful source evidence. Existing paper decision logic is unchanged. Old fills without these records cannot be retroactively certified.

### Point 5 — exhaustive missing-history accounting, not self-attested data

`gemini_historical_archive_coverage.coverage_report` verifies the requested signed source horizon for: point-in-time Nifty500 membership; every signed NSE session; explicit signed official closures (including otherwise-unexplained weekdays); Nifty500/Nifty50/India VIX daily bars; all Nifty500 constituent OHLCV, eligibility and corporate action/none declarations; 5m intraday records; and optional executable Level-1 per constituent session.

The report provides bounded per-reason missing examples and full missing counts. It refuses a historical-complete label when the archive omits official closures or any required source-day observations, even if seven source *categories* and an Ed25519 reviewer signature exist.

The `AuditedArchive` remains responsible for original raw bytes, normalized SHA256 and independent external trust-store signature. **A reviewer signature does not prove the issuer (NSE/Upstox) actually published that data.** Authenticating a complete historical source archive against the original issuer is still external reviewer work, and no user-specific authentic dataset was supplied. All output remains PAPER_ONLY and no synthetic source history is generated.

### Point 6 — chronological shared capital, not EOD reserve snapshots

`gemini_historical_shared_capital_audit.audit_shared_capital` independently replays original signed paper order events across intraday/swing/positional for *each* baseline/Gemini profile:

- reserve at BUY PLACE, with cap price, shares and sector;
- AMEND to a new actual reserved amount/remaining quantity;
- CANCEL, EXPIRE and REJECT release exact booked cash and prevent later double-release;
- BUY_FILL consumes actual cash and modeled fees, decrements the correct reservation, and matches every fill against original atomic pre-fill receipt and all other pending orders in that sleeve;
- SELL_FILL credits only existing same-sleeve inventory;
- deterministic global sequence numbers, original SHA chain, monotonic time, cross-sleeve duplicate ticker checks and available-cash-vs-total-reservation invariant after **every** event;
- no absent/duplicate fills, ghost order, unreserved BUY, future cash release, overdrawn capital or sell-from-another-sleeve.

`gemini_historical_original_journal_crosscheck.verify_original_journal_events` additionally requires the individually linked original source event index and SHA256 to match the **retained original account event bytes** for *every* relevant BUY order transition and SELL fill. A signed normalized subset with matching arithmetic is *not* enough. It remains incomplete without the raw complete source-ledger crosscheck.

The simulated broker now records independent hashed submission and cancellation snapshots as additive event fields. Existing pre-fill reservation snapshots remain intact.

## Independent signed archive input contracts

The existing trusted F10 manifest may include two **optional** new kinds:

- `EXIT_DECISION_TRACE`: `{schema:1,kind:"EXIT_DECISION_TRACE",sessions:{YYYY-MM-DD:{"TICKER.NS":[...]}}}`. Each record requires `fill_id`, `order_id`, `profile`, `horizon`, `ticker`, `strategy_version`, `source="ORIGINAL_PAPER_EXIT_DECISION"`, `original_packet_sha256`, `trigger_at`, `decision_at`, `position`, `position_sha256`, `policy`, `policy_sha256`, `observation`, and `observation_sha256`. Position has exactly `opened_at`, `quantity_before`, `source_buy_signal_session`. Policy mode is `EOD_STRUCTURE`, `REGULAR_TIME_FLAT`, `QUOTE_STOP`, `QUOTE_TARGET`, or a strictly unverified other mode pending full reconstruction. Source observations must match the signed Level-1 quote packet and its original SHA.
- `CAPITAL_EVENT_TRACE`: `{schema:1,kind:"CAPITAL_EVENT_TRACE",sessions:{YYYY-MM-DD:{"baseline|intraday":[...],"baseline|swing":[...],"baseline|positional":[...],"gemini|intraday":[...],...}}}`. Portfolio-level profile keys are also supported. Each normalized event requires `seq` (continuous across all three sleeves of one profile), `event_id`, `kind`, `at`, `profile`, `horizon`, `ticker`, `order_id`, `original_packet_sha256`, `previous_event_sha256`, plus kind fields shown below. For full source crosscheck add `source_event_index` and `source_event_sha256` pointing at the exact unmodified original paper ledger event.

| Kind | Additional required fields |
|---|---|
| PLACE | quantity, sector, limit_price_inr, reserve_inr |
| AMEND | quantity_remaining, limit_price_inr, reserve_inr |
| CANCEL / EXPIRE / REJECT | reason, released_inr |
| BUY_FILL | fill_id, quantity, remaining_reserved_inr |
| SELL_FILL | fill_id, quantity |

The first event's `previous_event_sha256` is 64 zeroes; each later event pins `gemini_point3_provenance.digest(previous_event)`. All original issuer receipts must be included under the existing independent reviewer-signed F10 manifest using their **actual original SHA256**. The external reviewer/trust-store key must not reside in the signed archive root.

Actual paper order IDs in normalized replay fills are namespaced `profile|horizon|original-order-id`, and raw-journal links resolve to the unprefixed paper account order ID. A signed raw archive can contain one original account ledger per horizon partition, retaining distinct original SHA values. In a proper audit, every relevant event in those raw ledgers must be accounted for, not just the BUY fills that survived to the outcome tape.

**No private contract note, original broker feed, full historical market archive, historical AI packet, or real original reservation/exit journal was supplied with this source task.** Old rows cannot be reverse-engineered into genuine original evidence. Neither structural success nor an example signed synthetic fixture is a live broker execution certificate.

## Comparison integration

`gemini_point3_signal_research.evaluate` now reports:
- `independent_sell_causality`: individually verified vs unverified SELL decisions, with possible-but-unproven source rationales separate;
- `historical_source_coverage`: missing historical source-day evidence;
- `independent_shared_capital_audit`: independently signed order-event arithmetic **and** original paper journal event-completeness status;
- `comparison_readiness` remains descriptive unless BUY gate evidence, SELL policy evidence, complete signed archival source coverage and original cash-event completeness all pass.

After all source gates pass, the performance comparison is **still not certified strategy alpha** until Codex checks real source authenticity, after-cost fills/contract note, statistically valid holdout windows and model comparison tests.

## Codex validation — intentionally deferred, not executed here

```bash
python -m compileall -q india_trader tests
python -m pytest -q tests/test_partial_04_06_exit_provenance_capital.py
python -m pytest -q tests/test_partial_01_03_fee_macro_buy_proofs.py
python -m pytest -q tests/test_point3_f03_f10_signed_historical.py
python -m pytest -q tests/test_point2_replay_f04_f05_f06_f09.py
python -m pytest -q tests/test_gemini_stage5_replay.py
python -m pytest -q
```

Codex should separately simulate same-timestamp multi-sleeve pending BUYs, out-of-order cancellation, partial BUY and SELL, missing historical trading days, false signed decision traces, stale/forged original quote packets, T1 before T2, intraday peak-dependent trailing, special-session exits, and original source bytes that omit one unfilled or rejected order.

**Acceptance line:** source pathways and regression fixtures have been authored. Runtime tests, complete original source-history ingestion, genuinely independent fee reconciliation, publisher authenticity, deployed behavior, and statistical profitability have not been verified here. No merge or deployment was performed.

## Unsigned source export: six original journals → reviewer-ready partitions

The optional `gemini_historical_capital_archive_export.py` provides a
strict read-only conversion of six **actual original** paper journal
snapshots to the above `CAPITAL_EVENT_TRACE` normalized partitions.
Unlike a manually prepared history, every normalized row includes the
exact source event index and SHA and the original file SHA256. It refuses
uncaptured placements, releases, fills and pre-SELL policy states, duplicate
account source paths, backdated event order, and equal-time events from
different account sleeves whose actual causal order is unknowable.

Private operator input manifest (paths are examples, NOT observed accounts):

```json
{
  "schema": 1,
  "mode": "PAPER_ONLY",
  "accounts": {
    "baseline": {
      "intraday": "source/baseline-intraday.json",
      "swing": "source/baseline-swing.json",
      "positional": "source/baseline-positional.json"
    },
    "gemini": {
      "intraday": "source/gemini-intraday.json",
      "swing": "source/gemini-swing.json",
      "positional": "source/gemini-positional.json"
    }
  }
}
```

```bash
python -m india_trader.gemini_historical_capital_archive_export \
  --root /private/original-journal-archive \
  --spec /private/six-original-ledgers.json \
  --output-dir /private/reviewer-ready-capital
```

The output directory **must not exist yet**, is created private,
and must be reviewed before inclusion in an independently signed
F10 manifest. The exporter deliberately **does not** issue a signature,
pretend to authenticate the original paper feed, regenerate past fill
proofs, or change historical cash. Its output is still unsigned until
the independent reviewer finishes the original bytes and issuer review.
Historical journal runs from before the new source telemetry have
unrecoverable evidence gaps and must remain incomplete.

Codex should also run `tests/test_partial_04_06_exit_provenance_capital.py`
to exercise the new six-original-journal exporter and original source
crosschecks, then verify the exporter against real saved paper ledgers.

### Exact six-original-ledger coverage gate

The capital auditor will not certify any profile unless the independent signed archive retains **all three original paper ledgers** for that profile (intraday, swing, positional), identified by their original strategy-version fields. An empty original ledger is itself evidence and cannot be omitted. A normalized set of the fills alone is incomplete. Duplicate originals per sleeve or a source event linked to the wrong sleeve is rejected. Both baseline and Gemini profiles must satisfy the gate independently; the original journal itself is separately verified against its signed SHA256.
