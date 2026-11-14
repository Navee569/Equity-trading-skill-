# Point 3 — F03 Independent Historical Strategy Signals + F10 Source Provenance

**Branch:** `fix/gemini-point3-f03-f10-historical-source-replay-2026-11-15`  
**Parent:** Point 2 verified remote head `ea0f04f997d4b1ffff18a7c8aed8b8d86500b2fd`.  
**Scope:** Point 3 only: F03 independent as-of historical signal generation; F10 archived source provenance.  
**Safety:** PAPER_ONLY, offline and read-only. No deployment, auto-migration, broker order, synthetic fill, historical profit claim, capital reset or change to buy/sell settings. F07/F08/F11/F12 remain separate issues.

## What exists in source

### F10 — Independently attested historical files

`india_trader.gemini_point3_provenance.AuditedArchive` checks:
- a signed `manifest.json` with original historical records and reviewer metadata;
- independent Ed25519 trust keys stored **outside** the source archive;
- a cryptographic signature over the manifest payload;
- each normalized JSON file's SHA256 **and** a separately retained original issuer/broker byte-stream SHA256;
- publication, source retrieval and reviewer signing chronology;
- path containment, symlink exclusion, duplicate/source-kind rejection and fail-closed missing records.

The seven mandatory source categories are `MEMBERSHIP`, `NSE_CALENDAR`, `DAILY_OHLCV`, `NSE_ELIGIBILITY`, `CORPORATE_ADJUSTMENTS`, `FIVE_MINUTE_OHLCV`, and `EXECUTABLE_LEVEL1`.

For large historical datasets the manifest can attest many distinct file partitions per kind (except one official calendar). Dates/tickers cannot occur twice across partitions. This avoids demanding one giant source file, but an external reviewer must still check every original receipt against the real publisher.

**Caution:** A signature from a previously trusted independent reviewer attests **what the reviewer signed**. It is NOT a digital signature from NSE or Upstox, and a supplied SHA256 proves only that bytes match the supplied hash. Verifying an actual historical publication date, constituent effective date, adjustment factor, Level-1 provenance and issuer authenticity remains substantive independent QA. The system never treats a user-supplied 'verified' flag as sufficient proof of those facts.

### F03 — Independent original source calculations

`india_trader.gemini_point3_signal_research` calls the existing, source-pinned strategies on pre-decision market evidence, not on a list of profitable simulated trades:

| Profile | Original calculation reused | Historical research cutoff |
|---|---|---|
| Baseline intraday | `market_scanner.orb_hit` original 15m range | Actual 5m bars known at event timestamp |
| Gemini intraday | `orb_gemini.benchmark`, `daily_candidate`, `first_signal`, conditional `entry_quote` | Pre-open nightly data and first completed eligible 5m breakout |
| Baseline swing | `swing_scan.screen_swing` vendored momentum scoring/evaluate and size | Completed EOD signals only |
| Gemini swing | `swing_donchian.screen` exact breakout, rank, regime, exclusions | Completed EOD; next-session BUY eligibility |
| Baseline positional | `positional_scan.screen_positional` pinned Clenow signals/actions | Completed weekly review |
| Gemini positional | `positional_momentum.report` rank, volatility, monthly rebalance | Last completed trading day of month |

All profiles use dated Nifty 500 membership for NEW stock admission. The preserved original baseline may use its original Nifty 50 *benchmark logic*, not the prohibited full NSE equity universe for new buys. Historic availability checks exclude future adjusted values. The original data provider identity is read from signed archived data; the runner refuses to label NSE/Yahoo as Upstox.

The point-in-time universe is checked at the session open. Gemini nightly and opening membership must agree, or the preselection is rejected. Special NSE sessions are not forced into regular 09:15–15:30 formulas; incompatible sessions are reported as unsupported.

`IncrementalPastFillState` moves monotonically through **actual historical past fills** and deducts Stage 5 fees as it updates all three cash sleeves. It never starts with invented ₹1 lakh balances. For no-fill research, the user supplies an explicit three-sleeve capital specification; for observed fills, the already validated Stage 5 tape provides real starting capital and allocations.

### F03 — Entry and exit causality

