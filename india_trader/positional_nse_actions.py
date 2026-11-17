"""Official NSE date-scoped corporate actions, independent of Upstox ISIN data.

Public NSE equity endpoint: corporate-filings Corporate Actions (ex-date
range). Parse strict list and preserve raw SHA256. Do not claim an Upstox
price series has been back-adjusted simply because it has no reported split.
NSE network denial or changed schema blocks authoritative verification.
"""
from __future__ import annotations

from datetime import date, datetime
import hashlib
import json
import re
import urllib.parse
import urllib.request

MAX_BYTES = 5_000_000
BASE = "https://www.nseindia.com"
PATH = "/api/corporates-corporateActions"
CAPITAL = ("bonus", "split", "sub-div", "subdiv", "consolidat", "rights",
           "demerg", "merger", "amalgamat", "face value", "scheme of",
           "capital reduct", "capital reorg")
NON_CAPITAL = ("dividend", "interest", "annual general meeting",
               "board meeting", "agm", "distribution")


class NSEActionError(ValueError):
    pass


def _day(raw):
    if not isinstance(raw, str):
        raise NSEActionError("NSE_CORPORATE_ACTION_INVALID_EX_DATE")
    for fmt in ("%d-%b-%Y", "%d-%B-%Y", "%d-%m-%Y",
                "%Y-%m-%d", "%d %b %Y"):
        try:
            return datetime.strptime(raw.strip(), fmt).date()
        except ValueError:
            continue
    raise NSEActionError("NSE_CORPORATE_ACTION_INVALID_EX_DATE")


def _url(first, last):
    if (not isinstance(first, date) or isinstance(first, datetime) or
            not isinstance(last, date) or isinstance(last, datetime) or
            first > last):
        raise NSEActionError("NSE_CORPORATE_ACTION_INVALID_RANGE")
    params = urllib.parse.urlencode({
        "index": "equities", "from_date": first.strftime("%d-%m-%Y"),
        "to_date": last.strftime("%d-%m-%Y")})
    return BASE + PATH + "?" + params


def fetch(first, last, *, opener=None):
    url = _url(first, last)
    request = urllib.request.Request(
        url, headers={
            "Accept": "application/json",
            "Referer": BASE + "/companies-listing/corporate-filings-actions",
            "User-Agent": "Mozilla/5.0"})
    connect = opener if opener is not None else urllib.request.urlopen
    try:
        with connect(request, timeout=25) as response:
            data = response.read(MAX_BYTES + 1)
            target = response.geturl()
    except (OSError, ValueError, TimeoutError) as exc:
        raise NSEActionError("NSE_CORPORATE_ACTION_API_NOT_ACCESSIBLE") from exc
    if (target not in (url, url.replace(BASE, "https://www.nseindia.in", 1)) or
            not 2 <= len(data) <= MAX_BYTES):
        raise NSEActionError("NSE_CORPORATE_ACTION_UNTRUSTED_SOURCE")
    try:
        return data, json.loads(data)
    except (ValueError, TypeError, UnicodeError) as exc:
        raise NSEActionError("NSE_CORPORATE_ACTION_JSON_INVALID") from exc


def parse(raw, document, first, last, members):
    expected = set(members)
    if (not isinstance(document, list) or len(document) > 100_000 or
            not isinstance(raw, bytes) or not 2 <= len(raw) <= MAX_BYTES):
        raise NSEActionError("NSE_CORPORATE_ACTION_UNEXPECTED_SCHEMA")
    # A one-year full-market equity action query returning only a handful
    # of rows is likely a truncated/default-range API response, not proof
    # that all 500 stocks had no actions. Refuse such source evidence.
    if (last - first).days >= 200 and len(document) < 50:
        raise NSEActionError("NSE_CORPORATE_ACTION_RESPONSE_SUSPICIOUSLY_SHORT")
    result = {symbol: [] for symbol in expected}
    for row in document:
        if not isinstance(row, dict):
            raise NSEActionError("NSE_CORPORATE_ACTION_BAD_ROW")
        symbol = row.get("symbol")
        if not isinstance(symbol, str):
            raise NSEActionError("NSE_CORPORATE_ACTION_MISSING_SYMBOL")
        ticker = symbol.strip().upper() + ".NS"
        if ticker not in expected:
            continue
        series = row.get("series")
        if series not in ("EQ", None):
            continue
        event = row.get("subject")
        if not isinstance(event, str) or not 2 <= len(event) <= 300:
            raise NSEActionError("NSE_CORPORATE_ACTION_UNKNOWN_PURPOSE")
        at = _day(row.get("exDate"))
        if not first <= at <= last:
            raise NSEActionError("NSE_CORPORATE_ACTION_WRONG_DATE_RANGE")
        low = event.lower()
        if any(x in low for x in CAPITAL):
            classification = "CAPITAL_PRICE_CHANGE"
        elif any(x in low for x in NON_CAPITAL):
            classification = "NON_CAPITAL_EVENT"
        else:
            classification = "UNCLASSIFIED_REQUIRES_REVIEW"
        result[ticker].append({
            "ex_date": at.isoformat(), "purpose": event,
            "classification": classification})
    for events in result.values():
        events.sort(key=lambda x: (x["ex_date"], x["purpose"]))
    return {"as_of": last.isoformat(), "window_start": first.isoformat(),
            "window_end": last.isoformat(),
            "source_url": _url(first, last),
            "sha256": hashlib.sha256(raw).hexdigest(),
            "stocks": result, "paper_only": True, "orders_possible": False}


def collect(first, last, members, *, opener=None):
    raw, data = fetch(first, last, opener=opener)
    return parse(raw, data, first, last, members)


def reconcile(upstox, nse, *, first, as_of):
    """A stock is identity-adjusted only if BOTH sources are clear.

    This establishes absence of a REPORTED adjustment event, not a
    contractual guarantee that raw Upstox history is split-adjusted.
    """
    by_ticker = {}
    for ticker, events in nse["stocks"].items():
        upstream = upstox["stocks"].get(ticker)
        eod = [e for e in events if e["ex_date"] <= as_of.isoformat()]
        future = [e for e in events if e["ex_date"] > as_of.isoformat()]
        has_action = any(e["classification"] != "NON_CAPITAL_EVENT" for e in eod)
        validated = bool(
            upstream and upstream.get("adjusted_prices_verified") is True
            and not has_action)
        by_ticker[ticker] = {
            "adjusted_prices_verified": validated,
            "nse_corporate_actions_sha256": nse["sha256"],
            "nse_capital_events": [
                e for e in eod if e["classification"] != "NON_CAPITAL_EVENT"],
            "future_price_actions": sorted(
                (upstream.get("future_price_actions", []) if upstream else [])
                + [e for e in future
                   if e["classification"] != "NON_CAPITAL_EVENT"],
                key=lambda e: (e["ex_date"],
                               e.get("purpose", e.get("name", "")))),
        }
    if set(by_ticker) != set(nse["stocks"]):
        raise NSEActionError("NSE_ACTIONS_INCOMPLETE_TICKERS")
    return by_ticker
