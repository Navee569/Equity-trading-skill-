# Point 7 (P2) — Dashboard version, risk and baseline/Gemini comparison

**Prioritized implementation list:** This is the user-defined **Point 7**, not a seventh strategy implementation stage in the original Gemini research plan. Points 1–6 remain in their source branches.  
**Parent:** Point 6 `b9d6f6814d9559681944d9f0a29b7137d7228e9c`.  
**Branch:** `fix/gemini-point7-dashboard-version-risk-comparison-2026-11-15`.  
**Scope:** Read-only authenticated backend projection, existing deployed-account version/risk panel, F11 paired-paper comparison, responsive UI and regression cases.  
**Safety:** No strategy rule, cost tariff, cash ledger, risk threshold, protective order, API credential, broker execution, source history, deployment or Docker worker is changed by this point.

## 1. What the dashboard now displays

A **Compare** workspace is accessible in the desktop sidebar and in the
mobile **More** menu, with a one-click shortcut from the Dashboard.

### A. Current deployed paper account (NOT the F11 study)

The risk panel reads the existing authenticated `/api/overview` data:

- NSE trading session status and exchange-data source; unverified status
  does not imply tradability.
- The user-controlled entry-halt state and the Upstox stream state; neither
  declares the entire paper risk chain `ready` from mere transport status.
- Per-strategy indicative mark freshness, marked equity and open positions.
  A **stale dashboard snapshot** (older than 20 seconds) invalidates any
  previously displayed `FRESH` value. Last-resolved broker marks are not
  treated as executable proceeds.
- Swing/positional protective monitor age, explicit READY/DEGRADED
  readiness, pending protective SELL count, last EOD risk-guard status
  and missing monitor evidence. An old or degraded monitor or unresolved
  protective SELL produces a caution state.
- Last-read saved intraday risk limits: maximum open positions,
  maximum per-trade and daily loss, portfolio exposure and sector exposure.
  Settings are labelled as saved values, not proof the worker has applied
  them without the required restart.
- **Actual active strategy and versioned risk, exit and fee-policy identities**
  from the persisted paper ledger when available. In particular,
  `strategy_contracts.active_contract` is **not** silently replaced by the
  newest Gemini contract. Legacy holdings remain under their original
  exit/fee versions and this panel makes no adjustment to them.

The intraday contract summary is projected into `/api/overview` only
when the existing paper ledger is present and the source summary validates.
The overnight account already exposes the same versioned
`strategy_contracts` through its original read-only overview.

### B. Six-profile paper comparison (F11 study, SEPARATE from deployment)

When an operator **explicitly configures** a directory of existing F11
summary/capture files, the page shows a separate matrix for the three
intraday/swing/positional horizons across baseline and Gemini:

- Source-pinned **expected** strategy version, plus version **actually
  observed** from an F11 paper ledger; no actual observation means
  `Not observed`, never an assumed activation.
- Baseline equity, Gemini equity and arithmetic difference in rupees for
  each independently funded **virtual paper** capital sleeve.
- 100 intraday, 40 swing completed flat-to-flat trades and 3 completed
  positional monthly-review milestones as **sample counts**, never
  statistical acceptance.
- Open positions, completed trade counts vs SELL-fill counts,
  suspicious ≤120-second overnight SELLs, unknown holding duration,
  unknown completed-cycle evidence and excluded legacy-version trades.
- Snapshot count and capture timestamp; older-than-48-hour observations
  are labelled **STALE_OBSERVATION**.
- Prominent, persistent text explaining that internal marked equity is
  not an executable exit price, that baseline/Gemini accounts are two
  isolated virtual simulations, and that independent NSE historical
  provenance, market fills, modeled fees and profitable edge are
  **not yet certified**.

On absent or invalid source data, the comparison table shows **no money
figures at all**. The expected version matrix remains available with
`Not observed` status. No fabricated `₹100,000` result or zero-profit
simulation is presented as actual paper experience.

## 2. Backend integration and security

New authenticated endpoint:

```http
GET /api/strategy-comparison
Authorization: Bearer <existing dashboard access key>
```

It is read-only, inherits the dashboard's `no-store` and clickjacking/
no-sniff protections, and does NOT accept a URL, user-specified filesystem
path, query filter, token, broker credentials or worker-start instructions.

The optional operator-side environment variable is:

```bash
DAY_TRADER_GEMINI_REVIEW_DIR=/private/f11-paper-observations
```

This is the **directory containing paired outputs from**
`python -m india_trader.gemini_stage5_parallel_observe once`; it is not
a new portfolio data root or live trading service.

For each call `gemini_dashboard_review.latest_review`:

1. Reads only files matching the exact
   `f11-summary-YYYYMMDDTHHMMSSffffff.json` filename pattern.
