"""Step 10 offline ingestion of *locally obtained* NSE archive reports.

No HTTP, secrets, broker APIs, broker orders or corporate-action adjustments.
An NSE-shaped CSV is NOT proof of an independently authenticated NSE download,
point-in-time membership, or tradable execution prices. Output inherits the
Step 10 fail-closed, uncertified ReplayTape contract.
"""
from __future__ import annotations

import argparse
import csv
from datetime import date, datetime, time
import hashlib
import io
import json
from pathlib import Path
import re
import sys
import zipfile

from .core import IST
from .market_scanner import trading_day
from .overnight_backtest import BacktestError, MAX_HISTORY_SYMBOLS, MAX_SESSIONS, MIN_WARMUP, ReplayTape
from .swing_scan import _universe

_BHAV = re.compile(r"BhavCopy_NSE_CM_0_0_0_(\d{8})_F_0000\.csv\.zip", re.I)
_FULL = re.compile(r"sec_bhavdata_full_(\d{8})\.csv", re.I)
_INDEX = re.compile(r"ind_close_all_(\d{8})\.csv", re.I)
_REQUIRED = {"TradDt", "TckrSymb", "SctySrs", "OpnPric", "HghPric",
             "LwPric", "ClsPric", "TtlTradgVol"}
_FULL_REQUIRED = {"SYMBOL", "SERIES", "DATE1", "OPEN_PRICE",
                  "HIGH_PRICE", "LOW_PRICE", "CLOSE_PRICE", "TTL_TRD_QNTY"}
_INDEX_HEADERS = {
    "index": ("Index Name",),
    "date": ("Index Date", "Date"),
    "open": ("Open Index Value", "Open"),
    "high": ("High Index Value", "High"),
    "low": ("Low Index Value", "Low"),
    "close": ("Closing Index Value", "Close"),
}


def _day(raw):
    if not isinstance(raw, str):
        raise BacktestError("INVALID_ARCHIVE_DATE")
    for fmt in ("%Y-%m-%d", "%d-%b-%Y", "%d-%m-%Y", "%d/%m/%Y"):
        try:
            return datetime.strptime(raw.strip(), fmt).date()
        except ValueError:
            pass
    raise BacktestError("INVALID_ARCHIVE_DATE")


def _price(raw, *, allow_zero=False):
    if not isinstance(raw, str) or not raw.strip():
        raise BacktestError("MISSING_OFFICIAL_REPORT_VALUE")
    try:
        value = float(raw.strip())
    except (ValueError, OverflowError) as exc:
        raise BacktestError("INVALID_OFFICIAL_REPORT_VALUE") from exc
    import math
    if not math.isfinite(value) or (value < 0 if allow_zero else value <= 0):
        raise BacktestError("INVALID_OFFICIAL_REPORT_VALUE")
    return value


def _bar(day, opn, high, low, close, volume):
    numbers = [_price(x) for x in (opn, high, low, close)]
    vol = _price(volume, allow_zero=True)
    if numbers[1] < max(numbers[0], numbers[3]) or (
            numbers[2] > min(numbers[0], numbers[3])) or numbers[2] > numbers[1]:
        raise BacktestError("INVALID_ARCHIVE_OHLC")
    return dict(date=day.isoformat(), open=numbers[0], high=numbers[1],
                low=numbers[2], close=numbers[3], volume=vol)


def _bytes(path, maximum):
    if path.is_symlink() or not path.is_file():
        raise BacktestError("MISSING_OR_SYMLINKED_ARCHIVE")
    if path.stat().st_size > maximum:
        raise BacktestError("OVERSIZED_ARCHIVE")
    return path.read_bytes()


