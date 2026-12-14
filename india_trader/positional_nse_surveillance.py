"""Stage 2 NSE regulatory indicator ingestion (REG1_IND DDMMYY).

NSE/SURV/65097 specifies the column order and sentinel 100=NOT in a
measure; zero is NOT equivalent to unflagged. This module does not claim the
REG1 file proves corporate-action adjustment, sector, or historical circuits.
Those require separately verified evidence. Paper-only; fail closed.
"""
from __future__ import annotations

import csv
from datetime import date, datetime, time
import hashlib
import io
import json
import re
import urllib.request
import urllib.error
import time as clock_time
from pathlib import Path
from http.cookiejar import CookieJar
from urllib.parse import urlencode, urlsplit

from .core import IST

MAX_BYTES = 2_000_000
BASE = "https://www.nseindia.in/api/reports"
PORTAL = "https://www.nseindia.in/all-reports"
SCHEMA_URL = "https://www.nseindia.com/static/regulations/exchange-market-surveillance-actions"
_ARCHIVE = [{
    "name": "Surveillance Indicator New",
    "type": "daily-reports",
    "category": "capital-market",
    "section": "equities",
}]


class SurveillanceUnavailable(ValueError):
    pass


def url_for(day):
    if not isinstance(day, date) or isinstance(day, datetime):
        raise SurveillanceUnavailable("NSE_REPORT_INVALID_DAY")
    params = {
        "archives": json.dumps(_ARCHIVE),
        "date": day.strftime("%d-%b-%Y"),
        "type": "equities",
        "mode": "single",
    }
    return BASE + "?" + urlencode(params)


def _download_once(day, *, opener=None):
    """Download the dated surveillance CSV through NSE's All Reports API.

    NSE redirects the public .com portal to .in and serves the report from
    /api/reports after the portal has established its Akamai cookies. Keep a
    cookie-aware opener for both requests; do not fall back to guessed archive
    paths or treat an HTML/404 page as source evidence.
    """
    url = url_for(day)
    if opener is None:
        session = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(CookieJar())
        )
        fetch = session.open
    else:
        fetch = opener

    try:
        warmup = urllib.request.Request(
            PORTAL,
            headers={
                "User-Agent": "Mozilla/5.0",
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "en-US,en;q=0.9",
            },
        )
        with fetch(warmup, timeout=20) as response:
            response.read(256_000)
            warmup_url = response.geturl()

        warmup_parts = urlsplit(warmup_url)
        if (warmup_parts.scheme != "https" or
                warmup_parts.hostname != "www.nseindia.in" or
                warmup_parts.path.rstrip("/") != "/all-reports"):
            raise SurveillanceUnavailable("NSE_REPORT_PORTAL_REDIRECT_UNEXPECTED")

        request = urllib.request.Request(
            url,
            headers={
                "User-Agent": "Mozilla/5.0",
                "Referer": PORTAL,
                "Accept": "text/csv,text/plain,application/octet-stream,*/*;q=0.8",
                "Accept-Language": "en-US,en;q=0.9",
            },
        )
        with fetch(request, timeout=30) as response:
            content = response.read(MAX_BYTES + 1)
            final_url = response.geturl()
    except SurveillanceUnavailable:
        raise
    except (OSError, ValueError, TimeoutError) as exc:
        raise SurveillanceUnavailable("NSE_REG1_DOWNLOAD_UNAVAILABLE") from exc

    if final_url != url or not 10_000 <= len(content) <= MAX_BYTES:
        raise SurveillanceUnavailable("NSE_REG1_UNEXPECTED_REDIRECT_OR_SIZE")
    first_line = content.splitlines()[0].lstrip(b"\xef\xbb\xbf") if content else b""
    if first_line.lstrip().lower().startswith((b"<html", b"<!doctype")):
        raise SurveillanceUnavailable("NSE_REG1_RECEIVED_HTML")
    if (b"Symbol" not in first_line or b"Status" not in first_line or
            b"Series" not in first_line or b"GSM" not in first_line):
        raise SurveillanceUnavailable("NSE_REG1_UNEXPECTED_REPORT_FORMAT")
    return content


def download(day, *, opener=None):
    """Retry only transient real transport failures; malformed proof stays blocked."""
    for attempt in range(3):
        try:
            return _download_once(day, opener=opener)
        except SurveillanceUnavailable as exc:
            cause = exc.__cause__
            if (opener is not None or attempt == 2 or
                    str(exc) != "NSE_REG1_DOWNLOAD_UNAVAILABLE"):
                raise
            if isinstance(cause, urllib.error.HTTPError):
                if cause.code not in (408, 429, 500, 502, 503, 504):
                    raise
                retry = cause.headers.get("Retry-After") if cause.headers else None
                if retry is not None:
                    if not retry.isdigit() or int(retry) > 5:
                        raise
                    clock_time.sleep(int(retry))
                    continue
            clock_time.sleep((0.5, 1.0)[attempt])


