"""Exact dated NSE PR archives: reported limit hits and unadjusted cash bars.

The exchange's own readme defines bhDDMMYYYY.csv as securities that hit their
price bands during the day. Absence is zero ONLY with a valid full archive,
that definition, the exact dated bh/pd members, and a traded EQ price row.
Missing archives or stock rows remain unknown. No static-band inference.
"""
from __future__ import annotations
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time
from decimal import Decimal
import csv
import hashlib
import io
import json
from pathlib import Path
import urllib.request
import zipfile

from .core import IST
from .positional_nse_circuits import _num, _write_once

ROOT = Path('trader/state/overnight/price-report-evidence')
URL = 'https://nsearchives.nseindia.com/archives/equities/bhavcopy/pr/PR{day}.zip'
MAX_BYTES = 9_000_000


class PriceReportError(ValueError):
    pass


def _rows(raw, required):
    reader = csv.DictReader(io.StringIO(raw.decode('utf-8-sig')))
    if not reader.fieldnames or not required <= set(reader.fieldnames):
        raise PriceReportError('NSE_PRICE_REPORT_SCHEMA_CHANGED')
    for row in reader:
        if None in row or any(value is None for value in row.values()):
            raise PriceReportError('NSE_PRICE_REPORT_TRUNCATED_ROW')
        yield {k: v.strip() for k, v in row.items()}


def parse(raw, day):
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            names = archive.namelist()
            if (len(names) != len(set(names)) or not 3 <= len(names) <= 30
                    or any('/' in n or '\\' in n or n.startswith('.') for n in names)
                    or sum(i.file_size for i in archive.infolist()) > 30_000_000
                    or any(i.file_size > 12_000_000 for i in archive.infolist())):
                raise PriceReportError('NSE_PRICE_ARCHIVE_UNSAFE')
            suffix = day.strftime('%d%m%Y') + '.csv'
            bh, pd = 'bh' + suffix, 'pd' + suffix
            readme = archive.read('readme.txt').decode('utf-8-sig').lower()
            description = ' '.join(readme.split())
            if 'bhddmmyyyy.csv file contains a list of securities which have hit their price bands during the day.' not in description:
                raise PriceReportError('NSE_BAND_HIT_REPORT_SCOPE_UNVERIFIED')
            hits = set()
            cash_hits = set()
            for row in _rows(archive.read(bh), {'SYMBOL', 'SERIES', 'HIGH/LOW'}):
                if row['HIGH/LOW'] not in ('H', 'L') or not row['SYMBOL']:
                    raise PriceReportError('NSE_BAND_HIT_ROW_INVALID')
                if row['SERIES'] in ('EQ', 'BE', 'BZ'):
                    cash_hits.add(row['SYMBOL'] + '|' + row['SERIES'])
                if row['SERIES'] == 'EQ':
                    hits.add(row['SYMBOL'] + '.NS')
            stocks = {}
            cash_stocks = {}
            traded_symbols = set()
            for row in _rows(archive.read(pd), {'MKT', 'SYMBOL', 'SERIES', 'PREV_CL_PR',
                        'OPEN_PRICE', 'HIGH_PRICE', 'LOW_PRICE', 'CLOSE_PRICE', 'NET_TRDQTY'}):
                if row['MKT'] == 'N':
                    traded_symbols.add(row['SYMBOL'] + '.NS')
                if row['SERIES'] not in ('EQ', 'BE', 'BZ') or row['MKT'] != 'N':
                    continue
                ticker = row['SYMBOL'] + '.NS'
                identity = row['SYMBOL'] + '|' + row['SERIES']
                if identity in cash_stocks:
                    raise PriceReportError('NSE_PRICE_REPORT_DUPLICATE_EQ')
                opening, high, low, close, volume = [_num(row[k]) for k in (
                    'OPEN_PRICE', 'HIGH_PRICE', 'LOW_PRICE', 'CLOSE_PRICE', 'NET_TRDQTY')]
                if (min(opening, high, low, close, volume) <= 0 or
                        not low <= opening <= high or not low <= close <= high):
                    cash_stocks[identity] = None  # No invented traded candle.
                    if row['SERIES'] == 'EQ':
                        stocks[ticker] = None
                    continue
                cash_stocks[identity] = {'hit': int(identity in cash_hits), 'bar': {
                    'date': day.isoformat(), 'open': float(opening), 'high': float(high),
                    'low': float(low), 'close': float(close), 'volume': float(volume)}}
                if row['SERIES'] == 'EQ':
                    stocks[ticker] = cash_stocks[identity]
            if not stocks or not hits <= traded_symbols:
                raise PriceReportError('NSE_PRICE_REPORT_EQ_COVERAGE_UNVERIFIED')
    except (OSError, KeyError, UnicodeError, csv.Error, zipfile.BadZipFile) as exc:
        raise PriceReportError('NSE_PRICE_ARCHIVE_INVALID_OR_WRONG_DATE') from exc
    return {'as_of': day.isoformat(), 'source_url': URL.format(day=day.strftime('%d%m%y')),
            'sha256': hashlib.sha256(raw).hexdigest(), 'stocks': stocks, 'cash_stocks': cash_stocks,
            'paper_only': True, 'orders_possible': False}


