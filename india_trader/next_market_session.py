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


def _combine_candidate(day, annual, timed, revisions, calendar_item=None):
    """Use exact-date NSE evidence without treating RSS text as an order gate."""
    key = day.isoformat()
    if not timed or timed.get("health") not in ("FRESH", "STALE") or (
            not isinstance(timed.get("evidence"), dict)):
        return annual, "NOT_CHECKED"
    evidence = timed["evidence"]
    if evidence.get("state") == "CLOSED":
        if annual and key in OFFICIAL_SPECIAL_SESSIONS:
            annual["source_conflict"] = True
            revisions.append({"date": key, "reason": "NSE_OPEN_IN_OFFICIAL_CIRCULAR_BUT_TIMINGS_CLOSED"})
            return annual, "CONFLICT"
        if annual:
            revisions.append({"date": key, "reason": "HOLIDAY_UPDATE_NSE_CLOSED"})
        return None, "CLOSED_BY_DATE_API"
    if evidence.get("state") != "OPEN":
        return annual, "NOT_CHECKED"
    start, end = evidence["start"], evidence["end"]
    if annual:
        if day.year == 2026 and key in NSE_HOLIDAYS and key not in OFFICIAL_SPECIAL_SESSIONS:
            annual["source_conflict"] = True
            revisions.append({"date": key,
                              "reason": "PUBLISHED_NSE_HOLIDAY_BUT_PROVIDER_REPORTS_OPEN"})
        if annual["start"] == start and annual["end"] == end:
            # A fresh date-specific Upstox timing response that matches the
            # annual baseline is current schedule evidence in its own right.
            # Keep a stale annual holiday cache from downgrading this exact
            # date match to PROVISIONAL after the timing and NSE circular
            # crosschecks have both refreshed successfully.
            if timed.get("health") == "FRESH":
                annual["confidence"] = "RECENT_PROVIDER_CALENDAR"
            return annual, "CONFLICT" if annual["source_conflict"] else "MATCH"
        annual["source_conflict"] = True
        revisions.append({"date": key, "reason": "NSE_DAILY_TIMING_DISAGREES_WITH_ANNUAL_OR_CIRCULAR"})
        if key in OFFICIAL_SPECIAL_SESSIONS:
            # A parsed official NSE circular is not silently overruled.
            return annual, "CONFLICT"
        annual["start"], annual["end"] = start, end
        annual["kind"] = ("SPECIAL" if day.weekday() >= 5 or
                          (start, end) != ("09:15", "15:30")
                          else "NORMAL")
        annual["description"] = "Date-specific NSE cash timing (provider disagreement)"
        annual["source"] = "Upstox date-specific market timings"
        annual["source_url"] = evidence["source_url"]
        annual["notice"] = "Annual market-calendar timing differs; review the exchange circular."
        annual["confidence"] = "RECENT_PROVIDER_CALENDAR"
        return annual, "CONFLICT"
    # An annual NSE holiday explicitly saying CLOSED must not be silently
    # converted into a confirmed open session from a single provider endpoint.
    holiday_conflict = bool(
        isinstance(calendar_item, dict) and
        "NSE" in calendar_item.get("closed", ()) or
        day.year == 2026 and key in NSE_HOLIDAYS)
    if holiday_conflict:
        revisions.append({"date": key,
                          "reason": "PUBLISHED_NSE_CLOSURE_BUT_DAILY_PROVIDER_REPORTS_OPEN"})
    special = (holiday_conflict or day.weekday() >= 5 or
               (start, end) != ("09:15", "15:30"))
    return {
        "date": key,
        "kind": "SPECIAL" if special else "NORMAL",
        "description": ("NSE holiday/date-specific timing conflict"
                        if holiday_conflict else "Date-specific NSE cash timing"),
        "start": start, "end": end,
        "source": "Upstox date-specific market timings",
        "source_url": evidence["source_url"],
        "notice": ("This session was not listed in the annual provider calendar."
                   if special else "Confirmed from Upstox's date-specific NSE timing feed."),
        "confidence": "RECENT_PROVIDER_CALENDAR" if timed["health"] == "FRESH"
                      else "CACHED_PROVIDER_CALENDAR",
        "source_conflict": holiday_conflict,
    }, "CONFLICT" if holiday_conflict else "DATE_API_DISCOVERY"