def _clean(token):
    if not isinstance(token, str):
        raise SurveillanceUnavailable("NSE_REG1_INVALID_CELL")
    return token.strip().lstrip("\ufeff")


def _stage(token, allowed, *, no_measure=100):
    value = _clean(token)
    if not re.fullmatch(r"\d{1,3}", value):
        raise SurveillanceUnavailable("NSE_REG1_INVALID_STAGE")
    n = int(value)
    if n not in allowed:
        raise SurveillanceUnavailable("NSE_REG1_UNKNOWN_STAGE")
    # Internal 0 denotes NOT under ASM/GSM; the NSE's own code 0
    # denotes IDENTIFIED and MUST exclude new paper BUYs.
    return 0 if n == no_measure else max(1, min(4, n))


def _row_values(row, lookup):
    if lookup is None:
        if len(row) < 60 or (len(row) > 60 and
                             any(_clean(x) for x in row[60:])):
            raise SurveillanceUnavailable("NSE_REG1_POSITIONAL_FORMAT_CHANGED")
        return [row[k] for k in (1, 3, 4, 5, 6, 9)]
    required = ("symbol", "status", "series", "gsm", "longasm", "shortasm")
    if not all(key in lookup for key in required):
        raise SurveillanceUnavailable("NSE_REG1_HEADER_CHANGED")
    return [row[lookup[key]] for key in required]


def _header_lookup(row):
    normalized = [re.sub(r"[^a-z0-9]+", "", _clean(v).lower())
                  for v in row]
    if "symbol" not in normalized or "gsm" not in normalized:
        return None
    def get(*patterns):
        for pattern in patterns:
            for idx, name in enumerate(normalized):
                if name == pattern or name.startswith(pattern):
                    return idx
        return None
    output = {
        "symbol": get("symbol"),
        "status": get("status"),
        "series": get("series"),
        "gsm": get("gsm"),
        "longasm": get("longtermadditionalsurveillancemeasure",
                       "longtermasm"),
        "shortasm": get("shorttermadditionalsurveillancemeasure",
                        "shorttermasm"),
    }
    if any(v is None for v in output.values()):
        raise SurveillanceUnavailable("NSE_REG1_HEADER_NOT_DOCUMENTED")
    return output


def parse(raw, day, members):
    """Interpret official report, with a dated and hashed source record.

    Every Nifty500 member must appear exactly once. Unknown/suspended/non-EQ
    status is excluded, NEVER given safe flags. Unknown stage codes fail the
    complete snapshot, because their risk semantics could have changed.
    """
    if not isinstance(day, date) or isinstance(day, datetime):
        raise SurveillanceUnavailable("NSE_REPORT_INVALID_DAY")
    if (not isinstance(raw, bytes) or
            not 10_000 <= len(raw) <= MAX_BYTES):
        raise SurveillanceUnavailable("NSE_REG1_UNEXPECTED_SOURCE_SIZE")
    expected = set(members)
    if not 495 <= len(expected) <= 510:
        raise SurveillanceUnavailable("NSE_NIFTY500_MEMBERSHIP_UNAVAILABLE")
    try:
        reader = csv.reader(io.StringIO(raw.decode("utf-8-sig")))
        first = next(reader)
        lookup = _header_lookup(first)
        stream = reader if lookup is not None else iter([first, *reader])
        observed = {}
        for row in stream:
            if not row or not any(_clean(x) for x in row):
                continue
            if lookup is not None and len(row) <= max(lookup.values()):
                raise SurveillanceUnavailable("NSE_REG1_TRUNCATED_ROW")
            name, status, series, gsm, long_asm, short_asm = (
                _clean(v) for v in _row_values(row, lookup))
            ticker = name + ".NS"
            if ticker not in expected:
                continue
            if ticker in observed:
                raise SurveillanceUnavailable("NSE_REG1_DUPLICATE_INDEX_MEMBER")
            if not re.fullmatch(r"[A-Z0-9_.&-]{1,24}", name):
                raise SurveillanceUnavailable("NSE_REG1_UNTRUSTED_SYMBOL")
            status, series = status.upper(), series.upper()
            if status not in ("A", "S", "I") or not re.fullmatch(
                    r"[A-Z]{2}", series):
                raise SurveillanceUnavailable("NSE_REG1_UNEXPECTED_MARKET_STATUS")
            gsm_internal = _stage(gsm, {100, 0, 1, 2, 3, 4, 6})
            asm_internal = max(
                _stage(long_asm, {100, 1, 2, 3, 4}),
                _stage(short_asm, {100, 1, 2}))
            observed[ticker] = {
                "asm_stage": asm_internal,
                "gsm_stage": gsm_internal,
                "t2t": series != "EQ" or status != "A",
                "nse_gsm_code": int(gsm),
                "nse_long_asm_code": int(long_asm),
                "nse_short_asm_code": int(short_asm),
                "nse_series": series,
                "nse_status": status,
            }
        if set(observed) != expected:
            raise SurveillanceUnavailable(
                "NSE_REG1_INCOMPLETE_NIFTY500_COVERAGE")
        return {
            "as_of": day.isoformat(),
            "source_url": url_for(day), "schema_reference": SCHEMA_URL,
            "sha256": hashlib.sha256(raw).hexdigest(),
            "count": len(observed), "stocks": observed,
            "paper_only": True, "orders_possible": False}
    except (UnicodeError, csv.Error, IndexError, ValueError) as exc:
        if isinstance(exc, SurveillanceUnavailable):
            raise
        raise SurveillanceUnavailable("NSE_REG1_UNREADABLE") from exc


