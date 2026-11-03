"""
Momentum-Pullback Swing Strategy — signal engine.

Implements the strategy defined in docs/strategy.md:

  Stage 1 (Ranking):   Volatility-adjusted 6M momentum (skip last 5 days),
                       computed over the Nifty 200 universe.
  Stage 2 (Filters):   Trend structure + liquidity + proximity-to-high filters.
  Stage 3 (Trigger):   Either a 20-day breakout on volume expansion (BREAKOUT)
                       or a reclaim of the 20-EMA after a shallow pullback
                       within an uptrend (PULLBACK).
  Stage 4 (Levels):    Entry, initial stop (structure + ATR hybrid),
                       T1 at +1.5R, T2 at +2.5R.

All functions operate on a pandas DataFrame with columns:
  ['open', 'high', 'low', 'close', 'volume'] indexed by date (ascending).
"""

from __future__ import annotations

from dataclasses import dataclass, asdict
from typing import Optional

import numpy as np
import pandas as pd

# ----------------------------------------------------------------------------
# Strategy parameters (single source of truth — mirrored in docs/strategy.md)
# ----------------------------------------------------------------------------
PARAMS = {
    # Momentum ranking
    "mom_lookback": 126,        # ~6 months of trading days
    "mom_skip": 5,              # skip most recent week (short-term reversal)
    "mom_top_pct": 0.20,        # top quintile qualifies for Stage 2

    # Trend / structure filters
    "ema_fast": 20,
    "ema_slow": 50,
    "sma_long": 200,
    "high_52w_proximity": 0.25, # close within 25% of 52-week high

    # Liquidity filters
    "min_price": 50.0,          # avoid penny / circuit-prone names
    "max_price": 10000.0,       # keep lot-level granularity for 5L capital
    "min_avg_turnover_cr": 5.0, # 20-day avg daily turnover >= 5 crore INR

    # Trigger definitions
    "breakout_lookback": 20,
    "volume_expansion": 1.5,    # volume >= 1.5x 20-day average
    "pullback_rsi_floor": 35,   # RSI(14) must hold this floor through the pullback
    "rsi_len": 14,

    # Risk / levels
    "atr_len": 14,
    "atr_stop_mult": 2.0,
    "t1_r": 1.5,
    "t2_r": 2.5,
    "max_stop_pct": 0.08,       # reject setups needing > 8% stop distance
}


# ----------------------------------------------------------------------------
# Indicator helpers
# ----------------------------------------------------------------------------
def ema(s: pd.Series, span: int) -> pd.Series:
    return s.ewm(span=span, adjust=False).mean()


def sma(s: pd.Series, window: int) -> pd.Series:
    return s.rolling(window).mean()


def rsi(close: pd.Series, length: int = 14) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0.0)
    loss = -delta.clip(upper=0.0)
    avg_gain = gain.ewm(alpha=1 / length, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1 / length, adjust=False).mean()
    rs = avg_gain / avg_loss.replace(0, np.nan)
    return 100 - (100 / (1 + rs))


