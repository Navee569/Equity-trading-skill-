# Day Trader India

**A research-first, paper-trading system for Indian equities.**

Day Trader India brings market research, versioned trading strategies, risk controls, simulated portfolios, AI-assisted review, and a mobile-friendly operations dashboard into one Python application. It is built around NSE cash-equity workflows, source-aware market data, and a persistent Linux deployment.

<p align="left">
  <strong>Paper trading only</strong> · NSE NIFTY 500 focus · Intraday · Swing · Positional · Python · Docker
</p>

> **Important — no real-money trading.** The application is designed for research and paper simulation. It does not submit live broker orders or execute real trades. A signal, selection, staged paper entry, or simulated fill is not a recommendation, an exchange execution, or evidence of future profitability.

---

## What the platform includes

| Area | Capability |
| --- | --- |
| **Market universe** | Verified official NIFTY 500 membership for new paper-buy eligibility |
| **Intraday** | Opening Range Breakout (ORB) research, preselection, completed-bar confirmation, and market-session checks |
| **Swing** | Versioned Donchian Swing and Four-Stock Participation Swing profiles, alongside preserved legacy profile support |
| **Positional** | Versioned monthly momentum research and preserved legacy positional profile support |
| **Risk and portfolio** | INR sizing, exposure limits, entry controls, simulated order lifecycle, holdings, costs, and P&L |
| **Research context** | NSE filings, earnings, insider disclosures, market news, index context, and corporate-action checks where supported |
| **AI review** | Configurable analyst providers and an independent AI judge workflow, subject to deterministic gates |
| **Operations** | Responsive dashboard, event-driven workers, alerts, health checks, and Docker Compose deployment |

## Strategy horizons

Strategies are selected and tracked by horizon. Each profile has versioned contracts for its strategy, risk, cost, and exit policies. Existing holdings and historical records retain their original policy identity; changing a profile is not intended to silently rewrite past trades.

### Intraday — Opening Range Breakout

The intraday workflow uses an end-of-day NIFTY 500 research preselection to prepare a bounded candidate list for a later session. A preselected name is not an entry signal. A new paper entry requires the relevant live-session checks, including validated completed broker candles, fresh quote and bid/ask evidence, volume and spread checks, and verified NSE session status.

The continuous scanner is deliberately bounded by provider request budgets. A subscribed market-data stream or a dashboard price display does not mean every constituent has been individually confirmed for an entry.

### Swing — Donchian and Four-Stock Participation

The swing horizon has multiple versioned profiles:

- **Gemini Donchian Swing** — a daily, source-verified swing research and paper workflow with instrument eligibility and scheduled-event checks.
- **Four-Stock Participation Swing** — ranks eligible securities using completed-session momentum, volume pressure, and market-breadth conditions. It limits this profile to four holdings and uses a next-week entry-session rule.
- **Legacy Momentum Swing** — retained as a separate version for existing portfolios and explicit profile selection.

A completed scan can produce candidates for a future entry session. It does not mean that a buy has already happened. Entry timing, current market conditions, fresh execution-quality evidence, portfolio controls, and the selected profile all remain relevant.

### Positional — Monthly Momentum

The positional horizon includes a versioned monthly momentum profile and a preserved legacy Clenow positional profile. The current monthly research path uses completed market sessions and explicit universe, price-history, eligibility, and calendar evidence. A month-end scan or ranked list is research output—not an automatic exchange order.

### Profile selection

Available versioned profiles include:

| Horizon | Profile |
| --- | --- |
| Intraday | Legacy Intraday ORB; Gemini Intraday ORB |
| Swing | Legacy Momentum Swing; Gemini Donchian Swing; Four-Stock Participation Swing |
| Positional | Legacy Clenow Positional; Gemini Monthly Momentum |

The active selection and enabled state are stored per horizon. Review the dashboard's strategy settings and the corresponding versioned report before interpreting any output.

## Universe, data, and evidence controls

### NIFTY 500 scope

The integrated paper-buy workflow uses the verified official NIFTY 500 constituent list. If current membership cannot be verified, new paper buys are blocked rather than silently widening the universe or relying on an unverified substitute.

This restriction applies to new paper-buy eligibility. Existing holdings are not erased merely because a constituent leaves the index; they remain in their portfolio records and may have separate protective-monitoring limitations.

### Provider roles

Provider availability depends on the credentials and services configured in the deployment.

