"""Single authoritative NIFTY 500 membership for every paper strategy.

The same verified official list supplies Intraday, Swing, Positional, research,
REST instrument mappings and the Full-mode stream. No broad NSE EQ fallback
is permitted. Only same-IST-day validated membership authorizes new BUYs.
"""
from __future__ import annotations

import argparse
import csv
from datetime import datetime
import io
import json
import os
from pathlib import Path
import re
import sys
import time as clock_time
import urllib.request
from uuid import uuid4

from .core import DataError, IST, symbol

OFFICIAL_URLS = (
    "https://nsearchives.nseindia.com/content/indices/ind_nifty500list.csv",
    "https://www.niftyindices.com/IndexConstituent/ind_nifty500list.csv",
)
STATE_PATH = Path("trader/state/nifty500-constituents.json")
MAX_CSV_BYTES = 256_000
MAX_CACHE_BYTES = 100_000
# The index comprises 500 companies; multiple share classes can create a few
# extra constituent rows. Reject truncated or accidentally broad source files.
# The published index CSV can include REITs, BE series and a dummy hedge row.
# Only its valid NSE EQ cash equities are eligible for this adapter.
MIN_CONSTITUENTS = 495
MAX_CONSTITUENTS = 510


def _validate(master):
    if (not isinstance(master, dict) or
            not MIN_CONSTITUENTS <= len(master) <= MAX_CONSTITUENTS):
        raise DataError("NIFTY 500 source is incomplete or unexpectedly large")
    unique_isins = set()
    for ticker, isin in master.items():
        try:
            valid = symbol(ticker, "NSE") == ticker
        except ValueError:
            valid = False
        if (not valid or not isinstance(isin, str) or
                not re.fullmatch(r"IN[A-Z0-9]{10}", isin) or
                isin in unique_isins):
            raise DataError("NIFTY 500 contains an invalid or repeated NSE instrument")
        unique_isins.add(isin)
    return master


def parse_constituents(raw: bytes) -> dict[str, str]:
    """Parse and validate the official NIFTY 500 CSV without partial acceptance."""
    if not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_CSV_BYTES:
        raise DataError("NIFTY 500 CSV missing or exceeds size limit")
    try:
        csv_text = raw.decode("utf-8-sig")
        reader = csv.DictReader(io.StringIO(csv_text))
        columns = {k.strip() for k in (reader.fieldnames or [])}
        if not {"Company Name", "Symbol", "Series", "ISIN Code"} <= columns:
            raise DataError("unexpected official NIFTY 500 CSV headers")
        constituents = {}
        for row in reader:
            if None in row:
                raise DataError("malformed NIFTY 500 CSV row")
            data = {str(k).strip(): (v or "").strip() for k, v in row.items()}
            if not any(data.values()):
                continue
            if data["Series"] in ("RR", "BE"):
                continue
            if data["Symbol"] == "DUMMYHEG" and data["ISIN Code"].startswith("DUM"):
                continue
            if data["Series"] != "EQ" or not data["Company Name"]:
                raise DataError("NIFTY 500 contains an unsupported NSE security")
            ticker = symbol(data["Symbol"], "NSE")
            isin = data["ISIN Code"].upper()
            if ticker in constituents:
                raise DataError("duplicate NIFTY 500 constituent")
            constituents[ticker] = isin
    except (UnicodeError, csv.Error, TypeError, KeyError, ValueError) as exc:
        raise DataError("invalid official NIFTY 500 constituent CSV") from exc
    return _validate(constituents)


def _company_names(raw, constituents):
    """Company labels come from the same official CSV; never from NSE EQ."""
    try:
        reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig")))
        names = {}
        for row in reader:
            if not row or not any(row.values()):
                continue
            ticker = symbol(row["Symbol"].strip(), "NSE")
            name = row["Company Name"].strip()
            if ticker not in constituents:
                continue
            if (ticker in names or
                    not 1 <= len(name) <= 160 or
                    any(ord(ch) < 32 for ch in name)):
                raise DataError("unverifiable NIFTY 500 company label")
            names[ticker] = name
        if set(names) != set(constituents):
            raise DataError("NIFTY 500 name list incomplete")
        return names
    except (KeyError, UnicodeError, ValueError, AttributeError, TypeError,
            csv.Error) as exc:
        raise DataError("NIFTY 500 company labels unavailable") from exc