def atr(df: pd.DataFrame, length: int = 14) -> pd.Series:
    prev_close = df["close"].shift(1)
    tr = pd.concat(
        [
            df["high"] - df["low"],
            (df["high"] - prev_close).abs(),
            (df["low"] - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    return tr.ewm(alpha=1 / length, adjust=False).mean()


# ----------------------------------------------------------------------------
# Stage 1 — momentum score
# ----------------------------------------------------------------------------
def momentum_score(df: pd.DataFrame) -> Optional[float]:
    """Volatility-adjusted 6M momentum, skipping the most recent week.

    score = compounded return over [t-131, t-5] / annualised daily vol
    (a Sharpe-style ratio; penalises jumpy, gap-driven momentum).
    """
    p = PARAMS
    close = df["close"].dropna()
    need = p["mom_lookback"] + p["mom_skip"] + 1
    if len(close) < need:
        return None
    window = close.iloc[-(p["mom_lookback"] + p["mom_skip"]): -p["mom_skip"]]
    ret = window.iloc[-1] / window.iloc[0] - 1.0
    daily = window.pct_change().dropna()
    vol = daily.std() * np.sqrt(252)
    if vol == 0 or np.isnan(vol):
        return None
    return float(ret / vol)


# ----------------------------------------------------------------------------
# Stage 2–4 — qualification, trigger, levels
# ----------------------------------------------------------------------------
@dataclass
class Signal:
    symbol: str
    setup: str                 # "BREAKOUT" | "PULLBACK"
    close: float
    entry: float               # suggested entry (next-day stop order level)
    stop: float
    t1: float
    t2: float
    risk_per_share: float
    stop_pct: float
    stop_basis: str            # "structure" | "atr_cap" — which rule set the stop
    swing_low: float           # raw swing low before the 0.3% buffer
    atr_stop_level: float      # entry - atr_stop_mult * ATR (the alternative stop)
    trigger_ref: float         # level broken/reclaimed (20d prior high, or 20-EMA)
    atr: float
    rsi: float
    mom_score: float
    mom_rank: Optional[int]
    ret_6m: float
    ret_3m: float
    ret_1m: float
    dist_52w_high_pct: float
    avg_turnover_cr: float
    volume_ratio: float

    def to_dict(self) -> dict:
        d = asdict(self)
        for k, v in d.items():
            if isinstance(v, (np.floating, np.integer)):
                d[k] = float(v)
        return d


def _liquidity_ok(df: pd.DataFrame) -> tuple[bool, float]:
    p = PARAMS
    turnover = (df["close"] * df["volume"]).rolling(20).mean().iloc[-1] / 1e7  # crore
    price = df["close"].iloc[-1]
    ok = (
        not np.isnan(turnover)
        and turnover >= p["min_avg_turnover_cr"]
        and p["min_price"] <= price <= p["max_price"]
    )
    return ok, float(turnover) if not np.isnan(turnover) else 0.0


def evaluate(symbol: str, df: pd.DataFrame, mom: float) -> Optional[Signal]:
    """Run Stages 2–4 on a stock that already passed the momentum rank cut.

    Returns a Signal if the stock has an actionable setup today, else None.
    """
    p = PARAMS
    df = df.dropna(subset=["close", "high", "low", "volume"])
    if len(df) < 260:
        return None

    liq_ok, turnover = _liquidity_ok(df)
    if not liq_ok:
        return None

    close = df["close"]
    c = float(close.iloc[-1])

    ema20 = ema(close, p["ema_fast"])
    ema50 = ema(close, p["ema_slow"])
    sma200 = sma(close, p["sma_long"])
    rsi14 = rsi(close, p["rsi_len"])
    atr14 = atr(df, p["atr_len"])

    a = float(atr14.iloc[-1])
    r = float(rsi14.iloc[-1])
    hi52 = float(close.rolling(252).max().iloc[-1])
    dist_high = (hi52 - c) / hi52

    # ---- Stage 2: structural trend filters -------------------------------
    if not (c > ema50.iloc[-1] > sma200.iloc[-1]):
        return None
    if dist_high > p["high_52w_proximity"]:
        return None

    # ---- Stage 3: trigger --------------------------------------------------
    vol20 = df["volume"].rolling(20).mean().iloc[-1]
    vol_ratio = float(df["volume"].iloc[-1] / vol20) if vol20 > 0 else 0.0

    hh20_prior = float(df["high"].iloc[-(p["breakout_lookback"] + 1):-1].max())
    breakout = c > hh20_prior and vol_ratio >= p["volume_expansion"]

    # Pullback-reclaim: was below EMA20 within last 5 sessions, closed back
    # above it today, RSI never lost the 40 floor, and EMA20 still > EMA50.
    below_recent = (close.iloc[-6:-1] < ema20.iloc[-6:-1]).any()
    reclaimed = c > ema20.iloc[-1] and float(close.iloc[-2]) <= float(ema20.iloc[-2]) * 1.005
    rsi_held = (rsi14.iloc[-6:] > p["pullback_rsi_floor"]).all()
    pullback = below_recent and reclaimed and rsi_held and ema20.iloc[-1] > ema50.iloc[-1]

    if breakout:
        setup = "BREAKOUT"
        entry = round(c * 1.0025, 2)                      # buy-stop just above close
        swing_low = float(df["low"].iloc[-5:].min())
        trigger_ref = hh20_prior
    elif pullback:
        setup = "PULLBACK"
        entry = round(max(c, float(df["high"].iloc[-1])) * 1.0015, 2)
        swing_low = float(df["low"].iloc[-10:].min())     # pullback low
        trigger_ref = float(ema20.iloc[-1])
    else:
        return None

    # ---- Stage 4: levels ---------------------------------------------------
    # Structure stop (below swing low) but capped at atr_stop_mult * ATR
    # from entry so a distant swing low never forces an oversized stop.
    structure_stop = round(swing_low * 0.997, 2)
    atr_stop_level = round(entry - p["atr_stop_mult"] * a, 2)
    stop = max(structure_stop, atr_stop_level)
    stop_basis = "structure" if stop == structure_stop else "atr_cap"
    risk = entry - stop
    if risk <= 0:
        return None
    stop_pct = risk / entry
    if stop_pct > p["max_stop_pct"]:
        return None                                        # too wide for 5L account

    t1 = round(entry + p["t1_r"] * risk, 2)
    t2 = round(entry + p["t2_r"] * risk, 2)

    def _ret(n: int) -> float:
        return float(c / close.iloc[-n] - 1.0) if len(close) > n else np.nan

    return Signal(
        symbol=symbol, setup=setup, close=round(c, 2), entry=entry, stop=stop,
        t1=t1, t2=t2, risk_per_share=round(risk, 2), stop_pct=round(stop_pct, 4),
        stop_basis=stop_basis, swing_low=round(swing_low, 2),
        atr_stop_level=atr_stop_level, trigger_ref=round(trigger_ref, 2),
        atr=round(a, 2), rsi=round(r, 1), mom_score=round(mom, 3), mom_rank=None,
        ret_6m=round(_ret(126), 4), ret_3m=round(_ret(63), 4),
        ret_1m=round(_ret(21), 4), dist_52w_high_pct=round(dist_high, 4),
        avg_turnover_cr=round(turnover, 1), volume_ratio=round(vol_ratio, 2),
    )


def market_regime(nifty: pd.DataFrame) -> dict:
    """Regime filter on Nifty 50: new entries only when index is constructive."""
    close = nifty["close"].dropna()
    e50 = ema(close, 50)
    s200 = sma(close, 200)
    c = float(close.iloc[-1])
    bull = c > float(e50.iloc[-1])
    above200 = c > float(s200.iloc[-1]) if not np.isnan(s200.iloc[-1]) else True
    if bull and above200:
        state, advice = "RISK-ON", "Full position sizing permitted."
    elif above200:
        state, advice = "CAUTION", "Index below 50-EMA. Halve position sizes; breakout setups only."
    else:
        state, advice = "RISK-OFF", "Index below 200-SMA. No new entries; manage open positions only."
    return {
        "state": state,
        "advice": advice,
        "nifty_close": round(c, 2),
        "nifty_ema50": round(float(e50.iloc[-1]), 2),
        "nifty_sma200": round(float(s200.iloc[-1]), 2) if not np.isnan(s200.iloc[-1]) else None,
    }