- **Upstox** — supported read-only market-data access, including the Full-mode market stream used by the deployed NIFTY 500 workflow.
- **FYERS** — optional read-only market-data and historical-candle adapter.
- **Yahoo Finance** — unofficial fallback for selected research tasks. Its data may be delayed, incomplete, rate-limited, or unavailable; it is not a substitute for broker-verified entry evidence.
- **NSE public sources** — supported sources for relevant membership, calendars, daily reports, filings, and corporate-event research.

The system keeps source identity and timestamps visible and does not treat unlike providers as interchangeable. Missing, stale, misaligned, or conflicting evidence can block a scan, exclude an affected security, or prevent staging. Corporate-action and price-adjustment review is security-specific: one unresolved stock should not be silently treated as a verified price series.

**A provider marked “configured” is not necessarily working.** Credentials, permissions, expiry, live-market behavior, instrument coverage, and data quality must be checked in the actual deployment. Never commit API keys, access tokens, dashboard keys, or Codex login files.

## From research to a paper position

The intended workflow is:

1. **Refresh the universe and session context.** Confirm the current NIFTY 500 membership and the relevant NSE trading session.
2. **Collect and validate evidence.** Check history, timestamps, provider identity, liquidity inputs, corporate actions, scheduled events, and source coverage required by the selected strategy.
3. **Run the strategy.** Generate a dated report with rankings, signals, exclusions, and the active strategy version.
4. **Review the candidate.** Apply the selected AI workflow when enabled, then recheck deterministic entry and risk requirements. AI output cannot override missing data or risk blocks.
5. **Stage and simulate.** The paper engine applies portfolio and order controls before recording any simulated order or fill.
6. **Monitor the portfolio.** Keep paper holdings, exits, modeled costs, data freshness, worker status, and warnings visible.

A status such as `SCANNED`, `READY`, or `STAGED` describes a workflow stage. It does not, by itself, mean a simulated fill occurred. A simulated fill is not an exchange fill.

## Risk, execution simulation, and portfolio integrity

The project includes separate controls for strategy eligibility, hypothetical sizing, portfolio exposure, order limits, entry windows, and simulated execution. Depending on the selected workflow, checks can include:

- available paper cash, reserved cash, per-order limits, position limits, and portfolio exposure;
- stop and target plans, daily risk limits, and protective exit rules;
- fresh market evidence, spread and volume constraints, and NSE session eligibility;
- duplicate-signal and duplicate-order protection;
- modeled brokerage, statutory charges, slippage, and participation assumptions;
- a control to halt new paper entries while preserving protective monitoring.

The paper ledger remains authoritative for simulated cash, orders, fills, holdings, and P&L. The deployment's operations database supports worker coordination and run records; it is not a live broker database. A data outage can leave a paper holding without a fresh mark or confirmed simulated exit. The system must report that condition rather than inventing a fill.

## AI-assisted research

The optional AI committee supports independently configured analysts and an AI judge. Provider options documented by the project include Gemini, GroqCloud, Mistral, Codex CLI, Ollama, and LM Studio, subject to the adapter, model, and deployment configuration.

AI is an analysis layer—not an execution authority. A model selection does not bypass the strategy contract, source validation, entry confirmation, Time Machine checks where required, or independent risk review. Provider quotas and availability vary by account; a failed or rate-limited provider must not silently trigger an unapproved paid fallback.

See [AI providers and paper portfolios](AI_PROVIDERS_AND_PORTFOLIOS.md) for configuration, usage limits, key storage, analyst settings, and portfolio setup.

## Dashboard and server deployment

The responsive dashboard is designed for desktop and mobile use. It brings together:

- account, holdings, paper P&L, market session, feed status, and worker freshness;
- scanner coverage, ranked candidates, source quality, and research handoffs;
- AI debate and decision records;
- trading, swing, and positional portfolio views;
- strategy, provider, risk, and notification settings.

The Linux deployment uses Docker Compose and separate services for the database/operations journal, orchestrator, session runtime, market stream, scanner, AI committee, paper workers, universe research, monitoring, backend, frontend, and notifications. The paper ledger remains in persistent storage.

The frontend is bound to host loopback by default. For private phone access, follow the documented Tailscale Serve setup; do not publish the dashboard or API directly to the public internet.

**Deployment guide:** [Stage 7 — Private Linux deployment](STAGE7_SERVER_DEPLOYMENT.md)  
**Dashboard guide:** [Stage 6 — Mobile dashboard](STAGE6_MOBILE_FRONTEND.md)  
**Acceptance procedure:** [Paper-trading validation checklist](VALIDATION_CHECKLIST.md)

## Quick start — inspect and validate locally

### Requirements

- Python 3.11
- Windows or Linux
- Git
- Optional provider credentials for workflows that require account-based market data
- Node.js only when building the frontend locally