2. Pairs the latest summary with its corresponding original
   `f11-capture-...` file **in that same directory**. No symlinked files or
   directory ancestors are followed. Oversized and malformed documents
   are rejected. A newly corrupted report never silently falls back to
   an older valid success.
3. Validates exact SHA256 of the original captured JSON bytes against
   the F11 summary's `source_capture_sha256`. This is an **internal
   source-integrity check**, not an NSE or broker cryptographic signature.
4. Checks capture/summary study IDs, date, strict PAPER_ONLY status,
   all six actual strategy versions, equal capital, numeric finite marks,
   original cash, positions and marked-equity arithmetic.
5. Re-derives completed trade counts from the original captured SELL
   records and positional observed months from the original versioned
   completed batch proof. Rejects fake `sample_gate_met=True` flags and
   arithmetic deltas not supported by the source accounts.
6. Returns ONLY a tightly whitelisted small view model. Raw `orders`,
   `events`, API tokens, paper settings, original source file paths,
   individual filled-order IDs and entire snapshot documents are
   **never returned**.

A separate explicit endpoint avoids loading large observation archives
during every five-second dashboard streaming update. The Compare page
polls every 60 seconds and provides a manual refresh button.

### Outcome statuses

| Status | Meaning |
|---|---|
| `NOT_CONFIGURED` | No comparison directory configured on the server |
| `NO_OBSERVATIONS` | Directory exists, but no completed F11 reports |
| `SOURCE_UNAVAILABLE` | Latest report or matching capture missing, unreadable, corrupted, inconsistent, oversized or untrusted |
| `STALE_OBSERVATION` | Structurally source-matched report, last update older than 48 hours |
| `OBSERVATIONS_RECORDED_UNVERIFIED` | Source-matched F11 paper observation available; **not** independent market/execution or profitability proof |

The `source_capture_hash_verified` flag describes a file-pair integrity
check only; the independent market/execution and profitability flags are
always **false**. A positive difference is never labelled as a
`winner` or `outperformance certified`.

## 3. Files

- `india_trader/gemini_dashboard_review.py`: bounded, independently
  restricted F11 view-model projection with source-account consistency.
- `india_trader/web_api.py`: token-protected read-only endpoint.
- `india_trader/web_dashboard.py`: existing paper strategy-contract
  summary from the actual ledger, not a guessed version.
- `frontend/src/types.ts`: typed strategy/risk/fee contracts and F11
  view-model fields; no `any`-typed order execution control.
- `frontend/src/api.ts`: authenticated comparison fetch, separate from
  five-second paper SSE.
- `frontend/src/StrategyComparison.tsx`: current risk, version identity,
  matched samples, finance/provenance warnings, graceful empty/stale state.
- `frontend/src/StrategyComparison.css`: high-contrast responsive tables,
  620px/1050px mobile adaptation and accessible scroll on narrow devices.
- `frontend/src/App.tsx`: desktop and mobile navigation plus dashboard
  version/risk/comparison shortcut.
- `tests/test_point7_dashboard_review.py`: paired source SHA, mismatched
  contract/capital, fake sample, false delta, stale report, private-redaction
  and authenticated API fixtures.
- `tests/test_point7_frontend_contract.py`: desktop/mobile nav,
  source-version badges, read-only behaviors and accessibility hooks.

## 4. Delegated Codex acceptance (NOT executed here)

```bash
python -m compileall -q india_trader tests
python -m pytest -q tests/test_point7_dashboard_review.py
python -m pytest -q tests/test_point7_frontend_contract.py
python -m pytest -q tests/test_web_dashboard.py
python -m pytest -q tests/test_frontend_compact_navigation.py
python -m pytest -q tests/test_step10_dashboard.py
python -m pytest -q
cd frontend
npm ci
npm run build
npx playwright test
```

Codex should also validate a **disposable** six-paper observation with
versions and balances from all six actual ledger captures, including
one position with an older fee policy, one pending protective SELL,
a stale Upstox quote, a ≤120-second swing exit, a completed positional
monthly batch, mixed partial SELLs and an unverified source mark.

Before deployment, operator should verify:
- a 320px-wide mobile layout, keyboard focus and screen-reader table
  labels, and matching dark-mode styles on desktop;
- missing comparison configuration shows **expected, not observed** versions;
- expired 20-second live snapshot and 48-hour F11 reports are visibly
  marked stale;
- changing a source SHA, raw snapshot capital, history month, or sample
  count fails closed;
- F11 raw journals/tokens are never exposed in HTTP responses;
- dashboard key authentication protects the new endpoint;
- no orders, capital resets, settings mutations, strategy switches,
  venue API calls or new Docker workers occur just by viewing the page.

**Status:** Source changes and test fixtures committed to Point 7 branch.
Codex and browser build validation **not executed**. Actual forward F11
observations not supplied. The original strategy plan's 5 stages and
additional priority points 1–7 are now covered by source branches but are
**not independently verified or proven profitable**.