def _execution_authorization(session):
    """F-07: this read-only schedule never confers execution permission.

    A VERIFIED schedule confirms timing evidence, not an instrument-specific
    execution window, live exchange status, or a broker/strategy order gate.
    This metadata is deliberately never consulted by execution engines.
    """
    special = bool(session and session["kind"] == "SPECIAL")
    if session is None:
        reason = "NO_TRUSTWORTHY_UPCOMING_SESSION"
        explanation = ("No trustworthy upcoming NSE cash session was established. "
                       "No trading permission can be inferred from this calendar.")
    elif special:
        reason = "SPECIAL_SESSION_REQUIRES_SEPARATE_VALIDATION"
        explanation = (
            "Announced NSE special-session hours are for display only. "
            "This calendar does not authorize Intraday, Swing or Positional "
            "paper orders. Exchange-, security- and strategy-specific validation "
            "is required before separately enabling special-session execution.")
    else:
        reason = "CALENDAR_NOT_AN_EXECUTION_GATE"
        explanation = (
            "Expected NSE cash hours are informational, not an order authorization. "
            "Intraday, Swing and Positional paper execution still requires "
            "independent market-day, time, instrument and fresh-data checks.")
    return {
        "state": "NOT_AUTHORIZED_BY_CALENDAR",
        "scope": "DISPLAY_ONLY",
        "paper_execution_granted_by_calendar": False,
        "live_execution_granted_by_calendar": False,
        "security_specific_eligibility_verified": False,
        "strategy_execution_gates_unchanged": True,
        "reason_code": reason,
        "message": explanation,
    }


