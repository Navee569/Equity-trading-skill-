"""Official NSE price-band + bhavcopy circuit history for Stage 2.

Processes every completed cash session in the 126-session lookback. It never
substitutes an undated 'latest' file for missing historical evidence. Supports
NSE published sec_list and sec_bhavdata_full formats, storing raw-file SHA256
and resumable date snapshots. Unknown/missing rows block that security.
"""
from __future__ import annotations

import csv
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation
import hashlib
import io
import json
import os
from pathlib import Path
import urllib.request
from uuid import uuid4

from .core import IST

BAND_URL = "https://nsearchives.nseindia.com/content/equities/sec_list_{date}.csv"
BHAV_URL = "https://nsearchives.nseindia.com/products/content/sec_bhavdata_full_{date}.csv"
ROOT = Path("trader/state/overnight/circuit-evidence")
MAX_BYTES = 4_000_000
TOLERANCE = Decimal("0.10")  # upper-bound only, for NSE tick/rounding
VALID_BANDS = frozenset((Decimal("2"), Decimal("5"), Decimal("10"),
                         Decimal("20")))


class CircuitUnavailable(ValueError):
    pass


def _num(value):
    try:
        number = Decimal(str(value).replace(",", "").strip())
        if not number.is_finite() or number < 0:
            raise InvalidOperation()
        return number
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise CircuitUnavailable("INVALID_NSE_CIRCUIT_PRICE") from exc


def _rows(raw):
    # Small but valid fixtures and compact official reports are still valid
    # CSV. Validate their headers and rows below instead of imposing an
    # arbitrary minimum file size that rejects them before parsing.
    if not isinstance(raw, bytes) or not 1 <= len(raw) <= MAX_BYTES:
        raise CircuitUnavailable("INVALID_NSE_CIRCUIT_REPORT")
    try:
        reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig")))
        if not reader.fieldnames:
            raise CircuitUnavailable("NSE_CIRCUIT_NO_HEADER")
        for row in reader:
            if not row or not any(row.values()):
                continue
            if None in row:
                raise CircuitUnavailable("NSE_CIRCUIT_CORRUPT_CSV")
            yield {k.strip().upper(): (v or "").strip()
                   for k, v in row.items()}
    except (UnicodeError, csv.Error, TypeError) as exc:
        raise CircuitUnavailable("NSE_CIRCUIT_UNREADABLE_CSV") from exc


def parse_bands(raw, members):
    names = {t[:-3] for t in members}
    result = {}
    for row in _rows(raw):
        symbol = row.get("SYMBOL", "")
        series = row.get("SERIES", "")
        if symbol not in names or series != "EQ":
            continue
        if symbol in result:
            raise CircuitUnavailable("DUPLICATE_NSE_PRICE_BAND")
        cols = [k for k in row if k == "BAND" or
                "PRICE BAND" in k or "APPLICABLE" in k]
        if len(cols) != 1:
            raise CircuitUnavailable("NSE_PRICE_BAND_FORMAT_CHANGED")
        raw_band = row[cols[0]].upper().replace("%", "").replace("+/-", "").strip()
        if raw_band in ("NO BAND", "NO PRICE BAND", "NA", "N.A.", "NIL"):
            result[symbol] = None
        else:
            band = _num(raw_band)
            if band not in VALID_BANDS:
                # NSE may introduce another band: do not assume it is safe.
                raise CircuitUnavailable("UNKNOWN_NSE_PRICE_BAND")
            result[symbol] = band
    return result


def parse_bhavcopy(raw, members):
    names = {t[:-3] for t in members}
    result = {}
    needed = ("PREV_CLOSE", "HIGH_PRICE", "LOW_PRICE", "CLOSE_PRICE")
    for row in _rows(raw):
        symbol = row.get("SYMBOL", "")
        if symbol not in names or row.get("SERIES") != "EQ":
            continue
        if symbol in result:
            raise CircuitUnavailable("DUPLICATE_NSE_BHAVCOPY_EQUITY")
        if any(not row.get(name) for name in needed):
            raise CircuitUnavailable("NSE_BHAVCOPY_MISSING_PRICE_FIELD")
        prev, high, low, close = (_num(row[name]) for name in needed)
        if not prev or not close or not high or not low or (
                not low <= close <= high):
            raise CircuitUnavailable("NSE_BHAVCOPY_OHLC_INVALID")
        result[symbol] = (prev, high, low, close)
    return result


