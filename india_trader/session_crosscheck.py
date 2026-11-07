"""Bounded, read-only crosschecks for the dashboard NSE cash session.

Date-specific Upstox market timings can change the *displayed* schedule.
NSE official circular RSS only raises review flags: headlines must never be
misinterpreted as a signed exchange timetable. No trade execution imports.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta
from email.utils import parsedate_to_datetime
import json
import os
from pathlib import Path
import re
from threading import Lock
from time import monotonic
from urllib.parse import urlparse
import urllib.request
import uuid
import xml.etree.ElementTree as ET

from .core import IST
from .provider_credentials import resolve_credentials

TIMINGS_URL = "https://api.upstox.com/v2/market/timings/"
NSE_RSS_URL = "https://archives.nseindia.com/content/RSS/Circulars.xml"
NSE_CIRCULARS_URL = "https://www.nseindia.com/resources/exchange-communication-circulars"
CACHE = Path("trader/state/market-session-crosscheck.json")
MAX_BYTES = 320_000
HTTP_TIMEOUT = 4
TIMING_TTL = timedelta(hours=1)
RSS_TTL = timedelta(hours=1)
CACHE_MAX_AGE = timedelta(hours=24)
RETRY_SECONDS = 15 * 60
MAX_DAYS = 7
MAX_NOTICES = 6
OFFICIAL_HOSTS = frozenset(("www.nseindia.com", "nseindia.com",
                           "archives.nseindia.com", "nsearchives.nseindia.com"))
_LOCK = Lock()
_LAST_ATTEMPT = {}

# Narrow terms reduce false positives from operational and issuer circulars.
_SCHEDULE_WORDS = re.compile(
    r"\b(?:muhurat trading|special (?:live )?trading session|"
    r"trading holiday|special trading hours|market timings?|"
    r"market closure|exchange closure|change in trading hours|"
    r"disaster recovery (?:trading )?session|"
    r"live trading session|change in trading session|"
    r"trading (?:session )?timings?)\b", re.IGNORECASE)
_EXCLUDED_WORDS = re.compile(
    r"\b(?:holding statement|reporting of holdings?|"
    r"settlement calendar|listing of equity shares|"
    r"mutual fund|subscription|margin|"
    r"trading system certification)\b", re.IGNORECASE)


class CrosscheckError(ValueError):
    pass


def _request(url, token=""):
    headers = {"Accept": "application/json" if url.startswith(TIMINGS_URL)
               else "application/xml,text/xml;q=0.9,*/*;q=0.5",
               "User-Agent": "IndiaTraderPaperCalendar/0.4"}
    if token and url.startswith(TIMINGS_URL):
        headers["Authorization"] = "Bearer " + token
    with urllib.request.urlopen(
        urllib.request.Request(url, headers=headers), timeout=HTTP_TIMEOUT
    ) as response:
        raw = response.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise CrosscheckError("calendar source response too large")
    return raw


def fetch_timing(day, token=""):
    # Validated date-string prevents path injection into the fixed host.
    parsed = date.fromisoformat(day)
    if parsed.isoformat() != day:
        raise CrosscheckError("invalid date")
    return _request(TIMINGS_URL + day, token)


def fetch_nse_rss():
    return _request(NSE_RSS_URL)


def parse_timing(raw, day):
    """Parse Upstox GET /v2/market/timings/{date} NSE epoch milliseconds."""
    try:
        doc = json.loads(raw)
        if not isinstance(doc, dict) or doc.get("status") != "success" or (
                not isinstance(doc.get("data"), list)):
            raise ValueError("not a valid timing response")
        if not doc["data"]:
            # An empty response is not sufficient evidence of a market closure.
            raise ValueError("empty timing response")
        seen = set()
        found = None
        for item in doc["data"]:
            if not isinstance(item, dict) or not isinstance(item.get("exchange"), str):
                raise ValueError("invalid exchange row")
            exchange = item["exchange"]
            if exchange in seen:
                raise ValueError("duplicated exchange in timing response")
            seen.add(exchange)
            if exchange != "NSE":
                continue
            start_ms, end_ms = item["start_time"], item["end_time"]
            if (type(start_ms) is not int or type(end_ms) is not int or
                    not 1_000_000_000_000 <= start_ms < end_ms <= 99_999_999_999_999):
                raise ValueError("invalid timing epoch")
            start = datetime.fromtimestamp(start_ms / 1000, IST)
            end = datetime.fromtimestamp(end_ms / 1000, IST)
            if (start.date().isoformat() != day or end.date().isoformat() != day or
                    end - start > timedelta(hours=12)):
                raise ValueError("timing outside requested NSE date")
            found = {"state": "OPEN", "start": start.strftime("%H:%M"),
                     "end": end.strftime("%H:%M"),
                     "source_url": TIMINGS_URL + day}
        return found or {"state": "CLOSED", "source_url": TIMINGS_URL + day}
    except (KeyError, ValueError, TypeError, OverflowError, OSError) as exc:
        raise CrosscheckError("unusable NSE date-specific timings") from exc


def parse_nse_rss(raw, now):
    """Review-relevant official circular headlines, not circular PDF contents."""
    if (not isinstance(raw, bytes) or len(raw) > MAX_BYTES or
            b"<!DOCTYPE" in raw.upper() or b"<!ENTITY" in raw.upper()):
        raise CrosscheckError("invalid or unsafe official RSS")
    try:
        root = ET.fromstring(raw)
        entries = root.findall("./channel/item")
        if not entries:
            entries = root.findall(".//{*}entry")
        if not entries or len(entries) > 500:
            raise ValueError("no official RSS entries")
        latest = None
        flagged = []
        for item in entries:
            title = (item.findtext("title") or item.findtext("{*}title") or "").strip()
            link = (item.findtext("link") or "").strip()
            if not link:
                atom = item.find("{*}link")
                link = atom.get("href", "") if atom is not None else ""
            pub = (item.findtext("pubDate") or item.findtext("{*}published") or
                   item.findtext("{*}updated") or "").strip()
            if not title or not link or not pub:
                continue
            url = urlparse(link)
            if url.hostname not in OFFICIAL_HOSTS or url.scheme not in ("https", "http"):
                continue
            # Older official NSE archives may publish HTTP item links.
            # Upgrade a trusted domain to HTTPS before exposing it in the UI.
            if url.scheme == "http":
                url = url._replace(scheme="https")
                link = url.geturl()
            published = parsedate_to_datetime(pub).astimezone(IST) if (
                "," in pub) else datetime.fromisoformat(pub).astimezone(IST)
            age = now - published
            if age < timedelta(hours=-1):
                continue
            if latest is None or latest < published:
                latest = published
            if age > timedelta(days=45):
                continue
            if not _SCHEDULE_WORDS.search(title) or _EXCLUDED_WORDS.search(title):
                continue
            # Already accounted for in the independently verified pinned circular.
            if "CMTR76941" in link.upper() and now.year == 2026:
                continue
            flagged.append({"title": title[:200], "url": link[:550],
                            "published_at": published.isoformat()})
        if latest is None:
            raise ValueError("no dated trusted NSE entries")
        flagged.sort(key=lambda item: item["published_at"], reverse=True)
        return {"source": NSE_RSS_URL, "latest_entry_at": latest.isoformat(),
                "notices": flagged[:MAX_NOTICES],
                "limited_to_recent_feed": True}
    except (ET.ParseError, ValueError, TypeError, OverflowError, AttributeError,
            IndexError, KeyError) as exc:
        raise CrosscheckError("unusable official NSE circular feed") from exc


def _cache_read(path, now):
    try:
        if not path.is_file() or path.stat().st_size > MAX_BYTES:
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get("version") != 1:
            return {}
        saved = datetime.fromisoformat(data["saved_at"]).astimezone(IST)
        if not timedelta(0) <= now - saved <= CACHE_MAX_AGE:
            return {}
        return data
    except (OSError, ValueError, TypeError, KeyError, OverflowError):
        return {}


def _valid_age(payload, now, ttl):
    if not isinstance(payload, dict) or not payload.get("checked_at"):
        return False
    try:
        at = datetime.fromisoformat(payload["checked_at"]).astimezone(IST)
        return timedelta(0) <= now - at <= ttl
    except (ValueError, TypeError, KeyError, OverflowError):
        return False


def _allowed(key, force):
    with _LOCK:
        current = monotonic()
        last = _LAST_ATTEMPT.get(key)
        if last is not None and current - last < (30 if force else RETRY_SECONDS):
            return False
        _LAST_ATTEMPT[key] = current
        return True


def _atomic(path, doc):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        tmp.write_text(json.dumps(doc, sort_keys=True, allow_nan=False),
                       encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def check(root, now, *, through=None, force=False, timing_fetcher=None, rss_fetcher=None):
    """Retrieve short-horizon dates and recent NSE circulars in parallel.

    Returns safe typed evidence only. An unavailable NSE RSS source cannot be
    considered proof that no exchange circular exists.
    """
    root = Path(root)
    cache = root / CACHE
    current = _cache_read(cache, now)
    days = {}
    upper = min(
        max(2, (through - now.date()).days + 2) if through else MAX_DAYS,
        MAX_DAYS)
    requested = [(now.date() + timedelta(days=i)).isoformat()
                 for i in range(upper)]
    saved_days = current.get("days", {}) if isinstance(current.get("days"), dict) else {}
    previous_rss = current.get("rss")
    tasks = {}
    results = {}
    now_label = now.isoformat()

    if timing_fetcher is None or rss_fetcher is None:
        try:
            token = resolve_credentials(
                root=root, compose_dir="/run/secrets", now=now).get(
                    "UPSTOX_ANALYTICS_TOKEN", "")
        except (OSError, ValueError, TypeError):
            token = ""
    else:
        token = ""

    with ThreadPoolExecutor(max_workers=5) as pool:
        for day in requested:
            cached = saved_days.get(day)
            if _valid_age(cached, now, TIMING_TTL) and not force:
                days[day] = {**cached, "health": "FRESH"}
                continue
            if _allowed((str(cache.resolve()), "timings", day), force):
                tasks[pool.submit((timing_fetcher or fetch_timing), day, token)] = ("timing", day)
            elif cached and _valid_age(cached, now, CACHE_MAX_AGE):
                days[day] = {**cached, "health": "STALE"}
            else:
                days[day] = {"health": "UNAVAILABLE", "evidence": None}
        if _valid_age(previous_rss, now, RSS_TTL) and not force:
            rss = {**previous_rss, "health": "FRESH"}
        elif _allowed((str(cache.resolve()), "rss"), force):
            tasks[pool.submit(rss_fetcher or fetch_nse_rss)] = ("rss", "")
            rss = None
        else:
            rss = ({**previous_rss, "health": "STALE"} if
                   _valid_age(previous_rss, now, CACHE_MAX_AGE)
                   else {"health": "UNAVAILABLE", "evidence": None})
        for future in as_completed(tasks):
            kind, day = tasks[future]
            try:
                raw = future.result()
                if kind == "timing":
                    value = {"checked_at": now_label,
                             "evidence": parse_timing(raw, day),
                             "health": "FRESH"}
                    days[day] = value
                    results[day] = value
                else:
                    evidence = parse_nse_rss(raw, now)
                    rss = {"checked_at": now_label,
                           "evidence": evidence, "health": "FRESH"}
            except (OSError, ValueError, TypeError, KeyError, OverflowError):
                previous = saved_days.get(day) if kind == "timing" else previous_rss
                safe = ({**previous, "health": "STALE"}
                        if _valid_age(previous, now, CACHE_MAX_AGE)
                        else {"health": "UNAVAILABLE", "evidence": None})
                if kind == "timing":
                    days[day] = safe
                else:
                    rss = safe
    if rss is None:
        rss = {"health": "UNAVAILABLE", "evidence": None}
    persist = {
        "version": 1, "saved_at": now_label,
        "days": {d: {k: v for k, v in data.items() if k != "health"}
                 for d, data in days.items()
                 if data.get("evidence") is not None},
        "rss": {k: v for k, v in rss.items() if k != "health"}
        if rss.get("evidence") is not None else None
    }
    try:
        _atomic(cache, persist)
    except OSError:
        pass  # Fresh evidence is still valid in this response.
    return {
        "days": days, "rss": rss,
        "timings_source_url": TIMINGS_URL,
        "circulars_source_url": NSE_CIRCULARS_URL,
        "monitoring_scope": ("Recent NSE RSS headlines only; linked circular text "
                             "must be independently reviewed for revised session hours.")
    }