def _csv_rows(data):
    try:
        text = data.decode("utf-8-sig")
        reader = csv.DictReader(io.StringIO(text, newline=""))
        if not reader.fieldnames:
            raise BacktestError("INVALID_ARCHIVE_HEADERS")
        # NSE's sec_bhavdata_full headers frequently have leading spaces.
        # Normalize headers once, then reject collisions after normalization.
        headers = [h.strip() for h in reader.fieldnames]
        if not all(headers) or len(set(headers)) != len(headers):
            raise BacktestError("INVALID_ARCHIVE_HEADERS")
        reader.fieldnames = headers
        records = list(reader)
        if any(None in row for row in records):
            raise BacktestError("INCONSISTENT_ARCHIVE_COLUMN_COUNT")
        return records, set(headers)
    except (UnicodeError, csv.Error) as exc:
        raise BacktestError("INVALID_ARCHIVE_CSV") from exc


def _bhav_rows(path, expected, symbols):
    raw = _bytes(path, 10_000_000)
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            members = archive.infolist()
            if len(members) != 1 or members[0].is_dir() or (
                Path(members[0].filename).name != members[0].filename) or (
                not members[0].filename.lower().endswith(".csv")) or (
                members[0].file_size > 40_000_000):
                raise BacktestError("UNSAFE_NSE_BHAVCOPY_ZIP")
            with archive.open(members[0]) as stream:
                data = stream.read(40_000_001)
                if len(data) > 40_000_000:
                    raise BacktestError("OVERSIZED_NSE_BHAVCOPY_CSV")
    except (zipfile.BadZipFile, RuntimeError, OSError) as exc:
        raise BacktestError("INVALID_NSE_BHAVCOPY_ZIP") from exc
    records, columns = _csv_rows(data)
    if not _REQUIRED.issubset(columns):
        raise BacktestError("UNRECOGNIZED_NSE_UDIFF_SCHEMA")
    found = {}
    target = {ticker[:-3] for ticker in symbols}
    for row in records:
        symbol = row["TckrSymb"].strip()
        if symbol not in target or row["SctySrs"].strip() != "EQ":
            continue
        if symbol in found:
            raise BacktestError("DUPLICATE_NSE_EQUITY_ROW")
        if _day(row["TradDt"]) != expected:
            raise BacktestError("NSE_BHAVCOPY_DATE_MISMATCH")
        found[symbol] = _bar(expected, row["OpnPric"], row["HghPric"],
                             row["LwPric"], row["ClsPric"], row["TtlTradgVol"])
    if set(found) != target:
        raise BacktestError("NSE_EQUITY_MISSING_FOR_SESSION")
    return found, hashlib.sha256(raw).hexdigest()


def _full_bhav_rows(path, expected, symbols):
    """Read NSE sec_bhavdata_full_DDMMYYYY.csv (unadjusted legacy report)."""
    raw = _bytes(path, 40_000_000)
    records, columns = _csv_rows(raw)
    if not _FULL_REQUIRED.issubset(columns):
        raise BacktestError("UNRECOGNIZED_NSE_FULL_BHAVCOPY_SCHEMA")
    found = {}
    target = {ticker[:-3] for ticker in symbols}
    for row in records:
        symbol = row["SYMBOL"].strip()
        if symbol not in target or row["SERIES"].strip() != "EQ":
            continue
        if symbol in found:
            raise BacktestError("DUPLICATE_NSE_EQUITY_ROW")
        if _day(row["DATE1"]) != expected:
            raise BacktestError("NSE_BHAVCOPY_DATE_MISMATCH")
        found[symbol] = _bar(expected, row["OPEN_PRICE"], row["HIGH_PRICE"],
                             row["LOW_PRICE"], row["CLOSE_PRICE"], row["TTL_TRD_QNTY"])
    if set(found) != target:
        raise BacktestError("NSE_EQUITY_MISSING_FOR_SESSION")
    return found, hashlib.sha256(raw).hexdigest()


