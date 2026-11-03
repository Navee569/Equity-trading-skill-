"""
Position sizing and Indian delivery-trade cost model.

Sizing rule (fixed-fractional):
    risk_amount   = capital * risk_pct              (default 1% of 5,00,000 = 5,000)
    raw_qty       = risk_amount / (entry - stop)
    qty           = floor(raw_qty), then capped so that
                    qty * entry <= capital * max_position_pct (default 20%)

Cost model (NSE cash delivery, discount broker, FY 2025-26 rates):
    Brokerage      : 0 (delivery on Zerodha/Groww-style discount brokers)
    STT            : 0.1% on buy + 0.1% on sell
    Exchange txn   : 0.00297% (NSE) each side
    SEBI charges   : 10 / crore each side
    Stamp duty     : 0.015% on buy only
    GST            : 18% on (brokerage + exchange txn + SEBI)
    DP charge      : ~15.93 INR per sell scrip (flat, incl. GST)
"""

from __future__ import annotations

import math
from dataclasses import dataclass


@dataclass
class SizingConfig:
    capital: float = 500_000.0
    risk_pct: float = 0.01           # 1% of capital risked per trade
    max_position_pct: float = 0.20   # no single name > 20% of capital
    max_open_positions: int = 5


def delivery_costs(buy_value: float, sell_value: float) -> float:
    """Approximate round-trip statutory costs for an NSE delivery trade (INR)."""
    stt = 0.001 * (buy_value + sell_value)
    exch = 0.0000297 * (buy_value + sell_value)
    sebi = (buy_value + sell_value) / 1e7 * 10
    stamp = 0.00015 * buy_value
    gst = 0.18 * (exch + sebi)   # zero brokerage assumed
    dp = 15.93
    return stt + exch + sebi + stamp + gst + dp


def size_position(entry: float, stop: float, t1: float, t2: float,
                  cfg: SizingConfig) -> dict:
    """Return quantity, exposure and net (post-cost) P&L at stop / T1 / T2."""
    risk_per_share = entry - stop
    if risk_per_share <= 0:
        raise ValueError("Stop must be below entry for a long position.")

    risk_amount = cfg.capital * cfg.risk_pct
    raw_qty = math.floor(risk_amount / risk_per_share)

    max_exposure = cfg.capital * cfg.max_position_pct
    capped_by_exposure = raw_qty * entry > max_exposure
    qty = math.floor(max_exposure / entry) if capped_by_exposure else raw_qty

    if qty <= 0:
        return {
            "qty": 0, "exposure": 0.0, "exposure_pct": 0.0,
            "risk_amount": 0.0, "risk_pct_of_capital": 0.0,
            "net_pnl_at_stop": 0.0, "net_pnl_at_t1": 0.0, "net_pnl_at_t2": 0.0,
            "note": "Stock too expensive for risk budget at this stop distance.",
        }

    exposure = qty * entry
    actual_risk = qty * risk_per_share

    def pnl(exit_price: float) -> dict:
        gross = qty * (exit_price - entry)
        costs = delivery_costs(qty * entry, qty * exit_price)
        return {
            "gross": round(gross, 2),
            "costs": round(costs, 2),
            "net": round(gross - costs, 2),
        }

    at_stop, at_t1, at_t2 = pnl(stop), pnl(t1), pnl(t2)

    return {
        "qty": qty,
        "raw_qty": raw_qty,
        "capped_by_exposure": capped_by_exposure,
        "risk_amount_budget": round(risk_amount, 2),
        "max_exposure": round(max_exposure, 2),
        "exposure": round(exposure, 2),
        "exposure_pct": round(exposure / cfg.capital * 100, 1),
        "risk_amount": round(actual_risk, 2),
        "risk_pct_of_capital": round(actual_risk / cfg.capital * 100, 2),
        "gross_pnl_at_stop": at_stop["gross"], "costs_at_stop": at_stop["costs"], "net_pnl_at_stop": at_stop["net"],
        "gross_pnl_at_t1": at_t1["gross"], "costs_at_t1": at_t1["costs"], "net_pnl_at_t1": at_t1["net"],
        "gross_pnl_at_t2": at_t2["gross"], "costs_at_t2": at_t2["costs"], "net_pnl_at_t2": at_t2["net"],
    }
