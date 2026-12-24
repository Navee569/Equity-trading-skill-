"""Immutable macro provenance and explicit review of changed RBI meeting dates."""
from datetime import date, datetime
from hashlib import sha256
from pathlib import Path
import json
import os
from uuid import uuid4
from .orb_macro_official_sync import OfficialMacroError, RBI_HOSTS, HASH, _url, MAX_HTML_BYTES

EVIDENCE_ROOT = Path('trader/state/macro-source-evidence')
REVIEW_ROOT = Path('trader/state/macro-calendar-review')


def refuse(reason):
    raise OfficialMacroError(reason)


def safe(path):
    if any(p.is_symlink() for p in (path, *path.parents)):
        refuse('OFFICIAL_MACRO_EVIDENCE_SYMLINK')
    return path


def atomic_bytes(path, data, *, immutable=False):
    safe(path)
    if immutable and path.exists():
        if not path.is_file() or path.read_bytes() != data:
            refuse('OFFICIAL_MACRO_EVIDENCE_CHANGED')
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.parent/('.new-'+uuid4().hex)
    try:
        fd=os.open(temp,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
        with os.fdopen(fd,'wb') as stream:
            stream.write(data);stream.flush();os.fsync(stream.fileno())
        if immutable:
            try:
                os.link(temp,path)
            except FileExistsError:
                if not path.is_file() or path.read_bytes()!=data:
                    refuse('OFFICIAL_MACRO_EVIDENCE_CHANGED')
        else:
            os.replace(temp,path)
    except OSError as exc:
        raise OfficialMacroError('OFFICIAL_MACRO_EVIDENCE_WRITE_UNAVAILABLE') from exc
    finally:
        temp.unlink(missing_ok=True)


def json_bytes(record):
    data=(json.dumps(record,sort_keys=True,indent=2,allow_nan=False)+'\n').encode()
    if len(data)>65000:
        refuse('OFFICIAL_MACRO_EVIDENCE_OVERSIZED')
    return data


def archive_original(root,raw):
    if not 500<len(raw)<=MAX_HTML_BYTES:
        refuse('OFFICIAL_MACRO_PUBLICATION_EMPTY_OR_OVERSIZED')
    atomic_bytes(Path(root)/EVIDENCE_ROOT/(sha256(raw).hexdigest()+'.html'),raw,immutable=True)


def validate_rbi_record(record,now):
    try:
        fiscal=record['fiscal_year']
        if type(fiscal) is not int or not 2000<=fiscal<=2100:
            raise ValueError()
        _url(record['source_url'],RBI_HOSTS)
        if not isinstance(record['meeting_dates'],list):
            raise ValueError()
        dates=[date.fromisoformat(x) for x in record['meeting_dates']]
        seen=datetime.fromisoformat(record['observed_at'])
        if (not HASH.fullmatch(record.get('source_sha256','')) or
                seen.tzinfo is None or seen.utcoffset() is None or seen>now or
                dates!=sorted(set(dates)) or not 18<=len(dates)<=24 or
                dates[0]<date(fiscal,4,1) or dates[-1]>date(fiscal+1,3,31) or
                record['published_through']!=dates[-1].isoformat()):
            raise ValueError()
        groups=[]
        for day in dates:
            if not groups or groups[-1][-1].month!=day.month:
                groups.append([day])
            else:
                groups[-1].append(day)
        if ([g[0].month for g in groups]!=[4,6,8,10,12,2] or
                any(not 3<=len(g)<=5 or any((b-a).days!=1 for a,b in zip(g,g[1:]))
                    for g in groups)):
            raise ValueError()
    except (KeyError,TypeError,ValueError,IndexError):
        refuse('OFFICIAL_RBI_SCHEDULE_RECORD_INVALID')
    return {'fiscal_year':fiscal,'meeting_dates':[d.isoformat() for d in dates],
            'published_through':record['published_through']}


def schedule_fingerprint(record,now):
    return sha256(json.dumps(validate_rbi_record(record,now),sort_keys=True).encode()).hexdigest()


def review_path(root,fiscal):
    return safe(Path(root)/REVIEW_ROOT/('pending-rbi-'+str(fiscal)+'.json'))


def pending_review(root,fiscal,now):
    path=review_path(root,fiscal)
    if not path.exists():
        return None
    try:
        if not path.is_file() or not 1<=path.stat().st_size<=65000:
            raise ValueError()
        value=json.loads(path.read_bytes())
        at=datetime.fromisoformat(value['detected_at'])
        if (value.get('schema')!=1 or value.get('mode')!='PAPER_ONLY' or
                value.get('kind')!='RBI_MEETING_DATE_CHANGE_REVIEW' or
                value.get('fiscal_year')!=fiscal or
                at.tzinfo is None or at.utcoffset() is None or at>now or
                value['candidate'].get('fiscal_year')!=fiscal or
                schedule_fingerprint(value['candidate'],now)!=value['candidate_fingerprint']):
            raise ValueError()
        return value
    except (OSError,ValueError,TypeError,KeyError,UnicodeError) as exc:
        raise OfficialMacroError('RBI_OFFICIAL_MACRO_REVIEW_UNVERIFIABLE') from exc


def archive_revision(root,prior,candidate,now,*,reviewed=False):
    record={'schema':1,'mode':'PAPER_ONLY','captured_at':now.isoformat(),
            'previous_cache':prior,'candidate':candidate,'reviewed_date_change':reviewed}
    data=json_bytes(record)
    atomic_bytes(Path(root)/EVIDENCE_ROOT/('revision-'+sha256(data).hexdigest()+'.json'),
                 data,immutable=True)