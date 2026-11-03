# Step 7 — Immutable Daily Research Provenance and Point-in-Time Guards

## Accepted scope

Extend the existing Day Trader INDIA daily-history contracts for reproducible, **paper-only** swing and positional research. No replacement data provider, second ledger, new AI committee, scheduler, real broker client or dashboard. Preserve the pinned Step 4/6 source strategy functions. Step 8 addresses overnight isolated paper portfolios; Step 9 will address higher-level AI/scheduling integration under the original plan.

**Implementation:** `india_trader/research_history.py`; small opt-in archive hooks added to `india_trader/swing_scan.py`, `india_trader/positional_scan.py`, and CLI routing in `india_trader/__main__.py`.

## Immutable data schema

`ResearchArchive` stores version 1 canonical JSON bytes under `<archive-dir>/<sha256>.json`, using SHA-256 of the exact serialized payload. Creation uses exclusive append-only writes and byte-for-byte idempotency; existing corrupted/tampered files and symlink receipts are rejected. Read verifies digest, JSON schema, canonical bytes and bounded record size. A stored hash proves only **byte integrity**, not source authenticity or historical availability.

Three supported v1 artifact types:

1. `DAILY_BARS`: canonical NSE cash ticker or `^NSEI` benchmark; completed-session `as_of`; time-zone-aware IST `captured_at`; full normalized OHLCV rows; allowlisted, credential-free original data-provider provenance; explicitly false adjustment, point-in-time and backtest readiness flags.
2. `OBSERVED_UNIVERSE`: a named NSE equity universe class, sorted canonical members, explicit source, observation timestamp and effective date. `members_known_at()` refuses any decision earlier than observation time or effective date. **Current static Nifty membership is never represented as known membership in a past backtest.**
3. `CORPORATE_ACTION`: evidence metadata for split, bonus or cash dividend, with ex-date, source, typed ratio/cash value and observation timestamp. The record is **not independently verified** and does not silently modify OHLCV.

All v1 artifacts are conservatively `backtest_ready=false` and `orders_possible=false`. `ResearchArchive.require_backtest_ready()` always fails after validating supplied IDs because no independent cryptographically trusted approval source exists yet. Even a manually forged, SHA-correct JSON claiming readiness is rejected.

## Integration and usage

Existing `MarketDataManager.fetch_daily()` continues to choose the recent Upstox/FYERS/NSE feed; existing Yahoo research helpers provide the longer history and Nifty benchmark. Normal scans do **not** write archive data.

Enable opt-in source snapshot capture (NSE research only):

    python -m india_trader swing-scan --symbols RELIANCE.NS,TCS.NS --archive-dir trader/research_snapshots

    python -m india_trader positional-scan --symbols RELIANCE.NS,TCS.NS --archive-dir trader/research_snapshots

The JSON result includes `research_archive.universe`, `.benchmark`, and `.stocks[ticker]` content-addressed identifiers. A validated stock's `source_quality` includes its `research_snapshot_id`. When no `--archive-dir` is supplied, `research_archive` is `null` and no archive files are written.

Verify a saved ID without network or state mutation:

    python -m india_trader research-archive --archive-dir trader/research_snapshots --snapshot-id <64-char-lowercase-sha256>

The receipt is a bounded, non-secret JSON summary with `hash_verified=true`, artifact type, session/date/count and `backtest_ready=false`. Hash mismatch, nonexistent ID, malformed data, unsafe symlink, or corrupted JSON returns a nonzero exit status.

**Security/behavioral invariants:** Never promote an unofficial research bar to a live quote. Never fill at the same close as a newly computed signal. Never write the original Clenow JSON paper ledger. Archive failures block benchmark screening or skip the affected stock safely. Never leak credentials from provider error details. Preserve upstream strategy logic and the frozen primary baseline.

## Source-data truth and uncertainty

- A file captured in November 2026 cannot prove that the information was published or accessible in 2024. `captured_at` is self-reported runtime metadata, not an externally signed source timestamp.
- Two sources agreeing within a price tolerance does not prove that their corporate-action treatment is correct. Neither source is certified point-in-time or broker-filling ready.
- The artifact schema records split/bonus/dividend observations but does not apply a split to historical execution prices or infer dividend total returns. Future validated feed processing must distinguish adjusted research prices from as-traded prices.
- The snapshots are not a substitute for signed NSE historical constituent files, contemporaneous published indices, corporate-action filings, or rate-verified Indian delivery brokerage and taxes.
- No performance, unbiased backtest result, real-time data reliability or trading profitability is claimed.

## Test acceptance

- `tests/test_step7_research_provenance.py`: **41 tests**, covering byte hashes, canonical serialization, idempotency, tampering, symlink/traversal handling, malformed data, allowlisted provenance, duplicate and unfinished bars, PIT universe lookahead, split/bonus/dividend recording, false approval forgery, CLI receipts and opt-in integration with **both** strategies.
- Expected regression suite at final HEAD: **572 Python tests** (531 through Step 6 + 41 Step 7). All former tests must still pass.
- GitHub CI must pass Python discovery, TypeScript/Vite build, SQLite Compose and PostgreSQL Compose checks on the **exact final development HEAD**.
- Verify destination private visibility, unchanged `main` SHA `32bfd22b748be90952197325d07061733aaac71b`, unchanged original Day Trader INDIA main SHA `8b3980e390a0e6335614dfa67769ed9f4a7e9f18` and source algorithm blobs.
- Windows-local, credentialed provider validation is delegated to Codex under Rule 3 and **must not be reported as passed**.

**Acceptance boundary:** This step makes data capture and historical uncertainty auditable. It does NOT unlock point-in-time backtests, independent corporate-action verification or overnight trading execution. Step 8 has not been started.
