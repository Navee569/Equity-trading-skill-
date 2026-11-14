"""Strict operator import of independently audited NSE eligibility evidence.

This does NOT assert an external CSV is authentic. The operator must obtain
official dated surveillance, price-band, sector and corporate-action reports
and verify their provenance before supplying the aggregated CSV. No inferred
or default 'clean' statuses are permitted. No live trading.
"""
from __future__ import annotations

import argparse
import csv
from datetime import date, datetime
import hashlib
import io
import json
import os
from pathlib import Path
from uuid import uuid4

from .core import IST
from .nifty500_universe import current_nifty500_master
from .positional_eligibility import load

FIELDS = (
    "ticker", "as_of", "sector", "adjusted_prices_verified",
    "surveillance_verified", "circuit_history_verified",
    "asm_stage", "gsm_stage", "t2t", "circuit_hits_126", "circuit_hits_5",
)
MAX_IMPORT_BYTES = 250_000


class ImportError(ValueError):
    pass


def _yes(value):
    if value not in ("TRUE", "FALSE"):
        raise ImportError("EXPLICIT_TRUE_OR_FALSE_REQUIRED")
    return value == "TRUE"


def _int(value, upper):
    if not value.isdigit():
        raise ImportError("NONINTEGER_CIRCUIT_OR_STAGE")
    number = int(value)
    if not 0 <= number <= upper:
        raise ImportError("OUT_OF_RANGE_CIRCUIT_OR_STAGE")
    return number


def import_csv(root, day, csv_source, sources, *, now=None):
    if not isinstance(day, date) or isinstance(day, datetime):
        raise ImportError("INVALID_AUDIT_DAY")
    clock = datetime.now(IST) if now is None else now.astimezone(IST)
    if clock.date() < day or clock.hour < 17 and clock.date() == day:
        raise ImportError("AUDIT_NOT_FINAL_EOD")
    if not isinstance(sources, dict) or any(
            not isinstance(sources.get(name), str) or
            len(sources[name]) < 8 for name in (
                "sector", "surveillance", "circuit", "adjustments")):
        raise ImportError("FOUR_SOURCE_PROVENANCE_REFERENCES_REQUIRED")
    path = Path(csv_source)
    if (path.is_symlink() or not path.is_file() or
            path.stat().st_size < 100 or path.stat().st_size > MAX_IMPORT_BYTES):
        raise ImportError("AUDITED_CSV_INVALID")
    raw = path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    try:
        reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig")))
        if set(reader.fieldnames or ()) != set(FIELDS):
            raise ImportError("AUDITED_CSV_HEADER_MISMATCH")
        rows = list(reader)
        if any(None in row for row in rows):
            raise ImportError("AUDITED_CSV_COLUMN_MISMATCH")
    except (UnicodeError, csv.Error) as exc:
        raise ImportError("AUDITED_CSV_UNREADABLE") from exc
    official = current_nifty500_master(root, now=clock)
    expected = sorted(official)
    if len(rows) != len(expected):
        raise ImportError("FULL_CURRENT_NIFTY500_AUDIT_REQUIRED")
    audited = {}
    for row in rows:
        if row["as_of"] != day.isoformat() or row["ticker"] not in official:
            raise ImportError("WRONG_AUDIT_DATE_OR_INDEX_MEMBERSHIP")
        ticker = row["ticker"]
        if ticker in audited:
            raise ImportError("DUPLICATED_AUDIT_TICKER")
        sector = row["sector"].strip()
        if not 2 <= len(sector) <= 100:
            raise ImportError("SECTOR_UNAVAILABLE")
        flags = {name: _yes(row[name]) for name in (
            "adjusted_prices_verified", "surveillance_verified",
            "circuit_history_verified", "t2t")}
        # FALSE may be a genuine audited exclusion. It never becomes TRUE
        # by omission, default or inference from index membership.
        flags.update({
            "as_of": day.isoformat(),
            "sector": sector,
            "asm_stage": _int(row["asm_stage"], 4),
            "gsm_stage": _int(row["gsm_stage"], 4),
            "circuit_hits_126": _int(row["circuit_hits_126"], 126),
            "circuit_hits_5": _int(row["circuit_hits_5"], 5),
        })
        if flags["circuit_hits_5"] > flags["circuit_hits_126"]:
            raise ImportError("RECENT_CIRCUITS_EXCEED_TOTAL_CIRCUITS")
        audited[ticker] = flags
    if sorted(audited) != expected:
        raise ImportError("INDEX_AUDIT_SYMBOL_COVERAGE_INCOMPLETE")
    record = {
        "schema": 1, "as_of": day.isoformat(), "benchmark": "NIFTY500",
        "orders_possible": False, "paper_only": True,
        "source_kind": "DATED_EXCHANGE_AND_ADJUSTMENT_AUDIT",
        "captured_at": clock.isoformat(),
        "universe_sha256": hashlib.sha256("\n".join(expected).encode()).hexdigest(),
        "source": sources,
        "input_csv_sha256": digest,
        "stocks": audited,
    }
    destination = (Path(root).resolve() /
                   "trader/state/overnight/eligibility" /
                   (day.isoformat() + ".json"))
    if destination.is_symlink() or destination.exists():
        raise ImportError("AUDIT_ALREADY_EXISTS_NEVER_OVERWRITE")
    destination.parent.mkdir(parents=True, exist_ok=True)
    tmp = destination.with_name(destination.name + "." + uuid4().hex + ".tmp")
    linked = False
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(record, handle, indent=2, sort_keys=True, allow_nan=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        if destination.exists() or destination.is_symlink():
            raise ImportError("AUDIT_CONCURRENT_WRITE_CONFLICT")
        # Exclusive link avoids overwriting a simultaneously created audit.
        os.link(tmp, destination)
        linked = True
        verified = load(root, day, expected, now=clock)
        if len(verified) != len(expected):
            raise ImportError("IMPORTED_AUDIT_FAILED_VERIFICATION")
        return {"status": "IMPORTED", "as_of": day.isoformat(),
                "members": len(verified), "csv_sha256": digest,
                "output": str(destination), "paper_only": True}
    except Exception:
        if linked:
            destination.unlink(missing_ok=True)
        raise
    finally:
        tmp.unlink(missing_ok=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Import independently audited NSE eligibility CSV")
    parser.add_argument("--root", default=".")
    parser.add_argument("--as-of", required=True)
    parser.add_argument("--csv", required=True)
    for name in ("sector", "surveillance", "circuit", "adjustments"):
        parser.add_argument("--source-" + name, required=True)
    args = parser.parse_args(argv)
    sources = {name: getattr(args, "source_" + name)
               for name in ("sector", "surveillance", "circuit", "adjustments")}
    outcome = import_csv(args.root, date.fromisoformat(args.as_of),
                         args.csv, sources)
    print(json.dumps(outcome, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
