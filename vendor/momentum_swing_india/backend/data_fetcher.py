"""
Data layer — pulls daily OHLCV for the universe from Yahoo Finance (yfinance)
and caches it locally so repeated scans on the same day are instant.

Yahoo covers all NSE symbols with the ".NS" suffix, is free, and needs no API
key. Data is EOD-quality: run the scan after 6 PM IST for confirmed daily bars,
or intraday for provisional signals on partial bars.
"""

from __future__ import annotations

import datetime as dt
import logging
import os
from typing import Dict

import pandas as pd

from universe import load_universe, to_yahoo

log = logging.getLogger("data")

_HERE = os.path.dirname(os.path.abspath(__file__))
CACHE_DIR = os.path.join(_HERE, ".cache")
LOOKBACK_DAYS = 420          # ~20 months of calendar days -> >260 trading days
NIFTY_TICKER = "^NSEI"


def _cache_path(day: dt.date) -> str:
    return os.path.join(CACHE_DIR, f"ohlcv_{day.isoformat()}.parquet")


def _standardise(df: pd.DataFrame) -> pd.DataFrame:
    out = df.rename(columns=str.lower)[["open", "high", "low", "close", "volume"]]
    return out.dropna(how="all")


def fetch_all(force: bool = False) -> Dict[str, pd.DataFrame]:
    """Return {symbol: OHLCV df} for the whole universe plus '^NSEI'.

    Cached per calendar day under backend/.cache/.
    """
    os.makedirs(CACHE_DIR, exist_ok=True)
    today = dt.date.today()
    path = _cache_path(today)

    if not force and os.path.exists(path):
        log.info("Loading cached data: %s", path)
        flat = pd.read_parquet(path)
        return {
            sym: g.droplevel(0)
            for sym, g in flat.groupby(level=0)
        }

    import yfinance as yf  # imported lazily so the module loads without it

    symbols = load_universe()
    tickers = [to_yahoo(s) for s in symbols] + [NIFTY_TICKER]
    start = today - dt.timedelta(days=LOOKBACK_DAYS)

    log.info("Downloading %d tickers from Yahoo Finance...", len(tickers))
    raw = yf.download(
        tickers=tickers,
        start=start.isoformat(),
        auto_adjust=True,
        group_by="ticker",
        threads=True,
        progress=False,
    )

    data: Dict[str, pd.DataFrame] = {}
    for sym in symbols + [NIFTY_TICKER]:
        yk = to_yahoo(sym) if sym != NIFTY_TICKER else NIFTY_TICKER
        try:
            df = _standardise(raw[yk])
            if len(df) >= 100:
                data[sym] = df
        except (KeyError, TypeError):
            log.warning("No data for %s", sym)

    if data:
        flat = pd.concat(data, names=["symbol", "date"])
        flat.to_parquet(path)
        # prune old cache files
        for f in os.listdir(CACHE_DIR):
            if f.startswith("ohlcv_") and f != os.path.basename(path):
                os.remove(os.path.join(CACHE_DIR, f))

    log.info("Fetched %d/%d symbols.", len(data), len(tickers))
    return data
