<div align="center">

# Day Trader India

### Evidence-first market research and paper trading for Indian equities

A Python-based research platform combining versioned intraday, swing and positional strategies with source-aware market data, deterministic risk controls, simulated portfolios and a private mobile-friendly operations dashboard.

![Python 3.11](https://img.shields.io/badge/Python-3.11-3776AB?logo=python&logoColor=white)
![Docker Compose](https://img.shields.io/badge/Deployment-Docker%20Compose-2496ED?logo=docker&logoColor=white)
![Market](https://img.shields.io/badge/Market-India%20Cash%20Equities-0F766E)
![Mode](https://img.shields.io/badge/Mode-Paper%20Only-B45309)

</div>

> [!IMPORTANT]
> **Paper trading only.** This project is for market research and simulated trading. It has no live-money order-submission path. A scan, ranking, AI decision, staged paper entry or simulated fill is not an exchange execution, investment advice or evidence of future returns.

---

## At a glance

| | |
|---|---|
| **Market focus** | Indian cash equities, with the integrated automated paper-buy workflow gated by verified NIFTY 500 membership |
| **Trading horizons** | Intraday, swing and positional |
| **Market-data approach** | Read-only provider adapters, NSE public sources, explicit timestamps and source-quality checks |
| **Strategy framework** | Separately versioned strategy, risk, cost and exit policies |
| **Portfolio engine** | Simulated orders, fills, holdings, cash, modeled charges and P&L |
| **AI layer** | Optional analyst and judge workflow behind deterministic controls |
| **Operations** | React/TypeScript dashboard, FastAPI backend and Docker Compose workers |

## What it does

Day Trader India is built around a controlled research-to-simulation workflow:

1. **Establish the market context.** Resolve the NSE session and verify the eligible universe.
2. **Collect evidence.** Load completed price history and the source, timestamp, corporate-action and event evidence required by the selected strategy.
3. **Run a versioned strategy.** Produce dated rankings, signals, exclusions and an auditable report.
4. **Review candidates.** Use the configured AI workflow when enabled. AI output cannot bypass missing evidence or deterministic controls.
5. **Apply risk checks.** Revalidate entry conditions, sizing, exposure, cash, liquidity and portfolio limits.
6. **Simulate and reconcile.** Record paper orders and fills in the local ledger, then monitor positions, exits, costs and P&L.

Each stage has its own status. For example, `SCANNED` means research ran, and `STAGED` means a paper entry was staged. Neither means a simulated fill occurred. A simulated fill is never described as a real broker execution.

## Strategy horizons

The project keeps strategy profiles separate by horizon and version. The active profile should always be read from the report or portfolio state rather than inferred from a dashboard label.

| Horizon | Strategy profiles |
|---|---|
| **Intraday** | Legacy Intraday ORB; Gemini Intraday ORB |
| **Swing** | Legacy Momentum Swing; Gemini Donchian Swing; Four-Stock Participation Swing |
| **Positional** | Legacy Clenow Positional; Gemini Monthly Momentum |

### Intraday

The Opening Range Breakout workflow prepares a bounded candidate list and then requires confirmation from completed market data. A preselected symbol is not an entry signal. Paper entry checks can require a verified NSE session, completed broker candles, fresh quote and bid/ask evidence, positive volume, acceptable spread and independent risk approval.

### Swing

Swing research includes Donchian and momentum-based profiles, plus the Four-Stock Participation profile. The latter uses completed-session relative strength, volume pressure and market-breadth conditions to rank eligible securities, with a four-position participation limit and a rule-based future entry session.

A swing candidate is not bought merely because it appears in a ranking. The entry session, current price action, fresh execution-quality evidence, portfolio capacity and the selected profile's gates still apply.

### Positional

The positional horizon includes monthly momentum research and a separately preserved legacy profile. Its screening schedule and evidence requirements differ from intraday and swing. A month-end or periodic ranking is research output—not an automatic order.

### Strategy authorship

The strategy designs and trading rules maintained in this project are developed by the repository owner. Strategy profiles are versioned so that results can be tied to the exact rules and policy set used for a run.

## Data and evidence

The system keeps provider identity and timestamps attached to market evidence. It does not silently merge conflicting feeds or treat every configured source as equally reliable.

| Source | Role | Important limitation |
|---|---|---|
| **Upstox** | Read-only market-data integration for quotes, candles and stream workflows | A configured token does not prove that it is valid, fresh or sufficiently permissioned |
| **FYERS** | Optional read-only market-data and historical-candle adapter | Requires a separately configured data account and current token |
| **Yahoo Finance** | Fallback for selected research and historical-data tasks | Unofficial; may be delayed, incomplete, rate-limited or unavailable. It is not broker-verified entry evidence |
| **NSE public sources** | Index membership, calendars, filings, daily reports and corporate-event research | Public endpoints and archives can be incomplete, change format or become unavailable |

The integrated automated paper-buy workflow is restricted to a verified official NIFTY 500 universe. If membership cannot be verified, the system should block new entries rather than widen the universe silently.

Data-quality gates may block a scan, exclude an affected security or prevent staging. Corporate-action and price-adjustment reviews are security-specific: an unresolved price series must not be treated as verified. Existing holdings are retained in the portfolio record even when a security becomes ineligible for new entries.

**Configured does not mean validated.** Provider credentials, permissions, expiry, instrument coverage, market-hour behavior and data freshness must be checked in the actual deployment. Never commit tokens, API keys, dashboard access keys or Codex login files.

## Risk and paper portfolio controls

The paper engine models the lifecycle of an order without sending it to an exchange. Controls include:

- Available cash, reserved cash, order sizing, position limits and portfolio exposure.
- Entry windows, price movement, spread, volume and participation constraints.
- Stop, target, trailing and time-based exit policies where supported by the active profile.
- Duplicate-signal and duplicate-order protection.
- Modeled brokerage, statutory charges, slippage and other configured costs.
- A stop-new-entries control that blocks additional paper buys while preserving protective monitoring.

The **JSON paper ledger is authoritative** for simulated cash, orders, fills, holdings and P&L. The operations database supports worker coordination, health and event records; it is not the portfolio ledger.

When fresh exit evidence is unavailable, an open paper position must remain visibly unresolved. The system must not invent a quote, mark or simulated fill to make the portfolio look complete. Modeled costs and marks are assumptions or estimates, not broker contract-note values.

## AI-assisted research

The optional AI committee supports independently configured analysts and a separate judge workflow. Provider adapters documented by the project include Gemini, GroqCloud, Mistral, Codex CLI, Ollama and LM Studio, subject to the selected model and local configuration.

AI is an analysis layer—not an execution authority. Model output remains subject to strategy contracts, source validation, entry confirmation, historical-replay gates where required and independent risk checks. Provider limits and free-tier eligibility are account-specific. The project does not silently switch to an unapproved paid fallback.

Configuration and portfolio setup: [AI Providers and Portfolios](AI_PROVIDERS_AND_PORTFOLIOS.md).

## Dashboard and operations

The responsive React and TypeScript dashboard connects to a FastAPI backend and presents the research and paper account state in a browser. Depending on the configured services, it provides:

- Account cash, holdings, modeled P&L, session status and feed freshness.
- Scanner coverage, ranked candidates, source quality and research reports.
- AI analyst decisions, debate records, risks and expiry.
- Paper orders, simulated fills, open positions, closed trades and costs.
- Strategy, data-provider, risk and notification settings.

Optional background browser alerts are delivered by a separate notification worker. Delivery depends on browser permission, push-service availability and the server remaining online; push notifications are not an emergency or trading-control channel.

## Deployment

The primary server deployment uses Docker Compose on a persistent Linux host. The frontend is bound to host loopback by default; the documented phone-access route uses private Tailscale Serve rather than exposing the dashboard directly to the public internet.

### Start the default stack

On a Linux host with Docker Engine and the Compose plugin installed:

```bash
git clone https://github.com/Navee569/Equity-trading-skill-.git
cd Equity-trading-skill-

cp .env.example .env
docker compose up -d --build
docker compose ps
```

Check application and worker status:

```bash
docker compose exec backend python -m india_trader deploy status
docker compose logs --tail=100 backend scanner committee paper
```

The default dashboard address on the host is:

```text
http://127.0.0.1:8787
```

The stack can start without provider credentials, but it cannot create fresh broker-verified paper entries until the required read-only market-data access is configured and passes validation. Follow the deployment guide for dashboard authentication, provider secrets, Codex setup, backups, health checks and private phone access.

- [Stage 7 — Private Linux Deployment](STAGE7_SERVER_DEPLOYMENT.md)
- [Stage 6 — Mobile Dashboard](STAGE6_MOBILE_FRONTEND.md)
- [Provider Validation](B1_PROVIDER_VALIDATION.md)
- [Provider Cross-check](B2_PROVIDER_CROSSCHECK.md)

### Optional deployment components

- **Upstox:** use `compose.upstox.yaml` with the documented secret-file setup.
- **FYERS:** use `compose.fyers.yaml` with its non-trading app credentials.
- **PostgreSQL:** use `compose.postgres.yaml` for the operations database. The JSON paper ledger remains authoritative.

Do not place credentials in Git, screenshots, chat messages, Docker command history or public issue reports. Do not publish the dashboard port or enable Tailscale Funnel.

## Local development and checks

The project targets Python 3.11. Install only the optional dependency groups required by the part of the application you are running. For example:

```bash
python -m venv .venv

# Linux
source .venv/bin/activate

# Windows PowerShell
# .venv\Scripts\Activate.ps1

python -m pip install --upgrade pip
python -m pip install -r requirements-web.txt
```

For the read-only provider SDKs, install `requirements-market-data.txt`. For the optional PostgreSQL operations database, install `requirements-postgres.txt`. The Docker image defines its own runtime dependencies.

Run the offline regression suite and basic checks from the repository root:

```bash
python -m compileall -q india_trader
python -m unittest discover -s tests -v
python -m india_trader doctor
python -m india_trader --help
```

These commands check software behavior in the environment where they run. They do not prove that a provider account works, that a live market feed is complete, that a Linux deployment is healthy or that a strategy is profitable.

## Backtesting and validation

Backtesting and replay coverage is **strategy- and version-specific**. Do not assume that a test or replay for one strategy validates every profile in the repository.

Before interpreting any result, record:

- Strategy ID and version, selected profile and portfolio configuration.
- Data source, exchange session, timestamps, information cutoff and universe membership.
- Missing data, excluded securities and corporate-action treatment.
- Entry and exit timing, fill assumptions, costs, slippage and liquidity constraints.
- Whether the result uses synthetic fixtures, historical data, simulated execution or an observed paper session.

The A6 autonomous replay uses saved **synthetic fixtures** and a mocked AI adapter. It is an integration regression—not a calibrated historical strategy backtest. Unit-test success is not evidence of performance on real NSE sessions.

Useful references:

- [A6 — Autonomous Replay](A6_AUTONOMOUS_REPLAY.md)
- [Paper-trading Validation Checklist](VALIDATION_CHECKLIST.md)
- [QA Report and Recorded Validation Limits](QA_REPORT.md)
- [Paper Engine Accounting](PAPER_ENGINE_ACCOUNTING.md)
- [Changelog](CHANGELOG.md)

## Project documentation

| Guide | What it covers |
|---|---|
| [Stage 1 — Strategy Contracts](STAGE1_AUDIT.md) | Versioned strategy, risk, cost and exit-policy identity |
| [Stage 2 — Data Integration](STAGE2_DATA_INTEGRATION.md) | Market-data providers and source handling |
| [Stage 3 — Market Engine](STAGE3_MARKET_ENGINE.md) | Scanner, market session and stream workflows |
| [Stage 4 — AI Committee](STAGE4_AI_COMMITTEE.md) | Analyst review and AI decision workflow |
| [Stage 5 — Paper Lifecycle](STAGE5_PAPER_LIFECYCLE.md) | Simulated orders, fills, risk, exits and accounting |
| [Stage 6 — Mobile Frontend](STAGE6_MOBILE_FRONTEND.md) | Browser dashboard and settings |
| [Stage 7 — Server Deployment](STAGE7_SERVER_DEPLOYMENT.md) | Persistent Docker Compose hosting |
| [AI Providers and Portfolios](AI_PROVIDERS_AND_PORTFOLIOS.md) | AI provider configuration and paper-account setup |
| [Automatic Company Context](AUTOMATIC_COMPANY_CONTEXT.md) | Earnings, filings, news and issuer context |
| [Validation Checklist](VALIDATION_CHECKLIST.md) | End-to-end paper-session acceptance criteria |
| [QA Report](QA_REPORT.md) | Recorded software checks and open validation gaps |
| [Changelog](CHANGELOG.md) | Chronological project changes |

Additional specifications, workflow audits and repository-local agent skills are maintained in `.agents/`.

---

<div align="center">

**Day Trader India**

*Research with evidence. Validate every gate. Simulate with discipline.*

</div>