def daily(raw_bands, raw_bhav, members, day):
    bands = parse_bands(raw_bands, members)
    candles = parse_bhavcopy(raw_bhav, members)
    observed = {}
    for ticker in members:
        key = ticker[:-3]
        if key not in candles or key not in bands:
            observed[ticker] = None  # unknown, NEVER zero
            continue
        band, bar = bands[key], candles[key]
        if band is None:
            # NSE F&O equities can have a flexing dynamic price range even
            # where the static band report says NO BAND. This report cannot
            # establish their 126-session circuit-event history, so DO NOT
            # record zero hits as though the instrument were verified clean.
            # A separately proven dynamic-band audit would be needed.
            observed[ticker] = None
            continue
        prev, high, low, close = bar
        upper = (prev * (1 + band / 100)).quantize(Decimal("0.01"))
        lower = (prev * (1 - band / 100)).quantize(Decimal("0.01"))
        # A static circuit is touched if the completed day's HIGH/LOW
        # reaches the published bound, even if the stock later closes away
        # from the limit. Close-only detection undercounts circuit events.
        upper_hit = high >= upper - TOLERANCE
        lower_hit = low <= lower + TOLERANCE
        observed[ticker] = int(upper_hit or lower_hit)
    return {
        "schema": 1, "as_of": day.isoformat(),
        "band_url": BAND_URL.format(date=day.strftime("%d%m%Y")),
        "bhav_url": BHAV_URL.format(date=day.strftime("%d%m%Y")),
        "band_sha256": hashlib.sha256(raw_bands).hexdigest(),
        "bhav_sha256": hashlib.sha256(raw_bhav).hexdigest(),
        "members_sha256": hashlib.sha256(
            "\n".join(sorted(members)).encode()).hexdigest(),
        "hits": observed, "orders_possible": False, "paper_only": True}


def _fetch(url, *, opener=None):
    if not url.startswith("https://nsearchives.nseindia.com/"):
        raise CircuitUnavailable("UNTRUSTED_NSE_REPORT_ORIGIN")
    req = urllib.request.Request(
        url, headers={"User-Agent": "Mozilla/5.0",
                      "Referer": "https://www.nseindia.com/",
                      "Accept": "text/csv,text/plain"})
    connect = opener if opener is not None else urllib.request.urlopen
    try:
        with connect(req, timeout=25) as response:
            raw = response.read(MAX_BYTES + 1)
            resolved = response.geturl()
    except (OSError, TimeoutError, ValueError) as exc:
        raise CircuitUnavailable("OFFICIAL_NSE_ARCHIVE_NOT_AVAILABLE") from exc
    if resolved != url or not 100 <= len(raw) <= MAX_BYTES or (
            raw[:100].lower().lstrip().startswith((b"<html", b"<!doctype"))):
        raise CircuitUnavailable("UNTRUSTED_NSE_ARCHIVE_RESPONSE")
    return raw