def parse_official_industries(raw, constituents):
    """Risk grouping from the same official index constituent CSV.

    The published field is Industry, not a hand-guessed stock-sector map.
    Never use a third-party or NSE-EQ-wide classification as a fallback.
    """
    try:
        reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig")))
        if "Industry" not in (reader.fieldnames or []):
            raise DataError("NIFTY500_OFFICIAL_INDUSTRY_COLUMN_UNAVAILABLE")
        buckets = {}
        for row in reader:
            if not row or not any(row.values()):
                continue
            if row.get("Series", "").strip() != "EQ":
                continue
            ticker = symbol(row["Symbol"].strip(), "NSE")
            if ticker not in constituents:
                continue
            name = row.get("Industry", "").strip()
            if (ticker in buckets or not 2 <= len(name) <= 100 or
                    any(ord(c) < 32 for c in name)):
                raise DataError("NIFTY500_INDUSTRY_CLASSIFICATION_INVALID")
            buckets[ticker] = name
        if set(buckets) != set(constituents):
            raise DataError("NIFTY500_INDUSTRY_COVERAGE_INCOMPLETE")
        return buckets
    except (UnicodeError, TypeError, KeyError, csv.Error, ValueError) as exc:
        if isinstance(exc, DataError):
            raise
        raise DataError("NIFTY500_INDUSTRY_CSV_INVALID") from exc


def verified_industries(root=".", *, now=None, fetcher=None):
    """Get all current official industry buckets; refuse stale/partial sources."""
    at = datetime.now(IST) if now is None else now.astimezone(IST)
    master = current_nifty500_master(root, now=at)
    path = Path(root) / STATE_PATH
    if path.is_symlink():
        raise DataError("NIFTY500_INDUSTRY_CACHE_SYMLINK")
    doc = json.loads(path.read_text(encoding="utf-8"))
    cached = doc.get("industry_names")
    if (isinstance(cached, dict) and set(cached) == set(master) and
            all(isinstance(v, str) and 2 <= len(v) <= 100
                for v in cached.values())):
        return cached
    # Existing same-day caches created by older versions have no industry
    # metadata. Re-fetch the *official* CSV and require exact membership
    # equality rather than accepting a stale classification.
    fetch = fetcher or _download
    for url in OFFICIAL_URLS:
        try:
            raw = fetch(url)
            if parse_constituents(raw) != master:
                raise DataError("INDEX_CHANGED_DURING_SECTOR_REFRESH")
            industries = parse_official_industries(raw, master)
            # The index cache remains authoritative for BUY authorization.
            # Other code may refresh it concurrently. Do not clobber it here.
            return industries
        except (DataError, ValueError, OSError, TypeError):
            continue
    raise DataError("CURRENT_OFFICIAL_NIFTY500_INDUSTRIES_UNAVAILABLE")

def _download(url):
    request = urllib.request.Request(
        url, headers={"User-Agent": "Mozilla/5.0", "Accept": "text/csv,*/*"})
    with urllib.request.urlopen(request, timeout=15) as response:
        return response.read(MAX_CSV_BYTES + 1)


def _read_today(path, at):
    if path.is_symlink():
        raise DataError("NIFTY 500 cache must not be a symlink")
    if not path.is_file() or path.stat().st_size > MAX_CACHE_BYTES:
        return None
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        stamp = datetime.fromisoformat(doc["fetched_at"])
        if (doc["version"] != 1 or doc["source"] not in OFFICIAL_URLS or
                stamp.tzinfo is None or stamp.utcoffset() is None or
                stamp.astimezone(IST).date() != at.date() or
                stamp.astimezone(IST) > at or
                doc["count"] != len(doc["constituents"])):
            return None
        return _validate(doc["constituents"])
    except (OSError, TypeError, ValueError, KeyError, UnicodeError, OverflowError):
        return None


