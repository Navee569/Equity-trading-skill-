"""Append-only recovery of missing broker sectors; original dated audits stay intact.

Recovery is available only after its real capture time. It cannot alter circuit,
corporate-action, surveillance or trading policy fields in the original record.
"""
from __future__ import annotations
from .positional_eligibility import audit_path, recovery_folder
from datetime import date, datetime, time
import hashlib
import json
import os
from pathlib import Path
import re
import time as clock
from uuid import uuid4

from .core import IST
from .positional_upstox_sectors import _profile, SectorUnavailable, API

DEST = Path('trader/state/overnight/eligibility/sector-recovery')
MAX_BYTES = 20_000
FLAGS = ('adjusted_prices_verified', 'surveillance_verified', 'circuit_history_verified')

class RecoveryError(ValueError):
    pass


def _missing(row):
    return not isinstance(row.get('sector'), str) or len(row['sector'].strip()) < 2


def quality(items):
    return {
        'sector_missing': sum(_missing(row) for row in items.values()),
        'circuit_history_unverified': sum(row.get('circuit_history_verified') is not True for row in items.values()),
        'raw_price_adjustment_unverified': sum(row.get('adjusted_prices_verified') is not True for row in items.values()),
        'surveillance_unverified': sum(row.get('surveillance_verified') is not True for row in items.values()),
        'corporate_action_feed_missing': sum(row.get('corporate_action_evidence_missing') is True for row in items.values()),
        'price_event_or_adjustment_review_required': sum(row.get('adjusted_prices_verified') is not True and row.get('unadjusted_price_history_has_actions') is True for row in items.values()),
        'fully_verified_for_raw_screening': sum(not _missing(row) and all(row.get(k) is True for k in FLAGS) for row in items.values()),
        'scope': 'SOURCE_FIELDS_ONLY_NOT_A_BUY_SIGNAL',
    }


def _path(root, as_of, ticker, record=None):
    if not re.fullmatch(r'[A-Z0-9_.&-]+[.]NS', ticker):
        raise RecoveryError('SECTOR_RECOVERY_INVALID_TICKER')
    path = recovery_folder(root, DEST, as_of, record) / (ticker + '.json')
    if any(p.is_symlink() for p in (path, *path.parents)):
        raise RecoveryError('SECTOR_RECOVERY_SYMLINK_UNSAFE')
    return path


def revision(root, as_of):
    """Detect a new immutable recovery so premarket research can refresh."""
    folder = recovery_folder(root, DEST, as_of)
    if any(p.is_symlink() for p in (folder, *folder.parents)):
        raise RecoveryError('SECTOR_RECOVERY_SYMLINK_UNSAFE')
    digest = hashlib.sha256()
    base = audit_path(root, as_of)
    if base.is_file():
        digest.update(base.read_bytes())
    for version in sorted((Path(root)/'trader/state/overnight/eligibility/membership').glob('*/'+as_of.isoformat()+'.json')):
        if version.is_symlink() or version.stat().st_size > 2_000_000:
            raise RecoveryError('SECTOR_RECOVERY_SOURCE_INVALID')
        digest.update(version.read_bytes())
    paths = sorted(folder.rglob('*.NS.json'))
    if len(paths) > 5000:
        raise RecoveryError('SECTOR_RECOVERY_MEMBERSHIP_OVERSIZED')
    for path in paths:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_BYTES:
            raise RecoveryError('SECTOR_RECOVERY_SOURCE_INVALID')
        digest.update(str(path.relative_to(folder)).encode()); digest.update(path.read_bytes())
    from .positional_evidence_recovery import revision as source_revision
    extra = source_revision(root, as_of)
    if extra is not None:
        digest.update(extra.encode())
    return digest.hexdigest()


def _validate(doc, *, ticker, row, record, digest):
    fields = {'schema', 'as_of', 'ticker', 'isin', 'base_audit_sha256', 'sector',
              'provider', 'source_url', 'response_sha256', 'captured_at',
              'paper_only', 'orders_possible', 'historically_point_in_time_verified'}
    if not isinstance(doc, dict) or set(doc) != fields:
        raise RecoveryError('SECTOR_RECOVERY_SCHEMA_INVALID')
    isin = row.get('source_instrument_isin')
    sector = doc.get('sector')
    if (doc['schema'] != 1 or doc['as_of'] != record['as_of'] or
            doc['ticker'] != ticker or doc['isin'] != isin or
            not isinstance(isin, str) or not re.fullmatch(r'IN[A-Z0-9]{10}', isin) or
            doc['base_audit_sha256'] != digest or
            doc['provider'] != 'UPSTOX_PROFILE' or
            doc['source_url'] != API + isin + '/profile' or
            not isinstance(sector, str) or not 2 <= len(sector) <= 100 or
            sector != sector.strip() or any(ord(c) < 32 for c in sector) or
            not isinstance(doc['response_sha256'], str) or
            not re.fullmatch(r'[0-9a-f]{64}', doc['response_sha256']) or
            doc['paper_only'] is not True or doc['orders_possible'] is not False or
            doc['historically_point_in_time_verified'] is not False):
        raise RecoveryError('SECTOR_RECOVERY_PROVENANCE_INVALID')
    try:
        captured = datetime.fromisoformat(doc['captured_at'])
        original = datetime.fromisoformat(record['captured_at'])
        if (captured.tzinfo is None or captured.utcoffset() is None or
                captured < original or
                captured < datetime.combine(date.fromisoformat(record['as_of']), time(17), IST)):
            raise ValueError()
    except (TypeError, ValueError):
        raise RecoveryError('SECTOR_RECOVERY_CAPTURE_TIME_INVALID') from None
    return captured


