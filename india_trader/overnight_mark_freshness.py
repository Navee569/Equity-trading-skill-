"""F-05: fail-closed dashboard-only classification of overnight paper marks.

The last observed quote remains in the durable ledger for audit/reconciliation.
Only a newly verified, fresh broker quote may be shown as a *live* market price
or used for a dashboard-only unrealized live mark. No broker calls or orders.
"""
from __future__ import annotations

from datetime import datetime
import math

from .core import IST
from .market_scanner import session as nse_session

DEFAULT_MAX_AGE_SECONDS = 30


def display_mark(mark, position, now, *, max_age_seconds=DEFAULT_MAX_AGE_SECONDS, root="."):
    """Return explicit mark provenance; never upgrade an old quote to 'live'.

    Time is measured at request time, not monitor-write time. A returned quote
    can become stale before the next SSE snapshot; the React side independently
    expires the presentation using the same strict age cap.
    """
    result = {"status": "NO_LIVE_MARK", "price": None, "at": None,
              "provider": None, "age_seconds": None, "max_age_seconds": max_age_seconds}
    if not isinstance(position, dict):
        return {**result, "status": "UNVERIFIED"}
    if mark is None:
        # No quote has been received: missing information is not the same
        # as a malformed or untrustworthy quote. Neither can justify a fill.
        return result
    if not isinstance(mark, dict):
        return {**result, "status": "UNVERIFIED"}
    if mark.get("mark_kind") != "LIVE_INTRADAY_BROKER":
        return {**result, "status": ("EOD_ONLY" if mark.get("mark_kind") ==
                                      "COMPLETED_EOD_BROKER_DAILY" else "NO_LIVE_MARK")}
    try:
        if (not isinstance(now, datetime) or now.tzinfo is None or
                now.utcoffset() is None or type(max_age_seconds) not in (int, float) or
                not math.isfinite(max_age_seconds) or not 1 <= max_age_seconds <= 120):
            return {**result, "status": "UNVERIFIED"}
        raw_at = mark.get("at")
        opened_raw = position.get("opened_at")
        if not isinstance(raw_at, str) or not isinstance(opened_raw, str):
            return {**result, "status": "UNVERIFIED"}
        quote_time = datetime.fromisoformat(raw_at)
        opened_at = datetime.fromisoformat(opened_raw)
        if (quote_time.tzinfo is None or quote_time.utcoffset() is None or
                opened_at.tzinfo is None or opened_at.utcoffset() is None):
            return {**result, "status": "UNVERIFIED"}
        quote_time = quote_time.astimezone(IST)
        opened_at = opened_at.astimezone(IST)
        current = now.astimezone(IST)
        provider = mark.get("provider")
        price = mark.get("price_inr")
        if (provider not in ("UPSTOX", "FYERS") or
                type(price) not in (int, float) or
                not math.isfinite(price) or price <= 0 or
                quote_time < opened_at):
            return {**result, "status": "UNVERIFIED"}
        age = (current - quote_time).total_seconds()
        if age < 0:
            return {**result, "status": "UNVERIFIED"}
        base = {**result, "at": quote_time.isoformat(), "provider": provider,
                "age_seconds": round(age, 3)}
        if age > max_age_seconds:
            return {**base, "status": "STALE"}
        # An authorized special-session quote must not be hidden solely
        # because its verified cash session differs from normal hours.
        bounds = nse_session(current.date(), now=current, root=root)
        if (not bounds or quote_time.date() != current.date() or
                not bounds[0] <= current.time() < bounds[1] or
                not bounds[0] <= quote_time.time() < bounds[1]):
            return {**base, "status": "OFF_SESSION"}
        return {**base, "status": "FRESH", "price": float(price)}
    except (ValueError, TypeError, OverflowError, OSError):
        return {**result, "status": "UNVERIFIED"}