The runner **does not** turn an EOD candle into a fictitious 09:20 BUY, or a stop crossing into a filled SELL. A separate paper comparison requires a verified Stage 5 six-account evidence tape including actual archived Level-1 quotes and F04 atomic cash reservation proofs.

Entry validation matches actual archived BUYs with independently generated source-day signals, original quote packets, point-in-time membership and executable bid/ask prices. Genuine overnight research signals are distinguished from full broker order approval. Baseline intraday `orb_hit` is explicitly marked **price prequalification only**: the original 1-minute confirmation, AI decision and portfolio permissions are not independently reconstructed by that price pattern. Gemini ORB's original quote gate runs only when signed source data confirms genuine broker `entry_ready=True`; other blackout/1m/risk evidence remains explicitly missing.

`india_trader.gemini_point3_exit_audit` separately recomputes:
- Gemini swing's exact ATR/10-day/15-session EOD structural exits;
- Gemini positional's exact completed-day -20%, three-SMA-close and membership/surveillance exits;
- original pinned Clenow weekly and Gemini monthly SELL proposals;
- baseline swing stop/target quote crossings for positions existing at the session opening;
- archived regular-session intraday flattening, plus Gemini's original initial stop/2R quote crossing when identifiable.

Any historical SELL without independently reproducible, pre-execution reasoning is marked **UNVERIFIED**. Those results remain **descriptive paper-fill outcomes, not independently validated alpha**. It is impossible to assert full original baseline AI, Gemini intraday macro/1-minute confirmations, all trailing-stop variants, exact complete exit causality, or actual broker fills using the seven archive categories alone. The implementation explicitly reports that evidence gap; it does not silently substitute assumptions.

### F10 — Source-to-replay reconciliation

Before reporting net paper returns, the runner verifies that the replay's:
- membership events and observed dates match the signed membership archive;
- official cash sessions match the signed NSE calendar;
- daily mark and adjustment receipts match signed historical stock records;
- Nifty 500 **Total Return Index** values match the signed original, never substituted by a price-only index;
- all BUY/SELL Level-1 quotes match the signed original quote time, provider, bid/ask and raw packet checksum.

Missing cross-checks fail closed.

## Files

- `india_trader/gemini_point3_provenance.py` — offline signed original-source audits.
- `india_trader/gemini_point3_signal_research.py` — six source-pinned chronological signal streams and optional observed-fill comparison.
- `india_trader/gemini_point3_exit_audit.py` — independently recomputed and explicitly incomplete exit causality.
- `requirements-historical-audit.txt` — offline Ed25519 dependency.
- `tests/test_point3_f03_f10_signed_historical.py` — authored deterministic regression cases.

## Signed archive input contract

Place immutable original source files under an isolated source root. The reviewer maintains its own signing private key **outside the application**; the key must never be placed into this repo or application secrets. The public-key trust store must also be outside that source root, under a path the operator had verified **before** obtaining the historical data:

```json
{"schema":1,"reviewers":{"independent-qa":"<64-character Ed25519 public key hex>"}}
```

The signed manifest has four unsigned payload fields plus a reviewer signature:

```json
{
  "schema":1,
  "mode":"PAPER_ONLY",
  "dataset":"nifty500-historical-audited",
  "documents":[{
    "kind":"NSE_CALENDAR",
    "path":"normalized/nse-calendar.json",
    "sha256":"<normalized file SHA256>",
    "original_raw_path":"originals/nse-calendar-response.bin",
    "original_raw_sha256":"<raw original file SHA256>",
    "publisher":"NSE",
    "source_locator":"https://<original record location>",
    "published_at":"<verified publisher timestamp with IST offset>",
    "retrieved_at":"<archival capture timestamp with IST offset>",
    "covered_through":"<YYYY-MM-DD>",
    "original_format":"NORMALIZED_JSON_WITH_RAW_RECEIPT",
    "review_note":"Independently inspected publisher origin and coverage"
  }],
  "attestation":{
    "reviewer":"independent-qa",
    "signed_at":"<signing timestamp with IST offset>",
    "signature_base64":"<Ed25519 signature over canonical unsigned payload>"
  }
}
```

The example shows just one record for space. The actual archive requires **all seven categories** and genuine historical data. The original issuer receipt must be retained; copied normalized JSON or a self-signed manifest is **not** proof the issuer actually published it. The signer must independently confirm each raw original, including what was available at the time in the historical timeline.