def apply(root, record, raw, *, now):
    digest = hashlib.sha256(raw).hexdigest()
    items = {ticker: dict(row) for ticker, row in record['stocks'].items()}
    day = date.fromisoformat(record['as_of'])
    for ticker, row in items.items():
        if not _missing(row):
            continue
        path = _path(root, day, ticker, record)
        if not path.exists():
            continue
        if not path.is_file() or path.stat().st_size > MAX_BYTES:
            raise RecoveryError('SECTOR_RECOVERY_SOURCE_INVALID')
        try:
            doc = json.loads(path.read_bytes())
        except (OSError, ValueError, TypeError):
            raise RecoveryError('SECTOR_RECOVERY_SOURCE_UNREADABLE') from None
        captured = _validate(doc, ticker=ticker, row=row, record=record, digest=digest)
        if captured > now:
            continue  # Historical replay cannot see a later recovery.
        row.update(sector=doc['sector'], sector_taxonomy='UPSTOX_COMPANY_PROFILE_SECTOR',
                   sector_profile_sha256=doc['response_sha256'],
                   sector_recovered_at=doc['captured_at'],
                   sector_evidence_source_url=doc['source_url'])
    return items


def _publish(path, doc):
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = (json.dumps(doc, sort_keys=True, allow_nan=False)+'\n').encode()
    if len(raw) > MAX_BYTES:
        raise RecoveryError('SECTOR_RECOVERY_OVERSIZED')
    temp = path.with_name(path.name+'.'+uuid4().hex+'.tmp')
    try:
        with temp.open('xb') as stream:
            stream.write(raw); stream.flush(); os.fsync(stream.fileno())
        try:
            os.link(temp, path)
        except FileExistsError:
            pass  # The winner is validated by the normal loader below.
    finally:
        temp.unlink(missing_ok=True)


def recover(root, as_of, members, *, token, now, opener=None, limit=50):
    from .positional_eligibility import load
    if type(limit) is not int or not 1 <= limit <= 50:
        raise RecoveryError('SECTOR_RECOVERY_BATCH_LIMIT_INVALID')
    items = load(root, as_of, members, now=now)
    path = audit_path(root, as_of, members)
    original = path.read_bytes(); record = json.loads(original)
    needed = sorted(t for t, row in items.items() if _missing(row))
    failures, recovered = {}, []
    if needed and not token:
        raise RecoveryError('SECTOR_RECOVERY_READ_ONLY_CREDENTIAL_REQUIRED')
    for ticker in needed[:limit]:
        row = record['stocks'][ticker]
        try:
            profile = _profile(row['source_instrument_isin'], token, opener=opener)
            captured = max(now, datetime.now(IST)) if opener is None else now
            doc = {'schema': 1, 'as_of': as_of.isoformat(), 'ticker': ticker,
                   'isin': row['source_instrument_isin'],
                   'base_audit_sha256': hashlib.sha256(original).hexdigest(),
                   'sector': profile['sector'], 'provider': 'UPSTOX_PROFILE',
                   'source_url': API+row['source_instrument_isin']+'/profile',
                   'response_sha256': profile['response_sha256'],
                   'captured_at': captured.isoformat(), 'paper_only': True,
                   'orders_possible': False, 'historically_point_in_time_verified': False}
            _validate(doc, ticker=ticker, row=row, record=record,
                      digest=hashlib.sha256(original).hexdigest())
            _publish(_path(root, as_of, ticker, record), doc)
            recovered.append(ticker)
        except (SectorUnavailable, RecoveryError, OSError, ValueError, KeyError) as exc:
            cause = exc.__cause__
            http = getattr(cause, 'code', None)
            failures[ticker] = {'reason': str(exc) if isinstance(exc, (SectorUnavailable, RecoveryError)) else type(exc).__name__,
                                'http_status': http}
            if http in (401, 403, 429):
                break  # Do not hammer authentication or throttled endpoints.
        finally:
            clock.sleep(.3)
    if path.read_bytes() != original:
        raise RecoveryError('SECTOR_RECOVERY_BASE_CHANGED_DURING_ATTEMPT')
    # Actual network calls advance the clock; expose each recovery only from its capture.
    checked_at = max(now, datetime.now(IST)) if opener is None else now
    final = load(root, as_of, members, now=checked_at)
    pending = sum(_missing(row) for row in final.values())
    return {'status': 'SECTORS_RECOVERED' if not pending else 'SECTOR_RECOVERY_PENDING',
            'as_of': as_of.isoformat(), 'recovered': recovered,
            'pending': pending, 'failures': failures, 'quality': quality(final),
            'base_audit_sha256': hashlib.sha256(original).hexdigest(),
            'original_audit_preserved': True, 'paper_only': True, 'orders_possible': False}