def collect(day, members, *, now=None, opener=None, root=None):
    clock = datetime.now(IST) if now is None else now.astimezone(IST)
    if not isinstance(day, date) or isinstance(day, datetime):
        raise SurveillanceUnavailable("NSE_REPORT_INVALID_DAY")
    if clock < datetime.combine(day, time(17, 0), IST):
        raise SurveillanceUnavailable("NSE_REG1_NOT_COMPLETED_EOD")
    if root is None:
        return parse(download(day, opener=opener), day, members)
    path = (Path(root)/"trader/state/overnight/surveillance-evidence" /
            (day.isoformat()+".json"))
    if any(p.is_symlink() for p in (path, *path.parents)):
        raise SurveillanceUnavailable("NSE_REG1_CACHE_SYMLINK")

    def cached():
        try:
            if not path.is_file() or not 1 <= path.stat().st_size <= MAX_BYTES*2:
                raise SurveillanceUnavailable("NSE_REG1_CACHE_INVALID")
            doc = json.loads(path.read_bytes())
            if not isinstance(doc, dict) or not isinstance(doc.get("csv"), str):
                raise SurveillanceUnavailable("NSE_REG1_CACHE_INVALID")
            raw = doc["csv"].encode("utf-8")
            captured = datetime.fromisoformat(doc["captured_at"])
            if (doc.get("schema") != 1 or doc.get("as_of") != day.isoformat()
                    or doc.get("source_url") != url_for(day)
                    or doc.get("orders_possible") is not False
                    or doc.get("paper_only") is not True
                    or captured.tzinfo is None or
                    not datetime.combine(day, time(17), IST) <= captured <= clock
                    or hashlib.sha256(raw).hexdigest() != doc.get("sha256")):
                raise SurveillanceUnavailable("NSE_REG1_CACHE_PROVENANCE_INVALID")
            # Always reparse for the caller's actual membership; never reuse
            # safe flags from a different universe or trust a cached count.
            result = parse(raw, day, members)
            result["cache_status"] = "VALIDATED_DATED_RAW_REPORT"
            return result
        except (OSError, ValueError, KeyError, TypeError, UnicodeError) as exc:
            if isinstance(exc, SurveillanceUnavailable):
                raise
            raise SurveillanceUnavailable("NSE_REG1_CACHE_UNREADABLE") from exc

    if path.exists():
        return cached()
    raw = download(day, opener=opener)
    result = parse(raw, day, members)
    captured = max(clock, datetime.now(IST)) if opener is None else clock
    document = {"schema": 1, "as_of": day.isoformat(),
                "source_url": url_for(day), "sha256": result["sha256"],
                "captured_at": captured.isoformat(), "paper_only": True,
                "orders_possible": False, "csv": raw.decode("utf-8")}
    blob = (json.dumps(document, sort_keys=True, allow_nan=False)+"\n").encode()
    if len(blob) > MAX_BYTES*2:
        raise SurveillanceUnavailable("NSE_REG1_CACHE_OVERSIZED")
    from .positional_nse_circuits import _write_once, CircuitUnavailable
    try:
        _write_once(path, blob)
    except (FileExistsError, CircuitUnavailable) as exc:
        if isinstance(exc, CircuitUnavailable) and str(exc) != "CIRCUIT_CACHE_CONCURRENT_WRITE":
            raise
    # Re-read using publication time; never claim proof existed before capture.
    clock = max(clock, captured)
    return cached()


def compare_operator_rows(audited, official):
    """Return exact conflict tickers; never silently normalize bad operator data."""
    errors = {}
    for ticker, row in audited.items():
        remote = official["stocks"].get(ticker)
        if remote is None:
            errors[ticker] = "MISSING_NSE_REG1_MEMBER"
        elif any(row.get(k) != remote[k] for k in
                 ("asm_stage", "gsm_stage", "t2t")):
            errors[ticker] = "NSE_SURVEILLANCE_CONFLICT"
    return errors
