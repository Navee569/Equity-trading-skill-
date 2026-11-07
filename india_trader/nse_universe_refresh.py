"""Daily, atomic refresh of the actual official NSE EQ master (no fixed stock count).

This service has no access to a broker-order API or account secrets. It
downloads NSE's EQUITY_L.csv via the existing parser, validates every record,
publishes the complete ISIN-mapped list, and leaves the last trusted list
untouched on a failed/suspicious download. Consumers detect inode/mtime/size
changes and recalculate Full-mode rotating pages from len(master).
"""
from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import time
from uuid import uuid4

from .core import IST, DataError
from .market_data_manager import _valid_ticker
from .universe import load_nse_equities

MASTER_REL = Path("trader/universe.txt")
STATUS_REL = Path("trader/state/nse-universe-refresh.json")
MAX_MASTER_BYTES = 2_000_000
MAX_STATUS_BYTES = 16_384
MIN_RELATIVE_RETENTION = 0.70
RETRY_SECONDS = 1800


def _clock(now):
    at = datetime.now(IST) if now is None else now
    if not isinstance(at, datetime) or at.tzinfo is None or at.utcoffset() is None:
        raise ValueError("an aware NSE universe refresh clock is required")
    return at.astimezone(IST)


def read_master(path):
    """Return verified NSE_EQ-only ticker -> ISIN master; never truncate to N."""
    path = Path(path)
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_MASTER_BYTES:
        raise DataError("verified NSE EQ master missing, symlinked or oversized")
    parsed = {}
    seen_isin = set()
    for record in path.read_text(encoding="utf-8-sig").splitlines():
        if not record.strip() or record.lstrip().startswith("#"):
            continue
        fields = record.split("|")
        if len(fields) != 3:
            raise DataError("NSE EQ master requires ticker, company and ISIN")
        ticker, name, isin = [x.strip() for x in fields]
        ticker, isin = ticker.upper(), isin.upper()
        if (ticker in parsed or not name or not ticker.endswith(".NS") or
                _valid_ticker(ticker) != "NSE" or
                not re.fullmatch(r"IN[A-Z0-9]{10}", isin) or isin in seen_isin):
            raise DataError("duplicate or invalid NSE EQ security")
        seen_isin.add(isin)
        parsed[ticker] = isin
    if not parsed:
        raise DataError("NSE EQ master is empty")
    return parsed


def read_refresh_status(root, *, now=None):
    path = Path(root) / STATUS_REL
    try:
        if (path.is_symlink() or not path.is_file() or
                path.stat().st_size > MAX_STATUS_BYTES):
            return None
        doc = json.loads(path.read_text(encoding="utf-8"))
        if (not isinstance(doc, dict) or doc.get("version") != 1 or
                doc.get("paper_only") is not True or
                doc.get("orders_possible") is not False or
                doc.get("status") not in (
                    "CURRENT", "FETCH_FAILED", "SUSPICIOUS_SHRINK",
                    "STALE", "NO_UNIVERSE") or
                not isinstance(doc.get("count"), int) or doc["count"] < 0 or
                not isinstance(doc.get("updated_at"), str)):
            return None
        for field in ("updated_at", "last_success_at"):
            raw = doc.get(field)
            if raw is not None:
                stamp = datetime.fromisoformat(raw)
                if stamp.tzinfo is None or stamp.utcoffset() is None:
                    return None
        if now is not None and doc.get("last_success_at"):
            if (datetime.fromisoformat(doc["last_success_at"]).astimezone(IST)
                    .date() < _clock(now).date() and doc["status"] == "CURRENT"):
                doc["status"] = "STALE"
        return doc
    except (OSError, ValueError, TypeError, KeyError, UnicodeError):
        return None


