"""Fresh broker BOOK observations are never fresh trades or fill authority.

Upstox V3 `timestamp` dates its full snapshot response; `last_trade_time`
independently dates LTP. Preserve both. A dated book may latch an existing
protective stop while a stale last trade still blocks every paper fill.
"""
from datetime import datetime
import math

from .core import DataError, IST

MAX_AGE = 30
TIMING_CODES = frozenset((
    'QUOTE_FROM_FUTURE', 'QUOTE_WRONG_SESSION_DATE', 'QUOTE_STALE',
    'CONTINUOUS_SESSION_UNVERIFIED', 'QUOTE_OUTSIDE_CONTINUOUS_SESSION',
    'CHECK_OUTSIDE_CONTINUOUS_SESSION', 'STREAM_RECEIPT_STALE_OR_FUTURE',
    'QUOTE_PRICE_OR_TIMESTAMP_INVALID',
))
BOOK_CODES = frozenset((
    'BOOK_IDENTITY_UNVERIFIED', 'BOOK_TIMESTAMP_UNVERIFIED',
    'BOOK_STALE_OR_FUTURE', 'BOOK_SESSION_UNVERIFIED',
    'BOOK_DEPTH_UNVERIFIED', 'BOOK_TRADE_REFERENCE_UNVERIFIED',
    'BOOK_CLOCK_UNVERIFIED',
))


def timing_issue(stamp, now, max_age, bounds):
    if stamp > now:
        return 'QUOTE_FROM_FUTURE'
    if stamp.date() != now.date():
        return 'QUOTE_WRONG_SESSION_DATE'
    if not bounds:
        return 'CONTINUOUS_SESSION_UNVERIFIED'
    if not bounds[0] <= now.time() < bounds[1]:
        return 'CHECK_OUTSIDE_CONTINUOUS_SESSION'
    if not bounds[0] <= stamp.time() < bounds[1]:
        return 'QUOTE_OUTSIDE_CONTINUOUS_SESSION'
    if (now-stamp).total_seconds() > max_age:
        return 'QUOTE_STALE'
    return None


def _instant(value):
    at = datetime.fromisoformat(value)
    if at.tzinfo is None or at.utcoffset() is None:
        raise ValueError('aware timestamp required')
    return at.astimezone(IST)


def _reject(code):
    error = DataError('protective book observation unavailable')
    error.quote_validation_code = code
    raise error


def protective_book(doc, ticker, now, bounds, max_age=MAX_AGE):
    """Validate observation-only evidence. Never rewrite time/LTP or a peak."""
    if (not isinstance(now, datetime) or now.tzinfo is None or
            now.utcoffset() is None or type(max_age) not in (int, float) or
            not 0 < max_age <= MAX_AGE):
        _reject('BOOK_CLOCK_UNVERIFIED')
    now = now.astimezone(IST)
    if (not isinstance(ticker, str) or not ticker.endswith('.NS') or
            not isinstance(doc, dict) or doc.get('ticker') != ticker or
            doc.get('provider') != 'UPSTOX' or doc.get('currency') != 'INR' or
            doc.get('book_time_source') != 'UPSTOX_V3_RESPONSE_TIMESTAMP'):
        _reject('BOOK_IDENTITY_UNVERIFIED')
    try:
        book_at, trade_at = _instant(doc['book_at']), _instant(doc['time'])
    except (ValueError, TypeError, KeyError, OverflowError):
        _reject('BOOK_TIMESTAMP_UNVERIFIED')
    if book_at.date() != now.date() or not 0 <= (now-book_at).total_seconds() <= max_age:
        _reject('BOOK_STALE_OR_FUTURE')
    if (not bounds or not bounds[0] <= now.time() < bounds[1] or
            not bounds[0] <= book_at.time() < bounds[1]):
        _reject('BOOK_SESSION_UNVERIFIED')
    values = [doc.get(k) for k in ('price', 'bid', 'ask')]
    if (any(type(v) not in (int, float) or not math.isfinite(v) or v <= 0 for v in values)
            or doc['bid'] > doc['ask'] or
            any(type(doc.get(k)) is not int or doc[k] <= 0
                for k in ('bid_quantity', 'ask_quantity'))):
        _reject('BOOK_DEPTH_UNVERIFIED')
    if (trade_at > book_at or trade_at.date() != now.date() or
            not bounds[0] <= trade_at.time() < bounds[1] or
            abs(doc['price'] / ((doc['bid'] + doc['ask']) / 2) - 1) > .02):
        _reject('BOOK_TRADE_REFERENCE_UNVERIFIED')
    keys = ('ticker', 'provider', 'currency', 'price', 'bid', 'ask',
            'bid_quantity', 'ask_quantity', 'time', 'book_at', 'book_time_source')
    return {**{key: doc[key] for key in keys},
            'book_age_seconds': round((now-book_at).total_seconds(), 3),
            'trade_age_seconds': round((now-trade_at).total_seconds(), 3),
            'fresh_book_observation': True, 'broker_quote_fresh': False,
            'entry_ready': False, 'execution_authorized': False,
            'orders_possible': False}
