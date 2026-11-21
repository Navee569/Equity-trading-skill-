"""Dated NSE security-master identity for cash-series and symbol migrations."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, time
import csv
import gzip
import hashlib
import io
from pathlib import Path
import re

from .core import IST
from .positional_nse_circuits import _fetch, _write_once

ROOT=Path('trader/state/overnight/security-history-evidence')
URL='https://nsearchives.nseindia.com/content/cm/NSE_CM_security_{day}.csv.gz'
MAX_BYTES=4_000_000


class SecurityHistoryError(ValueError):
    pass


def parse(raw):
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(raw)) as stream:
            text=stream.read(20_000_001)
        if len(text)>20_000_000:
            raise SecurityHistoryError('NSE_SECURITY_HISTORY_OVERSIZED')
        reader=csv.DictReader(io.StringIO(text.decode('utf-8-sig')))
        if not reader.fieldnames or not {'ISIN','TckrSymb','SctySrs'}<=set(reader.fieldnames):
            raise SecurityHistoryError('NSE_SECURITY_HISTORY_SCHEMA_INVALID')
        result={}
        for row in reader:
            if None in row or any(v is None for v in row.values()):
                raise SecurityHistoryError('NSE_SECURITY_HISTORY_TRUNCATED')
            isin,symbol,series=(row[k].strip() for k in ('ISIN','TckrSymb','SctySrs'))
            if series not in ('EQ','BE','BZ'):
                continue
            if not re.fullmatch(r'IN[A-Z0-9]{10}',isin) or not re.fullmatch(r'[A-Z0-9_.&-]+',symbol):
                continue # NSE test instruments are not real ISIN securities.
            key=(symbol,series)
            if key in result.get(isin,[]):
                raise SecurityHistoryError('NSE_SECURITY_HISTORY_DUPLICATE')
            result.setdefault(isin,[]).append(key)
        if not result:
            raise SecurityHistoryError('NSE_SECURITY_HISTORY_EMPTY')
        return result
    except (OSError,UnicodeError,csv.Error) as exc:
        raise SecurityHistoryError('NSE_SECURITY_HISTORY_UNREADABLE') from exc


def collect(root,day,*,now,opener=None):
    if now.astimezone(IST)<datetime.combine(day,time(18),IST):
        raise SecurityHistoryError('NSE_SECURITY_HISTORY_NOT_FINAL')
    path=Path(root)/ROOT/(day.isoformat()+'.csv.gz')
    if any(p.is_symlink() for p in (path,*path.parents)):
        raise SecurityHistoryError('NSE_SECURITY_HISTORY_SYMLINK')
    url=URL.format(day=day.strftime('%d%m%Y'))
    if path.exists():
        if not path.is_file() or not 1<=path.stat().st_size<=MAX_BYTES:
            raise SecurityHistoryError('NSE_SECURITY_HISTORY_CACHE_INVALID')
        raw=path.read_bytes()
    else:
        raw=_fetch(url,opener=opener)
        parse(raw)
        _write_once(path,raw)
    return {'as_of':day.isoformat(),'source_url':url,'sha256':hashlib.sha256(raw).hexdigest(),'identities':parse(raw)}


def resolve(root,observations,members,listings,*,now,opener=None):
    """Fill only identities proven by that exact day's official security file.

    No automatic ticker-name guessing, merging old/new ISINs, or manufacturing
    candles before listing. Ambiguous series/identity evidence remains unknown.
    """
    from . import positional_nse_price_reports as pr
    from datetime import date
    previous = {observations[i]['as_of']:observations[i-1]['as_of'] for i in range(1,len(observations))}
    def one(record):
        missing=[t for t in members if record['stocks'].get(t) is None and
                 listings.get(t,'0001-01-01')<=record['as_of']]
        if not missing:
            return record
        day=date.fromisoformat(record['as_of'])
        try:
            master=collect(root,day,now=now,opener=opener)
        except (ValueError,OSError):
            return record # Missing historical identity never becomes a zero hit.
        raw=(Path(root)/pr.ROOT/(day.isoformat()+'.zip')).read_bytes()
        parsed=pr.parse(raw,day)
        updated={**record,'stocks':dict(record['stocks'])}
        used=False
        previous_master=None
        used_previous=False
        for ticker in missing:
            aliases=master['identities'].get(members[ticker],[])
            found=[parsed['cash_stocks'][symbol+'|'+series] for symbol,series in aliases
                   if symbol+'|'+series in parsed['cash_stocks']]
            if not found and record['as_of'] in previous:
                # A file published at EOD can carry the next session's renamed
                # symbol. Corroborate the old name against the previous exact
                # master too, and reject ANY current different-ISIN conflict.
                if previous_master is None:
                    try:
                        previous_master=collect(root,date.fromisoformat(previous[record['as_of']]),now=now,opener=opener)
                    except (ValueError,OSError):
                        previous_master={}
                old_aliases=previous_master.get('identities',{}).get(members[ticker],[])
                conflict={symbol for isin,pairs in master['identities'].items() if isin!=members[ticker] for symbol,series in pairs}
                old_found=[parsed['cash_stocks'][symbol+'|'+series] for symbol,series in old_aliases
                    if symbol not in conflict and symbol+'|'+series in parsed['cash_stocks']]
                if len(old_found)==1 and old_found[0] is not None:
                    found=old_found;used_previous=True
            if len(found)==1 and found[0] is not None:
                updated['stocks'][ticker]=found[0];used=True
        if used:
            updated['security_source']={k:master[k] for k in ('as_of','source_url','sha256')}
        if used_previous:
            updated['security_previous_source']={k:previous_master[k] for k in ('as_of','source_url','sha256')}
        return updated
    # Bound first-run archive backfill; subsequent days reuse immutable files.
    with ThreadPoolExecutor(max_workers=4) as pool:
        return list(pool.map(one, observations))
