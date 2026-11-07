"""Read-only next NSE cash session for the authenticated dashboard.

Upstox's published annual holiday/special-timing API supplies rolling calendar
updates. A narrowly scoped NSE-circular schedule records the verified 2026
Muhurat session; it is NOT a general annual/weekend trading override.

This display schedule never grants permission to trade. Scanner, broker and
risk engine calendars remain unchanged, particularly for special sessions.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
import json
import os
from pathlib import Path
from threading import Lock
import time as monotonic_time
import urllib.error
import urllib.request
import uuid

from . import calendar_source
from .core import IST
from .market_scanner import NSE_HOLIDAYS
from .provider_credentials import resolve_credentials

PUBLIC_API = "https://api.upstox.com/v2/market/holidays"
NSE_HOLIDAY_PUBLICATION = "https://www.nseindia.com/resources/exchange-communication-holidays"
REFRESH_AFTER = timedelta(hours=2)
RETRY_AFTER_SECONDS = 900
MAX_SEARCH_DAYS = 21
MAX_NETWORK_SECONDS = 5

# Published NSE Capital Market circular (19 Oct 2026), verified against the
# two-page official PDF. Later circular amendments must be checked independently.
OFFICIAL_SPECIAL_SESSIONS = {
    "2026-11-08": {
        "start": "14:20", "end": "15:30",
        "description": "Diwali Muhurat trading",
        "source": "NSE/CMTR/76941 (19 Oct 2026)",
        "source_url": "https://nsearchives.nseindia.com/content/circulars/CMTR76941.pdf",
        "notice": ("Continuous cash trading 14:20–15:30 IST for non-CAS securities; "
                   "CAS securities stop continuous trading at 15:15 IST. "
                   "Pre-open 14:05–14:20 IST.")
    }
}

_lock = Lock()
_last_attempt = {}


def _fetch_holiday_list(token):
    headers = {"Accept": "application/json",
               "User-Agent": "DayTraderIndiaPaperCalendar/1.0"}
    if token:
        headers["Authorization"] = "Bearer " + token
    request = urllib.request.Request(PUBLIC_API, headers=headers)
    with urllib.request.urlopen(request, timeout=MAX_NETWORK_SECONDS) as response:
        payload = response.read(calendar_source.MAX_BYTES + 1)
    if len(payload) > calendar_source.MAX_BYTES:
        raise calendar_source.CalendarError("holiday response oversized")
    return payload


def _write_cache(cache, raw, now):
    events = calendar_source.parse_holidays(raw, now.year)
    doc = {"year": now.year, "retrieved_at": now.isoformat(),
           "source": PUBLIC_API, "events": events}
    cache.parent.mkdir(parents=True, exist_ok=True)
    tmp = cache.with_name(cache.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        tmp.write_text(json.dumps(doc, allow_nan=False), encoding="utf-8")
        os.replace(tmp, cache)
    finally:
        tmp.unlink(missing_ok=True)
    return doc


def _calendar(root, now, fetcher=None, force=False):
    cache = Path(root) / calendar_source.DEFAULT_CACHE
    existing = calendar_source.load(cache, now)
    retrieved = None
    if existing:
        try:
            retrieved = datetime.fromisoformat(existing["retrieved_at"]).astimezone(IST)
        except (ValueError, TypeError, KeyError):
            existing = None
    fresh = bool(retrieved and now - retrieved <= REFRESH_AFTER)
    if fresh and not force:
        return existing, "FRESH"
    # Avoid fetching on SSE's 5-second snapshot cadence, even if another
    # dashboard tab calls this endpoint. Errors never leak raw credentials.
    key = str(cache.resolve())
    with _lock:
        last = _last_attempt.get(key)
        now_tick = monotonic_time.monotonic()
        permitted = last is None or now_tick - last >= (
            30 if force else RETRY_AFTER_SECONDS)
        if permitted:
            _last_attempt[key] = now_tick
    if permitted:
        try:
            token = resolve_credentials(
                root=root, compose_dir="/run/secrets", now=now).get(
                    "UPSTOX_ANALYTICS_TOKEN", "")
        except (OSError, ValueError, TypeError):
            token = ""
        try:
            raw = (fetcher or _fetch_holiday_list)(token)
            return _write_cache(cache, raw, now), "FRESH"
        except (OSError, ValueError, TypeError, KeyError,
                urllib.error.URLError, OverflowError):
            pass
    if existing:
        return existing, "FRESH" if fresh else "STALE"
    return None, "OFFLINE"


def _candidate(day, calendar, health):
    key = day.isoformat()
    pinned = OFFICIAL_SPECIAL_SESSIONS.get(key)
    item = (calendar or {}).get("events", {}).get(key)
    opened = item.get("open", {}).get("NSE") if isinstance(item, dict) else None
    closed = isinstance(item, dict) and "NSE" in item.get("closed", ())
    if pinned:
        return {
            "date": key, "kind": "SPECIAL",
            "description": pinned["description"],
            "start": pinned["start"], "end": pinned["end"],
            "source": pinned["source"], "source_url": pinned["source_url"],
            "notice": pinned["notice"],
            "confidence": "OFFICIAL_CIRCULAR",
            "source_conflict": bool(closed or opened and (
                opened["start"] != pinned["start"] or opened["end"] != pinned["end"]))
        }
    if closed:
        return None
    if opened:
        special = (day.weekday() >= 5 or item.get("type") == "SPECIAL_TIMING" or
                   opened != {"start": "09:15", "end": "15:30"})
        return {
            "date": key, "kind": "SPECIAL" if special else "NORMAL",
            "description": item.get("description") or (
                "Special NSE cash session" if special else "Regular NSE cash session"),
            "start": opened["start"], "end": opened["end"],
            "source": "Upstox market holidays/timings",
            "source_url": PUBLIC_API,
            "notice": "Special timing supplied by Upstox" if special else None,
            "confidence": "RECENT_PROVIDER_CALENDAR" if health == "FRESH" else "CACHED_PROVIDER_CALENDAR",
            "source_conflict": False
        }
    # A special timing record that omits NSE is not proof that NSE was open.
    if item and item.get("type") in ("SPECIAL_TIMING", "TRADING_HOLIDAY"):
        return None
    if day.weekday() >= 5:
        return None
    if day.year == 2026 and key in NSE_HOLIDAYS:
        return None
    if not calendar and day.year != 2026:
        return None
    return {
        "date": key, "kind": "NORMAL",
        "description": "Regular NSE cash session",
        "start": "09:15", "end": "15:30",
        "source": ("Upstox annual holiday calendar" if calendar else
                   "NSE published 2026 holiday calendar"),
        "source_url": PUBLIC_API if calendar else NSE_HOLIDAY_PUBLICATION,
        "notice": ("Exchange can announce changes at short notice; "
                   "regular session is not intraday market-status confirmation."),
        "confidence": ("RECENT_PROVIDER_CALENDAR" if calendar and health == "FRESH"
                       else "CACHED_PROVIDER_CALENDAR" if calendar
                       else "PUBLISHED_ANNUAL_BASELINE"),
        "source_conflict": False
    }


def next_session(root, *, now=None, fetcher=None, refresh=False):
    """Find the next/current cash trading window; fail visibly if unverified.

    Time boundaries are cash continuous trading, NOT pre-open, block deals,
    auction, and not the engine's eligibility schedule.
    """
    now = datetime.now(IST) if now is None else now
    if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("market session clock must be timezone-aware")
    now = now.astimezone(IST)
    if refresh not in (True, False):
        raise ValueError("invalid calendar refresh argument")
    calendar, health = _calendar(root, now, fetcher, refresh)
    for i in range(MAX_SEARCH_DAYS):
        day = now.date() + timedelta(days=i)
        candidate = _candidate(day, calendar if calendar and calendar.get("year") == day.year
                               else None, health)
        if candidate is None:
            continue
        try:
            opening = datetime.combine(day, time.fromisoformat(candidate["start"]), IST)
            closing = datetime.combine(day, time.fromisoformat(candidate["end"]), IST)
        except (TypeError, ValueError):
            continue
        if not opening < closing or closing <= now:
            continue
        active = opening <= now < closing
        candidate["start_at"] = opening.isoformat()
        candidate["end_at"] = closing.isoformat()
        candidate["active"] = active
        return {
            "status": "VERIFIED" if candidate["confidence"] in (
                "OFFICIAL_CIRCULAR", "RECENT_PROVIDER_CALENDAR") and
                not candidate["source_conflict"] else "PROVISIONAL",
            "session": candidate,
            "exchange": "NSE", "segment": "EQUITY_CASH",
            "timezone": "Asia/Kolkata", "as_of": now.isoformat(),
            "calendar_health": health,
            "calendar_retrieved_at": calendar.get("retrieved_at") if calendar else None,
            "display_only": True,
            "execution_calendar_unchanged": True,
            "warning": ("Conflicting provider and NSE circular schedules; confirm with NSE."
                        if candidate["source_conflict"] else
                        "Exchange may amend announced times. Special-session paper execution "
                        "requires independent eligibility validation."
                        if candidate["kind"] == "SPECIAL" else
                        "Calendar is a schedule, not live exchange-status confirmation.")
        }
    return {
        "status": "UNAVAILABLE", "session": None,
        "exchange": "NSE", "segment": "EQUITY_CASH",
        "timezone": "Asia/Kolkata", "as_of": now.isoformat(),
        "calendar_health": health,
        "calendar_retrieved_at": calendar.get("retrieved_at") if calendar else None,
        "display_only": True, "execution_calendar_unchanged": True,
        "warning": "A trustworthy upcoming NSE cash session cannot be established."
    }