Install the project requirement groups needed for the Python application:

```bash
python -m venv .venv

# Linux
source .venv/bin/activate

# Windows PowerShell
# .venv\Scripts\Activate.ps1

python -m pip install --upgrade pip
python -m pip install -r requirements-web.txt -r requirements-market-data.txt
```

Install any additional strategy-specific requirement files that are present in your checked-out branch. The Docker image installs the requirement groups declared by its Dockerfile.

Run the local checks from the repository root:

```bash
python -m unittest discover -s tests -v
python -m compileall -q india_trader
python -m india_trader doctor
python -m india_trader --help
```

The test suite is a software regression check. It is not a strategy-performance report or proof of live provider coverage.

### Start the Linux Docker deployment

On a Linux host with Docker Engine and the Compose plugin installed:

```bash
cp .env.example .env
docker compose up -d --build
docker compose ps
```

Inspect the deployed service status:

```bash
docker compose exec backend python -m india_trader deploy status
```

The default dashboard port is bound to `127.0.0.1:8787`. Follow the [server deployment guide](STAGE7_SERVER_DEPLOYMENT.md) for dashboard authentication, optional Upstox/FYERS secret configuration, Codex authentication, private Tailscale phone access, backups, and service health checks.

## Backtesting and validation

Historical replay and backtesting tools are included for supported workflows. Coverage is strategy-specific: do not assume that a backtest for one horizon validates another profile or that all currently selectable profiles have a complete, independently verified performance history.

Before interpreting a result, inspect:

- the exact strategy ID and version;
- the research date and information cutoff;
- the source provider, data timestamps, completeness, and exclusions;
- corporate-action and price-adjustment treatment;
- entry, exit, fill, cost, slippage, and liquidity assumptions;
- whether the result is synthetic, historical, simulated, or observed in a live data session.

Synthetic fixtures are for testing code paths, not real market history. A good unit-test result does not establish profitability. Review the [QA report](QA_REPORT.md), [provider validation](B1_PROVIDER_VALIDATION.md), [provider cross-check](B2_PROVIDER_CROSSCHECK.md), and [provider fixture guide](B3_PROVIDER_FIXTURES.md) for the scope and limits of the recorded checks.

## Project documentation

| Guide | Contents |
| --- | --- |
| [Stage 1 audit](STAGE1_AUDIT.md) | Versioned strategy contracts and policy identity |
| [Stage 2 data integration](STAGE2_DATA_INTEGRATION.md) | Market-data providers and source integration |
| [Stage 3 market engine](STAGE3_MARKET_ENGINE.md) | Continuous scanner and market-data stream |
| [Stage 4 AI committee](STAGE4_AI_COMMITTEE.md) | Analyst review and decision workflow |
| [Stage 5 paper lifecycle](STAGE5_PAPER_LIFECYCLE.md) | Simulated orders, fills, risk, exits, and accounting |
| [Stage 6 mobile frontend](STAGE6_MOBILE_FRONTEND.md) | Dashboard screens, settings, and browser alerts |
| [Stage 7 server deployment](STAGE7_SERVER_DEPLOYMENT.md) | Docker Compose and private Linux hosting |
| [Automatic company context](AUTOMATIC_COMPANY_CONTEXT.md) | Filings, earnings, news, and source verification |
| [Paper accounting](PAPER_ENGINE_ACCOUNTING.md) | Paper ledger, charges, and reconciliation |
| [AI providers and portfolios](AI_PROVIDERS_AND_PORTFOLIOS.md) | AI configuration and paper-account setup |
| [Validation checklist](VALIDATION_CHECKLIST.md) | End-to-end paper-session checks |
| [QA report](QA_REPORT.md) | Recorded software and workflow validation |
| [Changelog](CHANGELOG.md) | Project changes |

Additional workflow specifications, audit records, and Codex skills are available in the repository's `.agents/skills/` and documentation directories.

## Ownership, third-party notices, and licensing

**Strategy authorship:** The Indian-equity strategy rules and strategy profiles maintained in this project—including the intraday, swing, and positional logic—are the work of the repository owner. Strategy authorship is distinct from the licensing of source code, libraries, SDKs, or other third-party material.

The repository preserves third-party license notices separately in [`UPSTREAM_LICENSE.txt`](UPSTREAM_LICENSE.txt). Those notices must be respected for the specific material to which they apply; they do not, by themselves, attribute authorship of this project's strategy logic to a third party. Dependencies and other included components may carry their own licenses and obligations. Review the applicable notices before copying or redistributing any material.

---

**Day Trader India** — transparent Indian-equity research, versioned strategy workflows, and controlled paper simulation.