def _write_once(path, blob):
    if path.is_symlink():
        raise CircuitUnavailable("CIRCUIT_CACHE_SYMLINK")
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + "." + uuid4().hex + ".tmp")
    try:
        with temp.open("xb") as handle:
            handle.write(blob)
            handle.flush()
            os.fsync(handle.fileno())
        if path.exists() or path.is_symlink():
            raise CircuitUnavailable("CIRCUIT_CACHE_CONCURRENT_WRITE")
        os.link(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def _cached(path, day, members=None):
    """Validate immutable cache contents before reuse, including old generations."""
    if path.is_symlink():
        raise CircuitUnavailable("CIRCUIT_CACHE_SYMLINK")
    try:
        if not 1 <= path.stat().st_size <= MAX_BYTES:
            raise CircuitUnavailable("CIRCUIT_CACHE_OVERSIZED")
        record = json.loads(path.read_bytes())
        hits = record.get("hits") if isinstance(record, dict) else None
        if not isinstance(hits, dict) or not hits:
            raise CircuitUnavailable("CIRCUIT_CACHE_INCONSISTENT")
        digest = hashlib.sha256("\n".join(sorted(hits)).encode()).hexdigest()
        if (record.get("schema") != 1 or record.get("as_of") != day.isoformat()
                or record.get("members_sha256") != digest
                or any(v is not None and (type(v) is not int or v not in (0, 1))
                       for v in hits.values())
                or (members is not None and set(hits) != set(members))
                or any(not isinstance(record.get(k), str) or len(record[k]) != 64
                       or any(c not in "0123456789abcdef" for c in record[k])
                       for k in ("band_sha256", "bhav_sha256"))):
            raise CircuitUnavailable("CIRCUIT_CACHE_INCONSISTENT")
        return record
    except (OSError, ValueError, TypeError, KeyError) as exc:
        if isinstance(exc, CircuitUnavailable):
            raise
        raise CircuitUnavailable("CIRCUIT_CACHE_UNREADABLE") from exc


def collect_day(root, day, members, *, now=None, opener=None):
    stamp = datetime.now(IST) if now is None else now.astimezone(IST)
    if stamp < datetime.combine(day, time(17, 0), IST):
        raise CircuitUnavailable("CIRCUIT_DAY_NOT_COMPLETED")
    path = Path(root) / ROOT / (day.isoformat() + ".json")
    digest = hashlib.sha256("\n".join(sorted(members)).encode()).hexdigest()
    version = Path(root) / ROOT / "membership" / digest / path.name
    if any(p.is_symlink() for p in (path, version, *version.parents)):
        raise CircuitUnavailable("CIRCUIT_CACHE_SYMLINK")
    if version.is_file():
        return _cached(version, day, members)
    if path.is_file():
        legacy = _cached(path, day)
        if legacy["members_sha256"] == digest:
            return _cached(path, day, members)
        # A valid cache for another membership is evidence, not corruption.
        # Keep it immutable and obtain this membership from original NSE files.
        path = version
    archive_date = day.strftime("%d%m%Y")
    band = _fetch(BAND_URL.format(date=archive_date), opener=opener)
    bhav = _fetch(BHAV_URL.format(date=archive_date), opener=opener)
    record = daily(band, bhav, members, day)
    try:
        _write_once(path, (json.dumps(record, sort_keys=True,
                                       allow_nan=False) + "\n").encode())
    except (FileExistsError, CircuitUnavailable) as exc:
        if isinstance(exc, CircuitUnavailable) and str(exc) != "CIRCUIT_CACHE_CONCURRENT_WRITE":
            raise
        # Concurrent workers may finish the same real collection. Validate the
        # immutable winner; never overwrite it or turn a safe race into an outage.
        return _cached(path, day, members)
    return _cached(path, day, members)


def rolling(root, days, members, *, now=None, opener=None):
    if (not isinstance(days, (list, tuple)) or len(days) != 126 or
            len(days) != len(set(days)) or days != sorted(days) or
            any(not isinstance(day, date) or isinstance(day, datetime)
                for day in days)):
        raise CircuitUnavailable("REQUIRE_126_ORDERED_NSE_SESSIONS")
    counts = {symbol: 0 for symbol in members}
    complete = {symbol: True for symbol in members}
    provenance = []
    for day in days:
        record = collect_day(root, day, members, now=now, opener=opener)
        provenance.append((day.isoformat(),
                           record["band_sha256"], record["bhav_sha256"]))
        for ticker in members:
            value = record["hits"].get(ticker)
            if value not in (0, 1):
                complete[ticker] = False
            else:
                counts[ticker] += value
    history_fingerprint = hashlib.sha256(
        json.dumps(provenance, sort_keys=True).encode()).hexdigest()
    latest = days[-5:]
    recent = {ticker: 0 for ticker in members}
    # Stage 3 Donchian has its own 120-session <6-hit rule. It must not
    # quietly reuse the positional 126-session/15-percent threshold.
    # All snapshots are immutable and individually dated; a missing hit
    # is UNKNOWN, never zero, and poisons the entire verified circuit flag.
    last120 = {ticker: 0 for ticker in members}
    for day in days[-120:]:
        record = collect_day(root, day, members, now=now, opener=opener)
        for ticker in members:
            value = record["hits"].get(ticker)
            if value not in (0, 1):
                complete[ticker] = False
            else:
                last120[ticker] += value
    for day in latest:
        record = collect_day(root, day, members, now=now, opener=opener)
        for ticker in members:
            value = record["hits"].get(ticker)
            if value not in (0, 1):
                complete[ticker] = False
            else:
                recent[ticker] += value
    return {"as_of": days[-1].isoformat(),
            "source_kind": "NSE_BHAVCOPY_BANDS_126_SESSIONS",
            "sha256": history_fingerprint, "days": len(days),
            "stocks": {ticker: {"circuit_hits_126": counts[ticker],
                                "circuit_hits_120": last120[ticker],
                                "circuit_hits_5": recent[ticker],
                                "circuit_history_verified": complete[ticker]}
                       for ticker in members},
            "paper_only": True, "orders_possible": False}
