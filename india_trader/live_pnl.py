"""Read-only live marked P&L from the ONE verified Full-depth socket.

The overlay never mutates positions, never authorizes entries/exits and never
marks a stale/unsubscribed equity as currently priced. All three paper
portfolios reuse the same validated stream snapshot read once per dashboard
refresh; the booked ledger remains the source for realized profit.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation

from .stream_cache import fresh_quote


def _money(value):
    if isinstance(value, bool) or value is None:
        return None
    try:
        n = Decimal(str(value))
        return n if n.is_finite() else None
    except (InvalidOperation, ValueError, TypeError):
        return None


def project(strategy, positions, *, cash, realized, cache_path, cache, now,
            market_open, initialized=True, max_quote_age_seconds=30):
    """Return status/coverage and marked P&L; all-or-nothing total valuation.

    Fresh last-traded prices are INDICATIVE marks, not guaranteed SELL bids
    or modeled executable proceeds. No missing mark contributes zero.
    """
    if strategy not in ("intraday", "swing", "positional"):
        raise ValueError("unknown paper strategy")
    base = {
        "strategy": strategy, "status": "UNAVAILABLE",
        "unrealized_inr": None, "marked_equity_inr": None,
        "realized_inr": float(realized) if _money(realized) is not None else None,
        "positions_total": 0, "positions_with_fresh_quotes": 0,
        "as_of": now.isoformat(), "source": "UPSTOX_READ_ONLY_FULL",
        "paper_only": True, "orders_possible": False,
        "mark_is_executable": False,
    }
    if not initialized:
        return {**base, "status": "NOT_INITIALIZED"}
    if not isinstance(positions, list):
        return {**base, "status": "LEDGER_UNAVAILABLE"}
    base["positions_total"] = len(positions)
    cash_value = _money(cash)
    booked_value = _money(realized)
    if cash_value is None or booked_value is None:
        return {**base, "status": "LEDGER_UNAVAILABLE"}
    if not positions:
        return {**base, "status": "NO_OPEN_POSITIONS", "unrealized_inr": 0.0,
                "marked_equity_inr": float(cash_value)}
    if not market_open:
        return {**base, "status": "MARKET_CLOSED_NO_LIVE_MARK"}
    if not isinstance(cache, dict) or cache.get("provider") != "UPSTOX":
        return {**base, "status": "NO_VERIFIED_STREAM"}
    market_value = Decimal("0")
    basis_value = Decimal("0")
    seen = set()
    for item in positions:
        if not isinstance(item, dict):
            return {**base, "status": "LEDGER_UNAVAILABLE"}
        ticker, qty = item.get("ticker"), item.get("quantity")
        if (not isinstance(ticker, str) or ticker in seen or
                type(qty) is not int or qty <= 0):
            return {**base, "status": "LEDGER_UNAVAILABLE"}
        seen.add(ticker)
        historical_basis = item.get("cost_basis_inr")
        if historical_basis is None:
            avg = _money(item.get("average_cost_inr"))
            historical_basis = avg * qty if avg is not None else None
        basis = _money(historical_basis)
        entry_fees = _money(item.get("entry_fees_inr", 0))
        if basis is None or basis < 0 or entry_fees is None or entry_fees < 0:
            return {**base, "status": "LEDGER_UNAVAILABLE"}
        mark = fresh_quote(cache_path, ticker, now,
                           max_age_seconds=max_quote_age_seconds,
                           snapshot=cache)
        if mark is None or mark.get("provider") != "UPSTOX":
            continue
        px = _money(mark.get("price"))
        if px is None or px <= 0:
            continue
        base["positions_with_fresh_quotes"] += 1
        market_value += qty * px
        # Include already-booked entry fees in outstanding cost basis so
        # the unrealized figure reconciles with remaining paper capital.
        # Future SELL charges remain unknown and are NOT subtracted.
        basis_value += basis + entry_fees
    if base["positions_with_fresh_quotes"] != base["positions_total"]:
        return {**base, "status": "PARTIAL_LIVE_COVERAGE"}
    return {**base, "status": "FRESH_INDICATIVE_MARK",
            "unrealized_inr": float(round(market_value - basis_value, 2)),
            "marked_equity_inr": float(round(cash_value + market_value, 2))}