def collect(root, day, *, now=None, opener=None):
    at = datetime.now(IST) if now is None else now.astimezone(IST)
    if not isinstance(day, date) or isinstance(day, datetime) or at < datetime.combine(day, time(18), IST):
        raise PriceReportError('NSE_PRICE_REPORT_SESSION_NOT_FINAL')
    path = Path(root) / ROOT / (day.isoformat() + '.zip')
    if any(p.is_symlink() for p in (path, *path.parents)):
        raise PriceReportError('NSE_PRICE_REPORT_CACHE_SYMLINK')
    if path.exists():
        if not path.is_file() or not 1 <= path.stat().st_size <= MAX_BYTES:
            raise PriceReportError('NSE_PRICE_REPORT_CACHE_INVALID')
        return parse(path.read_bytes(), day)
    url = URL.format(day=day.strftime('%d%m%y'))
    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0',
                                   'Referer': 'https://www.nseindia.com/all-reports'})
    try:
        with (opener or urllib.request.urlopen)(req, timeout=25) as reply:
            raw = reply.read(MAX_BYTES + 1)
            if reply.geturl() != url or not 1 <= len(raw) <= MAX_BYTES:
                raise PriceReportError('NSE_PRICE_REPORT_ORIGIN_OR_SIZE_INVALID')
    except (OSError, ValueError) as exc:
        raise PriceReportError('DATED_NSE_PRICE_REPORT_UNAVAILABLE') from exc
    record = parse(raw, day)  # Validate before publishing immutable raw bytes.
    try:
        _write_once(path, raw)
    except FileExistsError:
        return collect(root, day, now=at, opener=opener)
    return record


def history(root, days, *, now=None, opener=None, workers=4, members=None):
    if (not isinstance(days, (list, tuple)) or not days or
            list(days) != sorted(set(days)) or not 1 <= workers <= 4):
        raise PriceReportError('NSE_PRICE_REPORT_ORDERED_SESSIONS_REQUIRED')
    def fetch(day):
        record = collect(root, day, now=now, opener=opener)
        if members is not None:
            record = {k: v for k, v in record.items() if k != 'cash_stocks'}
            record['stocks'] = {t: record['stocks'].get(t) for t in members}
        return record
    with ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(fetch, days))


def circuit_counts(reports, members):
    if len(reports) != 126 or len({d['as_of'] for d in reports}) != 126 or [d['as_of'] for d in reports] != sorted(d['as_of'] for d in reports):
        raise PriceReportError('REQUIRE_126_DATED_NSE_PRICE_REPORTS')
    result = {}
    for ticker in members:
        observed = [r['stocks'].get(ticker) for r in reports]
        complete = all(x is not None and type(x.get('hit')) is int and x['hit'] in (0, 1) for x in observed)
        result[ticker] = {'circuit_history_verified': complete}
        if complete:
            result[ticker].update({
                'circuit_hits_126': sum(x['hit'] for x in observed),
                'circuit_hits_120': sum(x['hit'] for x in observed[-120:]),
                'circuit_hits_5': sum(x['hit'] for x in observed[-5:])})
    return result