def _index_row(path, expected):
    raw = _bytes(path, 8_000_000)
    rows, columns = _csv_rows(raw)
    headings = {}
    for key, options in _INDEX_HEADERS.items():
        found = next((h for h in options if h in columns), None)
        if found is None:
            raise BacktestError("UNRECOGNIZED_NSE_INDEX_SCHEMA")
        headings[key] = found
    selected = [row for row in rows if row[headings["index"]].strip().upper() == "NIFTY 50"]
    if len(selected) != 1:
        raise BacktestError("NIFTY_50_INDEX_DATE_OR_COUNT_MISMATCH")
    # Older NSE index archives sometimes use MM-DD-YYYY in a CSV whose file
    # name is DDMMYYYY. Resolve an ambiguous numeric date against that file's
    # expected session instead of silently selecting the wrong convention.
    raw_day = selected[0][headings["date"]]
    parsed = []
    for fmt in ("%Y-%m-%d", "%d-%b-%Y", "%d-%m-%Y", "%m-%d-%Y", "%d/%m/%Y"):
        try:
            parsed.append(datetime.strptime(raw_day.strip(), fmt).date())
        except ValueError:
            pass
    if expected not in parsed:
        raise BacktestError("NIFTY_50_INDEX_DATE_OR_COUNT_MISMATCH")
    r = selected[0]
    # The official index close-all report does not consistently include volume.
    # 0 denotes unavailable benchmark volume, NOT a measured exchange volume.
    volume = r.get("Volume", "0") or "0"
    return _bar(expected, *(r[headings[k]] for k in
                              ("open", "high", "low", "close")), volume), (
        hashlib.sha256(raw).hexdigest())


def _files(folder, expression, fmt):
    if folder.is_symlink() or not folder.is_dir():
        raise BacktestError("ARCHIVE_DIRECTORY_MISSING_OR_SYMLINKED")
    result = {}
    for path in folder.iterdir():
        if path.is_symlink():
            raise BacktestError("SYMLINK_IN_ARCHIVE_DIRECTORY")
        if not path.is_file():
            continue
        match = expression.fullmatch(path.name)
        if not match:
            continue
        try:
            day = datetime.strptime(match.group(1), fmt).date()
        except ValueError as exc:
            raise BacktestError("INVALID_ARCHIVE_FILENAME_DATE") from exc
        if day in result:
            raise BacktestError("DUPLICATE_ARCHIVE_DAY")
        result[day] = path
    if not MIN_WARMUP <= len(result) <= MAX_SESSIONS:
        raise BacktestError("INCOMPLETE_NSE_ARCHIVE_HISTORY")
    return result


def build_tape(bhavcopy_dir, index_dir, symbols, *, now=None,
               membership_events=None):
    """Return a validated Step 10 tape and verifiable input file digests.

    File hashes prove only that local inputs were unchanged. They are not NSE
    digital signatures or evidence that the data was available in the past.
    """
    tickers = _universe(symbols)
    if not tickers or len(tickers) > MAX_HISTORY_SYMBOLS:
        raise BacktestError("INVALID_ARCHIVE_UNIVERSE")
    current = now or datetime.now(IST)
    if current.tzinfo is None or current.utcoffset() is None:
        raise BacktestError("INVALID_ARCHIVE_CAPTURE_TIME")
    current = current.astimezone(IST)
    base = Path(bhavcopy_dir)
    if base.is_symlink() or not base.is_dir():
        raise BacktestError("ARCHIVE_DIRECTORY_MISSING_OR_SYMLINKED")
    filenames = [p.name for p in base.iterdir() if p.is_file()]
    has_udiff = any(_BHAV.fullmatch(n) for n in filenames)
    has_full = any(_FULL.fullmatch(n) for n in filenames)
    if has_udiff == has_full:
        raise BacktestError("AMBIGUOUS_NSE_REPORT_FORMAT")
    bhav = _files(base, _BHAV if has_udiff else _FULL,
                  "%Y%m%d" if has_udiff else "%d%m%Y")
    index = _files(Path(index_dir), _INDEX, "%d%m%Y")
    if set(bhav) != set(index):
        raise BacktestError("NSE_BHAVCOPY_INDEX_SESSION_MISMATCH")
    dates = sorted(bhav)
    if dates[-1] > current.date():
        raise BacktestError("UNPUBLISHED_FUTURE_NSE_REPORT")
    rows = {"^NSEI": []}
    rows.update({ticker: [] for ticker in tickers})
    sources = []
    for day in dates:
        equities, b_hash = (_bhav_rows(bhav[day], day, tickers) if has_udiff
                            else _full_bhav_rows(bhav[day], day, tickers))
        benchmark, i_hash = _index_row(index[day], day)
        rows["^NSEI"].append(benchmark)
        for ticker in tickers:
            rows[ticker].append(equities[ticker[:-3]])
        sources.append({"session": day.isoformat(),
                        "bhavcopy_sha256": b_hash,
                        "index_sha256": i_hash})
    if membership_events is None:
        membership = [{
            "effective_date": dates[-1].isoformat(),
            "observed_at": current.isoformat(),
            "source": "Retrospective user-supplied symbols, NOT historical members",
            "members": sorted(tickers)}]
        policy = "RETROSPECTIVE_STATIC"
    else:
        membership = membership_events
        policy = "OBSERVED_AS_OF"
    tape = {"schema": 1, "market": "NSE_CASH_DELIVERY",
            "price_policy": "RAW_UNVERIFIED",
            "membership_policy": policy,
            "source_description":
                ("Local NSE-format UDiFF ZIP" if has_udiff else
                 "Local NSE-format full bhavcopy CSV") +
                " and daily index CSV; source authenticity and PIT NOT VERIFIED",
            "captured_at": current.isoformat(), "history": rows,
            "membership_events": membership}
    special = []
    for receipt in sources:
        day = date.fromisoformat(receipt["session"])
        if day.weekday() >= 5 or (day.year == 2026 and not trading_day(day)[0]):
            special.append({"session": receipt["session"],
                            "bhavcopy_sha256": receipt["bhavcopy_sha256"],
                            "index_sha256": receipt["index_sha256"],
                            "source": "Local paired NSE-format reports, origin unverified"})
    if special:
        tape["special_sessions"] = special
    ReplayTape(tape)  # Strict existing Step 10 schema and fail-closed validators.
    return tape, sources


