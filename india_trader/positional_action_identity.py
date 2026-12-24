"""Explicit, source-pinned NSE ISIN transitions for action evidence only.

These facts do not rewrite universe membership, ledgers or order identities.
A matching ticker alone never authorizes joining different securities.
"""
from copy import deepcopy
from datetime import date
import hashlib
from pathlib import Path

from .positional_nse_circuits import _fetch, _write_once
from .positional_nse_security_history import parse

ROOT = Path('trader/state/overnight/action-identity-evidence')
# Reviewed primary circular, corroborated by exact dated NSE security files.
# New transitions require their own retained original evidence and review.
TRANSITIONS = ({
    'ticker': 'BOSCHLTD.NS', 'old_isin': 'INE323A01026',
    'new_isin': 'INE323A01034', 'effective_date': '2026-12-23',
    'sources': [
        {'file': 'CML78084.pdf',
         'source_url': 'https://nsearchives.nseindia.com/content/circulars/CML78084.pdf',
         'sha256': '9a82b5c310f4f11970e6b39feb2a6c8cbdf2aac0298442919886ed40f70d2971'},
        {'file': 'security-2026-12-21.csv.gz',
         'source_url': 'https://nsearchives.nseindia.com/content/cm/NSE_CM_security_21122026.csv.gz',
         'sha256': 'ce328e55b7d562a83a3ecc1b0315b462228e5010caba58d1556eff691c360a59'},
        {'file': 'security-2026-12-23.csv.gz',
         'source_url': 'https://nsearchives.nseindia.com/content/cm/NSE_CM_security_23122026.csv.gz',
         'sha256': 'eee557667c5ae90fd0e98eb411f719ebb04e840fd146ad576c29e82beb6542e6'},
    ],
},)


class ActionIdentityError(ValueError):
    pass


def _safe(path):
    if any(p.is_symlink() for p in (path, *path.parents)):
        raise ActionIdentityError('ACTION_IDENTITY_SOURCE_SYMLINK')
    return path


def _read(root, source, *, fetch=False, opener=None):
    path = _safe(Path(root) / ROOT / source['file'])
    if path.exists():
        if not path.is_file() or not 1 <= path.stat().st_size <= 4_000_000:
            raise ActionIdentityError('ACTION_IDENTITY_SOURCE_SIZE_INVALID')
        raw = path.read_bytes()
    elif fetch:
        raw = _fetch(source['source_url'], opener=opener)
    else:
        raise ActionIdentityError('ACTION_IDENTITY_ORIGINAL_SOURCE_REQUIRED')
    if (not 1 <= len(raw) <= 4_000_000 or
            hashlib.sha256(raw).hexdigest() != source['sha256']):
        raise ActionIdentityError('ACTION_IDENTITY_SOURCE_HASH_MISMATCH')
    if fetch and not path.exists():
        _write_once(path, raw)
    return raw


def _verify_sources(root, entry, *, fetch=False, opener=None):
    blobs = [_read(root, source, fetch=fetch, opener=opener)
             for source in entry['sources']]
    if not blobs[0].startswith(b'%PDF-'):
        raise ActionIdentityError('ACTION_IDENTITY_CIRCULAR_INVALID')
    symbol = entry['ticker'][:-3]
    before, after = (parse(raw) for raw in blobs[1:])
    for identities, required in ((before, entry['old_isin']),
                                 (after, entry['new_isin'])):
        candidates = {isin for isin, pairs in identities.items()
                      if (symbol, 'EQ') in pairs}
        if candidates != {required}:
            raise ActionIdentityError('ACTION_IDENTITY_DATED_MASTER_DISAGREES')


def resolve(root, ticker, isin, as_of, nse, *, opener=None):
    """Resolve only reviewed transitions with original sources and split event."""
    entries = [e for e in TRANSITIONS if e['ticker'] == ticker and
               e['old_isin'] == isin and
               date.fromisoformat(e['effective_date']) <= as_of]
    if not entries:
        return isin, {}
    if len(entries) != 1:
        raise ActionIdentityError('ACTION_IDENTITY_TRANSITION_AMBIGUOUS')
    entry = entries[0]
    events = nse.get('stocks', {}).get(ticker, [])
    if not any(e.get('ex_date') == entry['effective_date'] and
               e.get('classification') == 'CAPITAL_PRICE_CHANGE' and
               'face value split' in e.get('purpose', '').casefold()
               for e in events):
        raise ActionIdentityError('ACTION_IDENTITY_MATCHING_NSE_EVENT_REQUIRED')
    _verify_sources(root, entry, fetch=True, opener=opener)
    return entry['new_isin'], {'upstox_isin': entry['new_isin'],
        'isin_transition': {'kind': 'NSE_REVIEWED_SPLIT_ISIN_TRANSITION', **deepcopy(entry)}}


def validate(root, proof, ticker, isin, as_of):
    """Revalidate original bytes whenever a recovered proof is consumed."""
    actual = proof.get('upstox_isin', isin)
    transition = proof.get('isin_transition')
    if actual == isin and transition is None:
        return
    expected = [e for e in TRANSITIONS if e['ticker'] == ticker and
                e['old_isin'] == isin and e['new_isin'] == actual and
                date.fromisoformat(e['effective_date']) <= as_of]
    if (len(expected) != 1 or transition != {
            'kind': 'NSE_REVIEWED_SPLIT_ISIN_TRANSITION', **expected[0]}):
        raise ActionIdentityError('ACTION_IDENTITY_PROOF_UNVERIFIED')
    _verify_sources(root, expected[0])