def next_session(root, *, now=None, fetcher=None, refresh=False,
                 timing_fetcher=None, rss_fetcher=None):
    """Return the current/next NSE cash session, independently crosschecked.

    If just an annual fixture fetcher is injected, the pre-existing deterministic
    annual-calendar API is preserved without unmocked network requests. Production
    or explicit injected crosscheck fixtures use short-horizon NSE date timings
    and the NSE official circular RSS review feed.
    """
    now = datetime.now(IST) if now is None else now
    if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("market session clock must be timezone-aware")
    now = now.astimezone(IST)
    if refresh not in (True, False):
        raise ValueError("invalid calendar refresh argument")
    calendar, health = _calendar(root, now, fetcher, refresh)
    baseline = None
    for i in range(MAX_SEARCH_DAYS):
        day = now.date() + timedelta(days=i)
        item = _candidate(day, calendar if calendar and calendar.get("year") == day.year
                          else None, health)
        if item is not None:
            try:
                close = datetime.combine(day, time.fromisoformat(item["end"]), IST)
                if close > now:
                    baseline = item
                    break
            except (TypeError, ValueError):
                pass
    checks = None
    use_crosscheck = (fetcher is None or timing_fetcher is not None or
                      rss_fetcher is not None)
    if use_crosscheck:
        from .session_crosscheck import check
        checks = check(root, now,
                       through=date.fromisoformat(baseline["date"]) if baseline else None,
                       force=refresh, timing_fetcher=timing_fetcher,
                       rss_fetcher=rss_fetcher)
    revised = []
    selected, selected_status = None, "NOT_CHECKED"
    for i in range(MAX_SEARCH_DAYS):
        day = now.date() + timedelta(days=i)
        year_calendar = (calendar if calendar and calendar.get("year") == day.year
                         else None)
        original = _candidate(day, year_calendar, health)
        calendar_item = ((year_calendar.get("events") or {}).get(day.isoformat())
                         if year_calendar else None)
        timed = checks["days"].get(day.isoformat()) if checks else None
        candidate, state = _combine_candidate(day, original, timed, revised,
                                               calendar_item)
        if candidate is None:
            continue
        try:
            opening = datetime.combine(day, time.fromisoformat(candidate["start"]), IST)
            closing = datetime.combine(day, time.fromisoformat(candidate["end"]), IST)
        except (TypeError, ValueError):
            continue
        if not opening < closing or closing <= now:
            continue
        candidate["start_at"] = opening.isoformat()
        candidate["end_at"] = closing.isoformat()
        candidate["active"] = opening <= now < closing
        # The pinned 2026 NSE circular publishes a non-CAS reference close;
        # CAS securities have a different continuous-session cutoff. No
        # instrument-specific trade eligibility is inferred by this API.
        candidate["security_timing_scope"] = (
            "NON_CAS_REFERENCE" if day.isoformat() in OFFICIAL_SPECIAL_SESSIONS
            else "GENERIC_NSE_CASH_REFERENCE")
        candidate["security_specific_eligibility_verified"] = False
        selected, selected_status = candidate, state
        break
    source_row = (checks["days"].get(selected["date"]) if checks and selected else None)
    daily = {
        "state": selected_status if selected is not None else "NOT_FOUND",
        "health": source_row.get("health") if source_row else "UNAVAILABLE",
        "checked_at": source_row.get("checked_at") if source_row else None,
        "source_url": (source_row.get("evidence") or {}).get("source_url")
            if source_row else None,
        "revisions": revised[:8],
    }
    rss_state = (checks or {}).get("rss") or {}
    rss_data = rss_state.get("evidence") or {}
    notices = rss_data.get("notices", []) if isinstance(rss_data, dict) else []
    announcements = {
        "state": ("REVIEW_REQUIRED" if notices else
                  "CHECKED" if rss_state.get("health") == "FRESH"
                  else "UNAVAILABLE"),
        "health": rss_state.get("health", "UNAVAILABLE"),
        "checked_at": rss_state.get("checked_at"),
        "source_url": (checks or {}).get("circulars_source_url"),
        "notices": notices[:6],
        "review_scope": ("Recent NSE circular RSS headlines; PDF amendments are not "
                         "automatically interpreted as new trading hours."),
    }
    crosscheck = {
        "date_timings": daily,
        "nse_circulars": announcements,
        "enabled": checks is not None,
    }
    common = {
        "exchange": "NSE", "segment": "EQUITY_CASH",
        "timezone": "Asia/Kolkata", "as_of": now.isoformat(),
        "calendar_health": health,
        "calendar_retrieved_at": calendar.get("retrieved_at") if calendar else None,
        "display_only": True, "execution_calendar_unchanged": True,
        "execution_authorization": _execution_authorization(selected),
        "crosscheck": crosscheck,
    }
    if not selected:
        return {
            **common,
            "status": "UNAVAILABLE", "session": None,
            "warning": ("No trustworthy upcoming NSE cash session could be established. "
                        "Official circulars and date-specific timings may be incomplete."),
        }
    basic_verified = (selected["confidence"] in
                      ("OFFICIAL_CIRCULAR", "RECENT_PROVIDER_CALENDAR") and
                      not selected["source_conflict"])
    if checks is not None:
        basic_verified = (basic_verified and
                          selected_status in ("MATCH", "DATE_API_DISCOVERY") and
                          daily["health"] == "FRESH" and
                          announcements["state"] == "CHECKED" and
                          announcements["health"] == "FRESH" and not revised)
    warnings = []
    if selected["source_conflict"] or selected_status == "CONFLICT":
        warnings.append("Conflicting published calendar and NSE date-specific timing; review sources.")
    if revised:
        warnings.append("Recent date-specific exchange updates changed the expected session.")
    if announcements["state"] == "REVIEW_REQUIRED":
        warnings.append("New relevant NSE circular headlines require manual verification; "
                        "linked circular details are not automatically interpreted.")
    elif checks is not None and announcements["state"] != "CHECKED":
        warnings.append("Official NSE circular feed unavailable; no absence-of-change assurance.")
    if checks is not None and daily["health"] != "FRESH":
        warnings.append("Date-specific NSE session hours are unverified or cached.")
    if selected["kind"] == "SPECIAL":
        warnings.append("Special cash-session times are display only; instrument auctions may differ.")
    if not warnings:
        warnings.append("Crosschecked schedules are not a live exchange-status guarantee.")
    return {
        **common, "status": "VERIFIED" if basic_verified else "PROVISIONAL",
        "session": selected, "warning": " ".join(warnings),
    }
