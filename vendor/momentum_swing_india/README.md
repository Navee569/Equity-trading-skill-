# Momentum Swing Scanner — NSE (India)

A complete, self-hosted swing-trading system for Indian cash equities on a
**₹5,00,000** account: a research-backed momentum strategy, a signal-generating
web interface, and Indian-market-aware position sizing with entry, stop-loss,
and two targets on every signal.

![stack](https://img.shields.io/badge/backend-FastAPI-informational)
![data](https://img.shields.io/badge/data-Yahoo%20Finance%20(free%2C%20no%20key)-informational)
![market](https://img.shields.io/badge/market-NSE%20cash%20equities-orange)

## What it does

Every evening, one click:

1. Downloads ~20 months of daily OHLCV for a Nifty 200-style universe (~190
   liquid names) plus the Nifty 50 index from Yahoo Finance (`.NS` tickers,
   free, no API key).
2. Assesses the **market regime** (Nifty vs 50-EMA / 200-SMA) and tells you
   whether new entries are allowed.
3. Ranks the universe on **volatility-adjusted 6-month momentum** (skipping
   the latest week) and keeps the top quintile.
4. Applies trend, liquidity and 52-week-high proximity filters, then checks
   two triggers: a **20-day volume breakout** or a **pullback reclaim of the
   20-EMA**.
5. For each qualifying stock, outputs **entry, stop-loss, T1 (+1.5R),
   T2 (+2.5R)**, and a **position size** from your capital and per-trade risk
   — including net P&L at each level after STT, exchange, stamp, GST and DP
   charges.

Full rules, rationale and risk-management policy: [`docs/strategy.md`](docs/strategy.md).
Evidence base: [`docs/research_notes.md`](docs/research_notes.md).

## Transparency in the UI

Nothing is a black box — every number on screen is explained in place:

- **"How this strategy works"** — a persistent, expandable section in the UI
  covering all 8 stages (universe, momentum ranking, structural filters,
  entry triggers, levels, position sizing, regime, costs/taxes) in plain
  language, right above the daily scan results.
- **Click-to-define glossary** — every ratio and term shown anywhere in the
  UI (Momentum Score, RSI, ATR, EMA, SMA, R-multiple, stop distance %,
  volume ratio, turnover, exposure %, Net P&L, etc.) is clickable and pops
  up its formula plus a short explanation of what it means and why the
  strategy uses it.
- **"How this was calculated"** — each signal card has an expandable
  breakdown showing exactly why the trigger fired, which stop rule won
  (structure vs. ATR cap) and by how much, the R-multiple math behind T1/T2,
  the position-sizing arithmetic (including whether the 20% max-exposure cap
  kicked in), and a gross → costs → net P&L waterfall.

## Quick start

```bash
git clone <your-repo-url> momentum-swing-india
cd momentum-swing-india
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt

uvicorn app:app --app-dir backend --port 8000
```

Open **http://localhost:8000**, set capital and risk %, and hit **Scan market**.
The first scan downloads data (30–90 s); repeat scans the same day are instant
(parquet cache under `backend/.cache/`). Run after **6 PM IST** for confirmed
daily bars.

### Refresh the universe (optional)

```bash
python scripts/update_universe.py   # pulls official Nifty 200 constituents
```

## API

| Endpoint | Description |
|---|---|
| `GET /api/scan?capital=500000&risk_pct=1.0&force=false` | Full scan: regime, signals with levels + sizing, momentum watchlist |
| `GET /api/stock/{symbol}` | Diagnostics for one symbol + 120-day close series |

## Repository layout

```
backend/
  app.py               FastAPI server + endpoints, serves the frontend
  strategy.py          Momentum ranking, filters, triggers, entry/SL/T1/T2
  position_sizing.py   Fixed-fractional sizing + Indian delivery cost model
  data_fetcher.py      yfinance bulk download with daily parquet cache
  universe.py          Bundled Nifty 200-style liquid universe
frontend/
  index.html           Scanner UI (regime ribbon, risk-ladder signal cards,
                       strategy explainer, click-to-define glossary)
docs/
  strategy.md          The strategy document — read this first
  research_notes.md    Literature and evidence summary
scripts/
  update_universe.py   Refresh universe from NSE Indices constituent CSV
```

## Publishing to GitHub

```bash
cd momentum-swing-india
git init -b main
git add .
git commit -m "Momentum swing scanner: strategy, engine, web UI"
gh repo create momentum-swing-india --private --source . --push
# or without gh CLI:
#   create an empty repo on github.com, then
#   git remote add origin git@github.com:<you>/momentum-swing-india.git
#   git push -u origin main
```

## Important limitations

- **EOD signals.** Yahoo data is unofficial; verify levels on your broker's
  chart before placing orders. Corporate actions can distort levels on ex-dates.
- **The scanner cannot see** ASM/GSM surveillance lists, T2T segments, or the
  results calendar — check these manually (rules in `docs/strategy.md` §9).
- **No backtester included** (by design — `strategy.evaluate` is written to be
  reusable by one; see research notes §5).

## Disclaimer

For research and education only. Not investment advice. Not a SEBI-registered
investment adviser. Equity trading involves risk of loss; you are responsible
for your own decisions and compliance with applicable regulations and taxes.

## License

MIT — see [LICENSE](LICENSE).
