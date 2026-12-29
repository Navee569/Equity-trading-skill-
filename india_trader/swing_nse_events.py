"""Stage 3: official NSE earnings/board-event and ex-action BUY blackout.

This is *not* a provider-guaranteed earnings calendar. It authenticates two
independent NSE public equity filing endpoints plus the existing official
corporate-action ex-date collector, reconciles their reported future events
conservatively, and fails closed if a source is absent or suspiciously short.

The stage-3 EOD scanner and next-session entry both query NEW evidence; an old
research snapshot is never permanent permission to buy. Protected SELLs do
not depend on this module. No guessed earnings dates, sample events, or
third-party scraping. Future unscheduled announcements cannot be predicted.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
import hashlib
import json
import re
import urllib.parse
import urllib.request

from .core import IST
from .market_scanner import trading_day
from .positional_nse_actions import collect as nse_corporate_actions

BASE = "https://www.nseindia.com"
ROUTES = {
    "board": "/api/corporate-board-meetings",
    "calendar": "/api/event-calendar",
}
MAX_BYTES = 6_000_000
MAX_ROWS = 100_000
# Broad market (all equities) queries should not return one or two rows over
# three weeks during ordinary season. If feeds unexpectedly go empty, deny
# permission to BUY instead of misclassifying 500 symbols as event-free.
MIN_MARKET_ROWS = 5
EARNINGS_TEXT = (
    "financial result", "quarterly result", "half yearly result",
    "half-yearly result", "annual result", "earning", "audited result",
    "unaudited result", "un-audited result",
    "results for the quarter", "quarter results",
)
UNKNOWN_BOARD_TEXT = (
    "board meeting intimation", "to consider and approve", "board meeting",
)
NON_EARNINGS_TEXT = (
    "dividend only", "fund raising", "fundraising", "allotment",
    "issue of securities", "appointment of director", "agm", "egm",
)


class EventEvidenceError(ValueError):
    pass


def _day(value):
    if not isinstance(value, str):
        raise EventEvidenceError("NSE_EVENT_DATE_UNVERIFIED")
    for pattern in ("%d-%b-%Y", "%d-%B-%Y", "%d-%m-%Y",
                    "%Y-%m-%d", "%d %b %Y", "%d/%m/%Y"):
        try:
            return datetime.strptime(value.strip(), pattern).date()
        except ValueError:
            pass
    raise EventEvidenceError("NSE_EVENT_DATE_UNVERIFIED")


def _url(route, first, last):
    if route not in ROUTES or not isinstance(first, date) or (
            isinstance(first, datetime)) or not isinstance(last, date) or (
            isinstance(last, datetime)) or last < first or (
            last - first).days > 40:
        raise EventEvidenceError("NSE_EVENT_REQUEST_INVALID")
    parameters = urllib.parse.urlencode({
        "index": "equities", "from_date": first.strftime("%d-%m-%Y"),
        "to_date": last.strftime("%d-%m-%Y")})
    return BASE + ROUTES[route] + "?" + parameters


def _fetch(route, first, last, *, opener=None):
    url = _url(route, first, last)
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0",
        "Accept": "application/json",
        "Referer": BASE + ("/companies-listing/corporate-filings-board-meetings"
                            if route == "board" else
                            "/companies-listing/corporate-filings-event-calendar"),
    })
    connect = opener or urllib.request.urlopen
    try:
        with connect(req, timeout=20) as response:
            raw = response.read(MAX_BYTES + 1)
            resolved = response.geturl()
    except (OSError, TimeoutError, ValueError) as exc:
        raise EventEvidenceError("NSE_EVENT_FEED_UNAVAILABLE") from exc
    if resolved not in (url, url.replace(BASE, "https://www.nseindia.in", 1)) or not 2 <= len(raw) <= MAX_BYTES or (
            raw[:100].lstrip().lower().startswith((b"<html", b"<!doctype"))):
        raise EventEvidenceError("NSE_EVENT_SOURCE_OR_SIZE_UNVERIFIED")
    try:
        parsed = json.loads(raw)
    except (ValueError, TypeError, UnicodeError) as exc:
        raise EventEvidenceError("NSE_EVENT_JSON_INVALID") from exc
    return raw, parsed


def _event_rows(raw, doc, route, first, last):
    if not isinstance(raw, bytes) or not 2 <= len(raw) <= MAX_BYTES or (
            not isinstance(doc, list) or
            not MIN_MARKET_ROWS <= len(doc) <= MAX_ROWS):
        raise EventEvidenceError("NSE_EVENT_MARKET_COVERAGE_UNVERIFIED")
    result = []
    for record in doc:
        if not isinstance(record, dict):
            raise EventEvidenceError("NSE_EVENT_ROW_MALFORMED")
        symbol = record.get(
            "bm_symbol" if route == "board" else "symbol")
        if not isinstance(symbol, str) or not re.fullmatch(
                r"[A-Z0-9&_.-]{1,35}", symbol.strip().upper()):
            raise EventEvidenceError("NSE_EVENT_SYMBOL_UNVERIFIED")
        name = symbol.strip().upper() + ".NS"
        if route == "board":
            at = _day(record.get("bm_date"))
            purpose = record.get("bm_purpose")
            description = record.get("bm_desc", "")
        else:
            at = _day(record.get("date", record.get("eventDate")))
            purpose = record.get("purpose")
            description = record.get("description", record.get("bm_desc", ""))
        if not first <= at <= last:
            raise EventEvidenceError("NSE_EVENT_OUTSIDE_REQUEST_WINDOW")
        if not isinstance(purpose, str) or not 2 <= len(purpose) <= 5000 or (
                description is not None and
                (not isinstance(description, str) or
                 len(description) > 5000)):
            raise EventEvidenceError("NSE_EVENT_PURPOSE_UNVERIFIED")
        text = (purpose + " " + (description or "")).lower()
        if any(term in text for term in EARNINGS_TEXT):
            kind = "EARNINGS_OR_FINANCIAL_RESULTS"
        elif (any(term in text for term in UNKNOWN_BOARD_TEXT) and
              not any(term in text for term in NON_EARNINGS_TEXT)):
            # An event-calendar row can contain the same ambiguous upcoming
            # board-meeting notice as the board-specific NSE feed. Never
            # label it clean merely because it used the alternate endpoint.
            kind = "UNKNOWN_BOARD_PURPOSE"
        else:
            kind = None
        if kind is not None:
            result.append({
                "ticker": name, "date": at.isoformat(), "kind": kind,
                "feed": route,
            })
    return {
        "route": route, "sha256": hashlib.sha256(raw).hexdigest(),
        "market_row_count": len(doc), "relevant_events": result,
        "source_url": _url(route, first, last),
    }


def _session_horizon(start, *, now, root):
    if not isinstance(start, date) or isinstance(start, datetime):
        raise EventEvidenceError("NSE_ENTRY_DATE_INVALID")
    # Entry session plus the *two following verified trading sessions*.
    # A weekend/holiday in between must not turn a two-trading-session
    # blackout into a two-calendar-day check.
    days = []
    cursor = start
    for _ in range(17):
        session, reason = trading_day(cursor, now=now, root=root)
        if session:
            days.append(cursor)
            if len(days) == 3:
                return days
        elif ("unverified" in str(reason).lower() or
              "not verified" in str(reason).lower() or
              "unavailable" in str(reason).lower()):
            raise EventEvidenceError("NSE_FUTURE_SESSION_HOLIDAYS_UNVERIFIED")
        cursor += timedelta(days=1)
    raise EventEvidenceError("NSE_FUTURE_TRADING_SESSIONS_UNAVAILABLE")


def collect(root, as_of, members, *, entry_day, now=None, opener=None):
    """Fresh NSE event evidence for next BUY, includes all 500 constituents.

    EOD scan should pass the next verified entry day. The morning caller
    passes that same day and fetches again to catch subsequently announced
    Board Meetings. Existing paper accounts are never modified.
    """
    clock = datetime.now(IST) if now is None else now.astimezone(IST)
    if (not isinstance(as_of, date) or isinstance(as_of, datetime) or
            not isinstance(entry_day, date) or isinstance(entry_day, datetime)
            or as_of > entry_day or entry_day < clock.date() - timedelta(days=1)
            or not isinstance(members, (list, tuple, set, frozenset)) or
            not 495 <= len(members) <= 510 or len(set(members)) != len(members)
            or any(not isinstance(t, str) or not t.endswith(".NS")
                   for t in members)):
        raise EventEvidenceError("SWING_EVENT_MEMBERSHIP_OR_DATE_INVALID")
    # In production, use a live clock for each session proof check. The caller
    # may have captured its scan clock before the session watcher refreshed the
    # shared proof file. Explicit replay/test clocks remain deterministic.
    sessions = _session_horizon(entry_day, root=root, now=now)
    # Whole exchange calendar through the second following session, plus
    # 7 days to identify meeting records reported somewhat beyond this
    # entry's immediate blackout window, improving source-completeness checks.
    first, last = entry_day, sessions[-1] + timedelta(days=7)
    feed = {}
    for name in ("board", "calendar"):
        raw, document = _fetch(name, first, last, opener=opener)
        feed[name] = _event_rows(raw, document, name, first, last)
    # Cross-check ex-dated capital events against the existing independent
    # official NSE actions collector. Price changes may require a complete
    # OHLCV rebuild; their existence is sufficient to prevent a new BUY.
    corporate = nse_corporate_actions(
        entry_day, last, members, opener=opener)
    if (not isinstance(corporate, dict) or
            corporate.get("as_of") != last.isoformat() or
            set(corporate.get("stocks", {})) != set(members)):
        raise EventEvidenceError("NSE_EVENT_CORPORATE_ACTIONS_UNVERIFIED")
    hits = {ticker: [] for ticker in members}
    horizon_end = sessions[-1]
    for source in feed.values():
        for event in source["relevant_events"]:
            name = event["ticker"]
            if name in hits and entry_day <= _day(event["date"]) <= horizon_end:
                hits[name].append(event)
    for name, actions in corporate["stocks"].items():
        if not isinstance(actions, list):
            raise EventEvidenceError("NSE_EVENT_CAPITAL_EVENT_SCHEMA_INVALID")
        for action in actions:
            if (not isinstance(action, dict) or
                    not isinstance(action.get("ex_date"), str) or
                    not isinstance(action.get("classification"), str)):
                raise EventEvidenceError("NSE_EVENT_CAPITAL_EVENT_MALFORMED")
            at = _day(action["ex_date"])
            if (entry_day <= at <= horizon_end and
                    action["classification"] != "NON_CAPITAL_EVENT"):
                hits[name].append({
                    "ticker": name, "date": at.isoformat(),
                    "kind": "EX_DATE_CAPITAL_ACTION", "feed": "nse_actions",
                })
    return {
        "schema": 1, "as_of": as_of.isoformat(),
        "entry_day": entry_day.isoformat(),
        "captured_at": clock.isoformat(),
        "horizon_sessions": [d.isoformat() for d in sessions],
        "members_sha256": hashlib.sha256(
            "\n".join(sorted(members)).encode()).hexdigest(),
        "sources": {**{name: {
            key: source[key] for key in (
                "source_url", "sha256", "market_row_count")}
            for name, source in feed.items()},
            "nse_actions": {
                "source_url": corporate.get("source_url"),
                "sha256": corporate["sha256"],
            }},
        "stocks": {name: {
            "clear": not hits[name],
            "blackout": sorted(hits[name], key=lambda e: (
                e["date"], e["kind"], e["feed"])),
        } for name in sorted(members)},
        "paper_only": True, "orders_possible": False,
        "point_in_time_historically_verified": False,
    }


def check(document, ticker, entry_day, *, max_age_seconds=None, now=None):
    if (not isinstance(document, dict) or
            document.get("schema") != 1 or
            document.get("entry_day") != entry_day.isoformat() or
            document.get("paper_only") is not True or
            document.get("orders_possible") is not False):
        raise EventEvidenceError("SWING_EVENT_PROOF_INVALID")
    sources = document.get("sources")
    if (not isinstance(sources, dict) or
            set(sources) != {"board", "calendar", "nse_actions"} or
            any(not isinstance(source, dict) or not isinstance(
                source.get("sha256"), str) or len(source["sha256"]) != 64
                for source in sources.values())):
        raise EventEvidenceError("SWING_EVENT_PROVENANCE_INVALID")
    if max_age_seconds is not None:
        try:
            stamp = datetime.fromisoformat(document["captured_at"])
            if stamp.tzinfo is None or stamp.utcoffset() is None:
                raise ValueError("NAIVE_EVENT_CLOCK")
            clock = datetime.now(IST) if now is None else now.astimezone(IST)
            age = (clock - stamp.astimezone(IST)).total_seconds()
        except (KeyError, TypeError, ValueError) as exc:
            raise EventEvidenceError("SWING_EVENT_PROOF_TIMESTAMP_INVALID") from exc
        if not 0 <= age <= max_age_seconds:
            raise EventEvidenceError("SWING_EVENT_PROOF_STALE")
    name = document.get("stocks", {}).get(ticker)
    if not isinstance(name, dict) or name.get("clear") is not (
            not bool(name.get("blackout"))) or not isinstance(
                name.get("blackout"), list):
        raise EventEvidenceError("SWING_EVENT_TICKER_PROOF_UNAVAILABLE")
    return name["clear"], name["blackout"]
