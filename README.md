# Day Trader India

**A research-first, paper-trading platform for Indian equities.**

Day Trader India brings market screening, technical analysis, risk planning, historical replay, company research and paper-portfolio workflows into one Python application—with a responsive dashboard and a deployable Linux service.

Built for the Indian market, the project adapts selected trading-research workflows to NSE/BSE data sources and Indian market conventions. It is an independent implementation inspired by the [MIT-licensed day-trader-skill](https://github.com/Jakeschincariol/day-trader-skill); it is not affiliated with the upstream project.

> **Paper trading only.** This repository does not connect to a broker for live order placement and does not execute real-money trades. Research signals, simulated fills and historical results are not investment advice or evidence of future profitability.

---

## At a glance

| | |
|---|---|
| **Market focus** | Indian equities; NSE-first workflows |
| **Core runtime** | Python 3.11+ |
| **Dependencies** | Python standard library for the core CLI and test suite |
| **Market data** | Configurable read-only provider adapters; source and freshness are reported |
| **Interfaces** | Command-line tools and responsive local dashboard |
| **Deployment** | Windows development; Linux/Docker server deployment |
| **Execution boundary** | Paper research and simulation only—no live broker orders |

## What it does

### Market research and screening
- Opening-range and intraday technical analysis using completed candles.
- Daily and market-wide screening workflows.
- NSE equity-universe and optional BSE security-master utilities.
- Explicit handling of missing, stale, malformed or incomplete market data.
- Dated research reports and candidate watchlists.

### Strategy research
- Intraday, swing and positional research workflows.
- Momentum, breadth, ranking and market-regime inputs where supported by the selected strategy.
- Entry-session planning, candidate ranking and documented exclusion reasons.
- Historical replay and backtesting tools for supported strategies.

**Important:** A screening result or a staged paper candidate is not an executed trade. Backtest support is strategy-specific; do not assume every strategy has a complete historical performance study. Review the relevant strategy report and validation evidence before interpreting results.

### Risk and paper-portfolio controls
- Hypothetical position sizing, stop and target planning.
- Paper budget and risk checks before simulated tickets.
- Simulated approvals, fills, holdings and portfolio records.
- Emergency controls for stopping new paper entries while retaining protective monitoring.
- Alerts and event records for paper workflows.

### Company and market context
- NSE filing, earnings and insider-disclosure research.
- Company and market headline context.
- Optional AI-assisted analyst workflows using configured providers.
- Source-aware reports intended to support review—not replace it.

### Dashboard and deployment
- Responsive dashboard for monitoring research and paper activity.
- Settings for supported local data and AI-provider credentials.
- Background paper-monitor and notification workflows where configured.
- Docker-based Linux deployment documentation.

## How it fits together

1. **Collect** — retrieve market, calendar and company-context data from configured sources.
2. **Validate** — check timestamps, candle completeness, source quality and session eligibility.
3. **Screen** — calculate strategy-specific setups, rankings and exclusions.
4. **Review risk** — evaluate hypothetical sizing, exposure and entry/exit constraints.
5. **Simulate** — stage or record paper actions according to the relevant workflow.
6. **Monitor** — retain dated events, reports and portfolio state for inspection.

Each stage can reject incomplete or unverified inputs. A connected dashboard or market-data stream alone does not prove that a valid entry exists.

## Data sources and provenance

Provider support depends on local configuration and account access.

- **Upstox:** optional read-only Analytics/market-data access.
- **FYERS:** optional historical market-data adapter for NSE cash equities.
- **Yahoo Finance:** unofficial fallback for selected research workflows; may be delayed, incomplete, rate-limited or unavailable.
- **NSE/BSE public sources:** security masters, daily reports, filings and calendar information where supported.

The application does not treat all sources as interchangeable. It records provider and date context, avoids silently filling missing candles, and may fail closed when required evidence is unavailable.

**Provider adapters are not proof of live-data validation.** Account-based feeds, exchange-session behavior and instrument-level data quality must be validated in the environment where the software is deployed. Never use unofficial Yahoo quotes as an execution price source.

## Quick start

### Requirements
- Windows 10/11 or Linux
- Python 3.11 or newer
- Internet access for workflows that retrieve public data
- Optional provider credentials for account-based market-data access

The core CLI and tests use Python's standard library; individual optional integrations may have their own configuration requirements.

### Run the test suite

From the repository root:

```bash
python -m unittest discover -s tests -v
python -m compileall -q india_trader
python -m india_trader doctor
```

### Try the research CLI

```bash
# Inspect local environment and configuration
python -m india_trader doctor

# Analyze a ticker using configured read-only data sources
python -m india_trader orb RELIANCE

# Run a daily market scan
python -m india_trader scanner daily --show 20

# Run an opening-range scan
python -m india_trader scanner orb --at 10:15 --show 20

# Replay your own verified OHLCV history
python -m india_trader backtest --csv path/to/verified_history.csv --out trader/replay.json
```

Commands and options evolve; use `python -m india_trader --help` and the command-specific `--help` output for the checked-out version.

### Use your own historical data

For offline candle analysis, provide a CSV with:

```text
timestamp,open,high,low,close,volume
```

Timestamps should include an explicit UTC offset (for example, `2026-10-28T09:15:00+05:30`). Use verified data and check for missing sessions, corporate actions, symbol mapping and volume quality before interpreting results.

The bundled `examples/SYNTHETIC_TEST_BARS.csv` contains **synthetic test data**, not real market history. A successful example run is not evidence of strategy profitability.

## Dashboard and server deployment

The project includes documentation for the responsive dashboard and a private Linux Docker deployment.

- [Stage 6 — Mobile dashboard](STAGE6_MOBILE_FRONTEND.md)
- [Stage 7 — Server deployment](STAGE7_SERVER_DEPLOYMENT.md)
- [Paper-trading acceptance checklist](VALIDATION_CHECKLIST.md)

Use the acceptance checklist to verify the complete paper workflow in the target environment. A healthy web dashboard does not by itself prove that scanners, data providers, scheduled jobs or paper workers are healthy.

## AI analyst integrations

Optional analyst workflows can use configured Gemini, GroqCloud and Mistral providers. Review provider setup, credential handling, usage limits and portfolio initialization before enabling them.

- [AI providers and paper portfolios](AI_PROVIDERS_AND_PORTFOLIOS.md)
- [Automatic company context and source verification](AUTOMATIC_COMPANY_CONTEXT.md)

API keys and access tokens must remain in local ignored secret storage or the deployment's secret manager. **Never commit credentials or paste them into issues, logs or screenshots.**

## Documentation

| Guide | What it covers |
|---|---|
| [Stage 3 — Market engine](STAGE3_MARKET_ENGINE.md) | Read-only market data, streaming and provider behavior |
| [Stage 5 — Paper lifecycle](STAGE5_PAPER_LIFECYCLE.md) | Paper entries, exits, exposure controls and emergency stop |
| [Stage 6 — Mobile dashboard](STAGE6_MOBILE_FRONTEND.md) | Responsive dashboard and browser notifications |
| [Stage 7 — Server deployment](STAGE7_SERVER_DEPLOYMENT.md) | Linux and Docker deployment |
| [Provider validation](B1_PROVIDER_VALIDATION.md) | Provider checks and what their results establish |
| [Provider cross-check](B2_PROVIDER_CROSSCHECK.md) | Comparing independent candle sources |
| [Provider fixtures](B3_PROVIDER_FIXTURES.md) | Recording and replaying redacted provider responses |
| [Token refresh](PROVIDER_TOKEN_REFRESH.md) | Provider token status and renewal |
| [Validation checklist](VALIDATION_CHECKLIST.md) | End-to-end paper-session acceptance |
| [QA report](QA_REPORT.md) | Test and validation evidence |
| [Changelog](CHANGELOG.md) | Project changes |

Additional strategy, workflow and source-audit documentation is available in the repository's `docs/`, `.agents/skills/` and root-level guide files.

## Safety, limitations and honest status

This project is deliberately designed around research and simulation—not live execution.

- **No live trading:** no broker order placement, exchange order routing or real-money execution.
- **No guaranteed fills:** paper fills and hypothetical prices do not model actual exchange matching.
- **No guaranteed data quality:** public and account-based data sources can be delayed, incomplete or unavailable.
- **No automatic profitability claim:** backtests and replays are exploratory and depend on the strategy, data and assumptions used.
- **Costs and slippage matter:** results that omit brokerage, taxes, spread, slippage, liquidity or market impact can materially overstate outcomes.
- **Calendars and corporate actions matter:** verify exchange notices, instrument eligibility, adjustments and session rules.
- **AI output needs review:** model-generated analysis can be incomplete or wrong; it must not bypass deterministic risk and data checks.

For any result, inspect its source timestamps, provider, coverage, exclusions, assumptions and validation status. A status such as `SCANNED` or `STAGED` does not mean a trade was filled.

## Project lineage and license

This is an independent India-focused adaptation inspired by the [MIT-licensed day-trader-skill](https://github.com/Jakeschincariol/day-trader-skill). Review the repository's license and attribution files for the applicable terms of this implementation and its included materials.

---

**Built for transparent market research. Designed to fail closed when required evidence is missing.**