def _atomic_write(path, content):
    path = Path(path)
    if path.is_symlink():
        raise DataError("refusing symlinked universe target")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + "." + uuid4().hex + ".tmp")
    try:
        with tmp.open("xb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        if path.is_symlink():
            raise DataError("universe target became a symlink")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def once(root, *, now=None, fetcher=None, force=False):
    root = Path(root)
    stamp = _clock(now)
    source = root / MASTER_REL
    previous = read_refresh_status(root)
    master = None
    try:
        master = read_master(source)
    except (OSError, ValueError, DataError):
        pass
    if (not force and master and previous and previous.get("last_success_at") and
            datetime.fromisoformat(previous["last_success_at"]).astimezone(IST).date()
            == stamp.date()):
        return {**previous, "status": "CURRENT", "count": len(master)}
    if (not force and previous and previous.get("updated_at") and
            previous.get("status") in ("FETCH_FAILED", "SUSPICIOUS_SHRINK")
            and 0 <= (stamp - datetime.fromisoformat(
                previous["updated_at"]).astimezone(IST)).total_seconds() < RETRY_SECONDS):
        return {**previous, "count": len(master) if master else 0}

    output = {"version": 1, "paper_only": True, "orders_possible": False,
              "status": "FETCH_FAILED", "count": len(master) if master else 0,
              "updated_at": stamp.isoformat(),
              "last_success_at": previous.get("last_success_at") if previous else None,
              "source": previous.get("source") if previous else None,
              "sha256": previous.get("sha256") if previous else None}
    fetcher = fetcher or load_nse_equities
    try:
        rows, origin = fetcher()
        if not isinstance(rows, list) or not rows or not isinstance(origin, str):
            raise DataError("NSE EQ download returned no verified securities")
        seen, isins = set(), set()
        lines = []
        for entry in rows:
            if not isinstance(entry, dict):
                raise DataError("NSE EQ downloaded record invalid")
            ticker = entry.get("ticker")
            name = entry.get("name")
            isin = entry.get("isin")
            if (not isinstance(ticker, str) or not isinstance(name, str) or
                    not isinstance(isin, str) or not name.strip() or
                    ticker in seen or isin in isins or not ticker.endswith(".NS") or
                    _valid_ticker(ticker) != "NSE" or
                    not re.fullmatch(r"IN[A-Z0-9]{10}", isin)):
                raise DataError("invalid/duplicate NSE EQ download")
            seen.add(ticker)
            isins.add(isin)
            lines.append(ticker + "|" + name.replace("|", " ") + "|" + isin + "\n")
        if master and len(rows) < len(master) * MIN_RELATIVE_RETENTION:
            output["status"] = "SUSPICIOUS_SHRINK"
        else:
            raw = "".join(lines).encode("utf-8")
            if len(raw) > MAX_MASTER_BYTES:
                raise DataError("NSE master exceeds validated file size")
            _atomic_write(source, raw)
            output.update(status="CURRENT", count=len(rows),
                          last_success_at=stamp.isoformat(), source=origin,
                          sha256=hashlib.sha256(raw).hexdigest())
    except (OSError, ValueError, TypeError, KeyError, UnicodeError, DataError):
        output["status"] = "FETCH_FAILED"
    _atomic_write(root / STATUS_REL,
                  (json.dumps(output, sort_keys=True, allow_nan=False) + "\n")
                  .encode("utf-8"))
    return output


def main(argv=None):
    parser = argparse.ArgumentParser(description="Refresh full NSE EQ master from NSE")
    parser.add_argument("command", choices=("once", "run", "status"))
    parser.add_argument("--root", default=".")
    parser.add_argument("--interval", type=int, default=3600)
    args = parser.parse_args(argv)
    if not 300 <= args.interval <= 86400:
        parser.error("refresh check interval must be 300..86400 seconds")
    root = Path(args.root)
    if args.command == "status":
        result = read_refresh_status(root, now=_clock(None))
        print(json.dumps(result or {"status": "NO_UNIVERSE",
                                   "paper_only": True, "orders_possible": False}))
        return 0
    while True:
        result = once(root)
        print(json.dumps({key: result.get(key) for key in (
            "status", "count", "last_success_at", "source",
            "paper_only", "orders_possible")}, separators=(",", ":")), flush=True)
        if args.command == "once":
            return 0 if result["status"] == "CURRENT" else 2
        try:
            time.sleep(args.interval)
        except KeyboardInterrupt:
            return 0


if __name__ == "__main__":
    raise SystemExit(main())
