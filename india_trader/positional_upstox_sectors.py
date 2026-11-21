"""Read-only authenticated company sector classifications for Stage 2.

Official current Nifty 500 Index 'Industry' is provenance metadata, NOT
automatically interchangeable with a broker's 'sector' concentration group.
Upstox documents GET /v2/fundamentals/{isin}/profile -> data.sector.
A missing/unverified sector fails new BUY eligibility, never uses 'UNKNOWN'
as a real sector risk bucket.
"""
from __future__ import annotations

from datetime import date, datetime
import hashlib
import json
import os
from pathlib import Path
import re
import urllib.request
import urllib.error
from uuid import uuid4

from .provider_credentials import get_credential
from .intraday_sources import UPSTOX_HEADERS

API = "https://api.upstox.com/v2/fundamentals/"
CACHE = Path("trader/state/overnight/sector-evidence")
MAX_BYTES = 100_000


class SectorUnavailable(ValueError):
    pass


def _profile(isin, token, *, opener=None):
    if not re.fullmatch(r"IN[A-Z0-9]{10}", isin):
        raise SectorUnavailable("UPSTOX_SECTOR_INVALID_ISIN")
    if not isinstance(token, str) or not token or any(ch.isspace() for ch in token):
        raise SectorUnavailable("UPSTOX_SECTOR_TOKEN_MISSING")
    endpoint = API + isin + "/profile"
    req = urllib.request.Request(
        endpoint, headers={**UPSTOX_HEADERS,
                           "Authorization": "Bearer " + token})
    connect = opener or urllib.request.urlopen
    try:
        with connect(req, timeout=18) as response:
            raw = response.read(MAX_BYTES + 1)
            final = response.geturl()
    except urllib.error.HTTPError as exc:
        # Preserve a safe status code for retries; never log the request,
        # Authorization header or arbitrary provider response text.
        raise SectorUnavailable(f"UPSTOX_PROFILE_HTTP_{exc.code}") from exc
    except (OSError, ValueError, TimeoutError) as exc:
        raise SectorUnavailable("UPSTOX_PROFILE_SOURCE_UNAVAILABLE") from exc
    if final != endpoint or not 12 <= len(raw) <= MAX_BYTES:
        raise SectorUnavailable("UPSTOX_PROFILE_UNTRUSTED_RESPONSE")
    try:
        item = json.loads(raw)
        if item.get("status") != "success" or not isinstance(item.get("data"), dict):
            raise SectorUnavailable("UPSTOX_PROFILE_INVALID_STATUS")
        sector = item["data"].get("sector")
        if (not isinstance(sector, str) or not 2 <= len(sector.strip()) <= 100 or
                any(ord(ch) < 32 for ch in sector)):
            raise SectorUnavailable("UPSTOX_PROFILE_SECTOR_UNAVAILABLE")
        return {"sector": sector.strip(),
                "provider": "UPSTOX_PROFILE",
                "isin": isin,
                "response_sha256": hashlib.sha256(raw).hexdigest()}
    except (ValueError, UnicodeError, TypeError, KeyError) as exc:
        if isinstance(exc, SectorUnavailable):
            raise
        raise SectorUnavailable("UPSTOX_PROFILE_PARSE_FAILURE") from exc


def load_one(root, as_of, ticker, isin, *, token, opener=None):
    target = Path(root) / CACHE / as_of.isoformat() / (ticker + ".json")
    if target.is_symlink():
        raise SectorUnavailable("UPSTOX_SECTOR_CACHE_SYMLINK")
    if target.is_file():
        try:
            doc = json.loads(target.read_text(encoding="utf-8"))
            if (doc.get("ticker") != ticker or doc.get("as_of") != as_of.isoformat()
                    or doc.get("isin") != isin or
                    doc.get("provider") != "UPSTOX_PROFILE" or
                    not isinstance(doc.get("sector"), str) or
                    len(doc["sector"]) < 2):
                raise SectorUnavailable("UPSTOX_SECTOR_CACHE_INVALID")
            return doc
        except (OSError, ValueError, UnicodeError, TypeError) as exc:
            if isinstance(exc, SectorUnavailable):
                raise
            raise SectorUnavailable("UPSTOX_SECTOR_CACHE_UNREADABLE") from exc
    doc = _profile(isin, token, opener=opener)
    doc.update({"ticker": ticker, "as_of": as_of.isoformat()})
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists() or target.is_symlink():
        raise SectorUnavailable("UPSTOX_SECTOR_CACHE_CONCURRENT_WRITE")
    blob = (json.dumps(doc, sort_keys=True, allow_nan=False) + "\n").encode()
    tmp = target.with_name(target.name + "." + uuid4().hex + ".tmp")
    try:
        with tmp.open("xb") as handle:
            handle.write(blob)
            handle.flush()
            os.fsync(handle.fileno())
        os.link(tmp, target)
    except FileExistsError as exc:
        raise SectorUnavailable("UPSTOX_SECTOR_CACHE_CONCURRENT_WRITE") from exc
    finally:
        tmp.unlink(missing_ok=True)
    return doc


def collect(root, as_of, members, *, token=None, opener=None):
    # Sequential bounded requests (<= 4/s with ordinary IO latency) preserve
    # transparent provider failures; no retries that bypass rate limits.
    from time import sleep
    access = token if token is not None else get_credential("UPSTOX_ANALYTICS_TOKEN")
    if not access:
        raise SectorUnavailable("UPSTOX_SECTOR_ACCESS_TOKEN_REQUIRED")
    result, missing = {}, {}
    for ticker, isin in sorted(members.items()):
        try:
            result[ticker] = load_one(root, as_of, ticker, isin,
                                      token=access, opener=opener)
        except (OSError, ValueError, TypeError, KeyError) as exc:
            missing[ticker] = str(exc) if isinstance(exc, SectorUnavailable) else type(exc).__name__
        # Rate limit applies to source calls across the worker. The
        # overall provider cap should also be controlled by deployment.
        sleep(0.25)
    return {"stocks": result, "missing": missing,
            "as_of": as_of.isoformat(),
            "source": "https://upstox.com/developer/api-documentation/get-company-profile/",
            "paper_only": True, "orders_possible": False}
