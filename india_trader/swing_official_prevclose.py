"""Ground the provider's pre-ex raw-vs-adjusted history on NSE bhavcopy.

The previous completed cash-session official closing price is read from its
EXACT dated NSE full-security bhavcopy. This source cannot be substituted by
broker candles, estimates, or a stale "latest" file. It is shared by all
Stage-3 holdings on the same prospective ex-date.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal
import hashlib

from .core import IST
from .market_scanner import trading_day
from .positional_nse_circuits import (
    BHAV_URL, _fetch as official_get, parse_bhavcopy)


class PrevCloseEvidenceError(ValueError):
    pass


def previous_completed_session(ex_date, *, root, now):
    if not isinstance(ex_date, date) or isinstance(ex_date, datetime):
        raise PrevCloseEvidenceError("INVALID_SPLIT_EX_DATE")
    cursor = ex_date - timedelta(days=1)
    for _ in range(15):
        valid, reason = trading_day(cursor, root=root, now=now)
        if valid:
            return cursor
        if ("unverified" in str(reason).lower() or
                "not verified" in str(reason).lower()):
            raise PrevCloseEvidenceError("NSE_PRE_EX_CALENDAR_UNVERIFIED")
        cursor -= timedelta(days=1)
    raise PrevCloseEvidenceError("NSE_PRE_EX_COMPLETED_SESSION_MISSING")


def collect(root, ex_date, symbols, *, now=None, opener=None):
    clock = datetime.now(IST) if now is None else now.astimezone(IST)
    if (not isinstance(symbols, (list, tuple)) or not symbols or
            len(symbols) != len(set(symbols)) or
            any(not isinstance(t, str) or not t.endswith(".NS")
                for t in symbols) or ex_date > clock.date()):
        raise PrevCloseEvidenceError("INVALID_OFFICIAL_BHAV_REQUEST")
    day = previous_completed_session(ex_date, root=root, now=clock)
    url = BHAV_URL.format(date=day.strftime("%d%m%Y"))
    try:
        raw = official_get(url, opener=opener)
        rows = parse_bhavcopy(raw, symbols)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise PrevCloseEvidenceError("DATED_OFFICIAL_PRE_EX_BHAV_UNAVAILABLE") from exc
    if set(rows) != {name[:-3] for name in symbols}:
        raise PrevCloseEvidenceError("OFFICIAL_PRE_EX_CLOSE_STOCK_COVERAGE_UNVERIFIED")
    closes = {name: rows[name[:-3]][-1] for name in symbols}
    if any(not isinstance(close, Decimal) or close <= 0
           for close in closes.values()):
        raise PrevCloseEvidenceError("OFFICIAL_PRE_EX_CLOSE_INVALID")
    return {
        "as_of": day.isoformat(),
        "ex_date": ex_date.isoformat(),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "source_url": url,
        "closes": {name: float(closes[name]) for name in symbols},
        "paper_only": True,
    }