def _atomic_write(path, data):
    if path.is_symlink():
        raise DataError("refusing a symlinked NIFTY 500 cache target")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + "." + uuid4().hex + ".tmp")
    try:
        with temporary.open("xb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        if path.is_symlink():
            raise DataError("NIFTY 500 cache target changed to a symlink")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def load_nifty500_master(root, *, now=None, fetcher=None):
    """Return only official index instruments; fail closed on missing freshness.

    A fresh verified file survives a process restart. On the next IST day a
    new official CSV is required; old constituents are never treated as current.
    The caller applies retry backoff when both official endpoints are blocked.
    """
    at = datetime.now(IST) if now is None else now
    if not isinstance(at, datetime) or at.tzinfo is None or at.utcoffset() is None:
        raise DataError("NIFTY 500 refresh requires an aware clock")
    at = at.astimezone(IST)
    path = Path(root) / STATE_PATH
    cached = _read_today(path, at)
    if cached is not None:
        return cached
    fetch = fetcher or _download
    for url in OFFICIAL_URLS:
        try:
            csv_bytes = fetch(url)
            constituents = parse_constituents(csv_bytes)
            company_names = _company_names(csv_bytes, constituents)
        except (OSError, DataError, UnicodeError, ValueError, TypeError):
            continue
        # Industry metadata is mandatory for NEW positional risk sizing, but
        # must never invalidate the pre-existing current-index membership
        # refresh used by unrelated intraday and swing strategies.
        try:
            industry_names = parse_official_industries(csv_bytes, constituents)
        except (OSError, DataError, UnicodeError, ValueError, TypeError):
            industry_names = None
        document = {"version": 1, "source": url,
                    "fetched_at": at.isoformat(),
                    "count": len(constituents), "constituents": constituents,
                    "company_names": company_names}
        if industry_names is not None:
            document["industry_names"] = industry_names
        data = (json.dumps(document, sort_keys=True, separators=(",", ":"),
                           allow_nan=False) + "\n").encode("utf-8")
        if len(data) > MAX_CACHE_BYTES:
            raise DataError("NIFTY 500 cache exceeds size limit")
        _atomic_write(path, data)
        return constituents
    raise DataError("fresh official NIFTY 500 constituents unavailable; no broad NSE fallback")

def current_nifty500_master(root=".", *, now=None):
    """Read the verified, same-IST-day local cache without any network call.

    Safety-critical paper BUY authorization must not hang on public endpoints.
    Only the independent refresh job performs downloads. An absent/stale list
    always blocks new entries rather than falling back to all NSE equities.
    """
    at = datetime.now(IST) if now is None else now
    if not isinstance(at, datetime) or at.tzinfo is None or at.utcoffset() is None:
        raise DataError("NIFTY 500 authorization clock must be aware")
    at = at.astimezone(IST)
    members = _read_today(Path(root) / STATE_PATH, at)
    if members is None:
        raise DataError("NIFTY500_CURRENT_MEMBERSHIP_UNAVAILABLE")
    return members


def nifty500_company_names(root=".", *, now=None):
    """Trusted advisory labels for research, not an authorization source."""
    at = datetime.now(IST) if now is None else now
    if not isinstance(at, datetime) or at.tzinfo is None or at.utcoffset() is None:
        return {}
    at = at.astimezone(IST)
    path = Path(root) / STATE_PATH
    try:
        members = _read_today(path, at)
        if members is None:
            return {}
        doc = json.loads(path.read_text(encoding="utf-8"))
        saved = doc.get("company_names")
        if (doc.get("count") != len(members) or
                doc.get("source") not in OFFICIAL_URLS or
                not isinstance(saved, dict) or set(saved) != set(members) or
                any(not isinstance(name, str) or not 1 <= len(name) <= 160 or
                    any(ord(ch) < 32 for ch in name)
                    for name in saved.values())):
            return {}
        return saved
    except (OSError, UnicodeError, ValueError, TypeError, KeyError, DataError):
        return {}


def nifty500_status(root=".", *, now=None):
    """Read-only health of the *current* verified list; never download on status."""
    at = datetime.now(IST) if now is None else now
    if not isinstance(at, datetime) or at.tzinfo is None or at.utcoffset() is None:
        raise DataError("NIFTY 500 health clock must be aware")
    at = at.astimezone(IST)
    path = Path(root) / STATE_PATH
    try:
        members = _read_today(path, at)
        if members is not None:
            record = json.loads(path.read_text(encoding="utf-8"))
            if (record.get("count") == len(members) and
                    record.get("source") in OFFICIAL_URLS):
                return {"status": "CURRENT", "count": len(members),
                        "last_success_at": record["fetched_at"],
                        "source": record["source"], "paper_only": True,
                        "orders_possible": False}
    except (OSError, DataError, ValueError, TypeError, KeyError, UnicodeError):
        pass
    # Refresh can atomically replace or delete the cache between two reads.
    # Status must never invent valid membership or crash the dashboard.
    return {"status": "NO_CURRENT_INDEX", "count": 0, "last_success_at": None,
            "source": None, "paper_only": True, "orders_possible": False}


def nifty500_symbols(root=".", *, now=None):
    """Return only validated current constituents, not a file-based watchlist."""
    return tuple(sorted(load_nifty500_master(root, now=now)))


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Current official NIFTY 500 constituent refresh; no NSE EQ master")
    parser.add_argument("command", choices=("once", "run", "status"))
    parser.add_argument("--root", default=".")
    parser.add_argument("--interval", type=int, default=3600)
    args = parser.parse_args(argv)
    if args.interval < 60 or args.interval > 86400:
        parser.error("interval must be 60..86400 seconds")
    if args.command == "status":
        result = nifty500_status(args.root)
        print(json.dumps(result, sort_keys=True), flush=True)
        return 0 if result["status"] == "CURRENT" else 2
    try:
        while True:
            try:
                members = load_nifty500_master(args.root)
                report = nifty500_status(args.root)
                report["count"] = len(members)
                print(json.dumps(report, sort_keys=True), flush=True)
            except (DataError, OSError, ValueError, TypeError):
                print(json.dumps({"status": "NO_CURRENT_INDEX", "count": 0,
                    "paper_only": True, "orders_possible": False}), flush=True)
                if args.command == "once":
                    return 2
            if args.command == "once":
                return 0
            clock_time.sleep(args.interval)
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