def main(argv=None):
    parser = argparse.ArgumentParser(description="Offline raw NSE report importer; uncertified research only")
    parser.add_argument("--bhavcopy-dir", required=True)
    parser.add_argument("--index-dir", required=True)
    parser.add_argument("--symbols", required=True)
    parser.add_argument("--membership-json", help="Optional observed-as-of events, still independently unverified")
    parser.add_argument("--out", required=True, help="New .tape.json file only")
    args = parser.parse_args(argv)
    try:
        symbols = args.symbols.split(",")
        membership = None
        if args.membership_json:
            file = Path(args.membership_json)
            if file.is_symlink() or file.stat().st_size > 200_000:
                raise BacktestError("UNSAFE_MEMBERSHIP_INPUT")
            membership = json.loads(file.read_text(encoding="utf-8"))
        record, sources = build_tape(args.bhavcopy_dir, args.index_dir, symbols,
                                     membership_events=membership)
        dest = Path(args.out)
        if not dest.name.endswith(".tape.json") or dest.is_symlink() or (
                dest.exists()) or any(p in (".git", "settings", "secrets", "overnight")
                                     for p in dest.parts) or any(
                p.is_symlink() for p in dest.parents):
            raise BacktestError("UNSAFE_OR_EXISTING_TAPE_DESTINATION")
        from .paper_portfolios import _atomic_bytes
        _atomic_bytes(dest, json.dumps(record, sort_keys=True, allow_nan=False).encode("utf-8"))
        print(json.dumps({"status":"UNCERTIFIED_NSE_FORMAT_TAPE_CREATED",
            "tape_sha256":ReplayTape(record).digest, "input_sessions":len(sources),
            "input_sha256":hashlib.sha256(json.dumps(sources, sort_keys=True).encode()).hexdigest(),
            "historical_membership_verified":False,
            "corporate_actions_verified":False,"orders_possible":False}))
        return 0
    except (ValueError,TypeError,KeyError,OSError,zipfile.BadZipFile) as exc:
        print(json.dumps({"status":"ARCHIVE_IMPORT_REJECTED",
            "reason":type(exc).__name__,"orders_possible":False}),file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
