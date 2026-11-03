"""
Momentum Swing Scanner — FastAPI backend.

Run from the repo root:
    uvicorn app:app --app-dir backend --reload --port 8000
then open http://localhost:8000

Endpoints
---------
GET /api/scan?capital=500000&risk_pct=1.0&force=false
    Full pipeline: fetch data -> momentum rank -> filters -> triggers ->
    levels -> position sizing. Returns market regime + qualifying signals
    + the top-quintile momentum leaderboard (watchlist).

GET /api/stock/{symbol}
    Momentum diagnostics for one symbol (whether or not it qualifies today).
"""

from __future__ import annotations

import logging
from typing import Optional

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
import numpy as np
import os

from data_fetcher import fetch_all, NIFTY_TICKER
from position_sizing import SizingConfig, size_position
from strategy import PARAMS, evaluate, market_regime, momentum_score

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
log = logging.getLogger("app")

app = FastAPI(title="Momentum Swing Scanner (NSE)", version="1.0.0")

_HERE = os.path.dirname(os.path.abspath(__file__))
FRONTEND = os.path.normpath(os.path.join(_HERE, "..", "frontend"))


def _rank_universe(data: dict) -> list[tuple[str, float]]:
    scores = []
    for sym, df in data.items():
        if sym == NIFTY_TICKER:
            continue
        s = momentum_score(df)
        if s is not None and np.isfinite(s):
            scores.append((sym, s))
    scores.sort(key=lambda x: x[1], reverse=True)
    return scores


@app.get("/api/scan")
def scan(
    capital: float = Query(500_000, ge=10_000, le=1e9),
    risk_pct: float = Query(1.0, ge=0.1, le=5.0, description="% of capital risked per trade"),
    force: bool = Query(False, description="Bypass today's cache and re-download"),
):
    try:
        data = fetch_all(force=force)
    except Exception as e:  # network / Yahoo failure
        raise HTTPException(502, f"Data download failed: {e}")

    if NIFTY_TICKER not in data:
        raise HTTPException(502, "Nifty index data unavailable; cannot assess regime.")

    regime = market_regime(data[NIFTY_TICKER])
    ranked = _rank_universe(data)
    n_top = max(10, int(len(ranked) * PARAMS["mom_top_pct"]))
    top = ranked[:n_top]

    cfg = SizingConfig(capital=capital, risk_pct=risk_pct / 100.0)
    signals, watchlist = [], []

    for rank, (sym, score) in enumerate(top, start=1):
        sig = evaluate(sym, data[sym], score)
        row = {"symbol": sym, "mom_rank": rank, "mom_score": round(score, 3)}
        if sig is not None:
            sig.mom_rank = rank
            d = sig.to_dict()
            d["sizing"] = size_position(sig.entry, sig.stop, sig.t1, sig.t2, cfg)
            signals.append(d)
        else:
            df = data[sym]
            c = float(df["close"].iloc[-1])
            hi52 = float(df["close"].rolling(252).max().iloc[-1])
            row.update({
                "close": round(c, 2),
                "dist_52w_high_pct": round((hi52 - c) / hi52, 4),
            })
            watchlist.append(row)

    return {
        "as_of": str(data[NIFTY_TICKER].index[-1].date()),
        "regime": regime,
        "params": PARAMS,
        "config": {"capital": capital, "risk_pct": risk_pct,
                   "max_position_pct": cfg.max_position_pct * 100,
                   "max_open_positions": cfg.max_open_positions},
        "universe_size": len(data) - 1,
        "ranked_count": len(ranked),
        "signals": signals,
        "watchlist": watchlist[:30],
    }


@app.get("/api/stock/{symbol}")
def stock_detail(symbol: str, capital: float = 500_000, risk_pct: float = 1.0):
    symbol = symbol.upper()
    data = fetch_all()
    if symbol not in data:
        raise HTTPException(404, f"{symbol} not in universe or no data.")
    df = data[symbol]
    score = momentum_score(df)
    if score is None:
        raise HTTPException(422, "Insufficient history for momentum score.")
    sig = evaluate(symbol, df, score)
    out = {"symbol": symbol, "mom_score": round(score, 3), "qualifies": sig is not None}
    if sig is not None:
        cfg = SizingConfig(capital=capital, risk_pct=risk_pct / 100.0)
        d = sig.to_dict()
        d["sizing"] = size_position(sig.entry, sig.stop, sig.t1, sig.t2, cfg)
        out["signal"] = d
    # last 120 closes for charting
    tail = df["close"].dropna().iloc[-120:]
    out["series"] = {
        "dates": [str(d.date()) for d in tail.index],
        "close": [round(float(v), 2) for v in tail.values],
    }
    return out


# ---- static frontend --------------------------------------------------------
@app.get("/")
def index():
    return FileResponse(os.path.join(FRONTEND, "index.html"))

app.mount("/static", StaticFiles(directory=FRONTEND), name="static")