Normalized source file shape is `{"schema":1,"kind":"...","events":[...]}`, `{"schema":1,"kind":"...","series":{"SYM.NS":[...]}}` or `{"schema":1,"kind":"...","sessions":{...}}` according to source kind. Every daily bar must carry `date,open,high,low,close,volume,provider,available_at,adjustment_known_at`. Every current eligibility/corporate event must contain its dated proof, including `available_at` and `adjustment_known_at`. Intraday 5m bars need executable completion-time `timestamp`, full OHLCV and dated availability. Level-1 quotes require provider, quote time, bid/ask, bid/ask size, original `source_packet`, and dated source availability. Point-in-time membership requires effective and actually published observation timestamps, not a list downloaded retrospectively.

## CLI — NO AUTOMATIC DATA FETCHING

Install the optional local audit dependency on the machine that **only processes historical research**:

```bash
python -m pip install -r requirements-historical-audit.txt
```

Independent verification of the archival bytes (does not create new data):

```bash
python -m india_trader.gemini_point3_provenance \
  --root /data/nifty500-audit \
  --manifest /data/nifty500-audit/manifest.json \
  --trusted-reviewers /data/trusted-independent-reviewers.json
```

Six-profile signal RESEARCH with no supposed fills (explicit capital):

```json
{
  "mode":"PAPER_ONLY",
  "capital_inr":100000,
  "sleeves":{"intraday":30000,"swing":35000,"positional":35000}
}
```

```bash
python -m india_trader.gemini_point3_signal_research \
  --archive-root /data/nifty500-audit \
  --manifest /data/nifty500-audit/manifest.json \
  --trusted-reviewers /data/trusted-independent-reviewers.json \
  --portfolio-spec /data/paper-research-capital.json \
  --start 2005-01-03 --end 2026-11-13 \
  --output /data/reports/f03-research-only.json
```

The optional `--start` / `--end` dates must be actual listed signed
NSE sessions. Earlier source OHLCV bars provide the 260-session indicator
warmup without being treated as evaluation results. The example dates are
illustrative and only work when the archive truly covers them; the runner
never invents earlier source availability. The date range is explicitly
reported in the resulting signal research file.

To cross-check the exact same six profiles against an already verified **real paper** fill tape, replace `--portfolio-spec` with `--paper-tape /data/replay/evidence.json`. The two input options are mutually exclusive in source validation. Neither option contacts a broker, executes a trade, or fabricates fill events.

## Codex validation — not executed in this implementation

```bash
python -m compileall -q india_trader tests
python -m pip install -r requirements-historical-audit.txt
python -m pytest -q tests/test_point3_f03_f10_signed_historical.py
python -m pytest -q tests/test_point2_replay_f04_f05_f06_f09.py
python -m pytest -q tests/test_f02_policy_contract_migration.py
python -m pytest -q tests/test_f01_gemini_paper_fee_integration.py
python -m pytest -q
```

Additional QA acceptance:
1. Obtain actual NSE/PIT constituents, original historical corporate adjustments, dated surveillance flags, signed official session calendars, archived market quotes and original Level-1 packets covering the declared training/OOS/locked windows.
2. The independent reviewer must verify actual original publisher provenance and adjustment availability, not just its own generated hashes. The system's Ed25519 verification is **not** a substitute for source authenticity.
3. Verify each of the six historical strategy algorithms matches its pinned source version and entry review schedule. Confirm old legacy positions remain under original exit policies.
4. Rebuild six paper account comparisons with equal dates, sleeves and fill assumptions. Every BUY and SELL must pass independently replayed decision-gate checks or remain clearly flagged as incomplete.
5. Confirm no lookahead, date gaps, survivorship bias, unconstrained 09:20 fills, fabricated quote, capital reset, or falsely certified historical coverage.
6. Never claim robust historical alpha until training, out-of-sample and locked holdout reviews plus paper observation have passed.

**Current state:** Source implementation committed; independent Codex tests **NOT RUN**; no original source archives supplied or verified. F03/F10 historical results and production suitability remain **unproven**. No change to deployed services, trades or cash.
