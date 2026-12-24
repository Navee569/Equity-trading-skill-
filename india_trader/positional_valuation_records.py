"""Reviewed original valuation records for the four unresolved capital events.

The registry is application review metadata, NOT a provider response format.
Original provider/exchange bytes and their documented interpretation must be
reviewed before adding a registration. A runtime JSON flag cannot authorize a
factor. No qualifying record for these four events has yet been obtained.
"""
from copy import deepcopy
from datetime import date, datetime
from fractions import Fraction
import hashlib
import json
import re
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import urlsplit
import urllib.request
import urllib.error

from .core import IST
from .positional_nse_circuits import _write_once

ROOT = Path('trader/state/overnight/valuation-record-evidence')
MAX_BYTES = 4_000_000
EVENTS = {
    ('NATCOPHARM.NS', 'INE987B01026', '2026-10-01'): ('RIGHTS', 'FULLY_PAID_RIGHTS'),
    ('OLAELEC.NS', 'INE0LXG01040', '2026-10-13'): ('RIGHTS', 'PARTLY_PAID_RIGHTS'),
    ('HEGAM.NS', 'INE545A01024', '2026-09-07'): ('DEMERGER', 'CONTINUING_PARENT_DEMERGER'),
    ('VEDL.NS', 'INE205A01025', '2026-04-30'): ('DEMERGER', 'CONTINUING_PARENT_DEMERGER'),
}
# Issuer/NSE terms already obtained, not inferred adjustment factors. The
# certificate must agree with these historical terms for the exact event.
# NATCO: NSE-hosted basis of allotment, 29 October 2026.
# OLA: NSE-hosted board terms, 7 October 2026, and CML77272.
RIGHTS_TERMS = {
    'NATCOPHARM.NS': (2, 21, Decimal('750'), Decimal('750'), Decimal('0')),
    'OLAELEC.NS': (2, 25, Decimal('27'), Decimal('16.20'), Decimal('10.80')),
}
# Deliberately empty. Event summaries, the inferred NATCO rounding rule, SPOS
# schedules, tax allocations and raw OHLCV are not valuation certificates.
# Each future entry requires the exact original source hashes and an explicit
# event-specific price method. This is not populated from an editable audit.
REVIEWED_RECORDS = ()


class ValuationRecordError(ValueError):
    pass


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True,
                                    allow_nan=False).encode()).hexdigest()


def revision():
    """Invalidate a cached failure when reviewed original records change."""
    return _digest(REVIEWED_RECORDS)


def _clock(now):
    if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
        raise ValuationRecordError('VALUATION_CAPTURE_CLOCK_UNVERIFIED')
    return now.astimezone(IST)


def _recipe(ticker, isin, event, now):
    target = EVENTS.get((ticker, isin, event.get('ex_date')))
    if target is None:
        raise ValuationRecordError('VALUATION_EVENT_NOT_SUPPORTED')
    kind, method = target
    if ('purpose' in event and (event.get('classification') != 'CAPITAL_PRICE_CHANGE' or
            ('rights' if kind == 'RIGHTS' else 'demerg') not in event['purpose'].casefold())) or (
            'kind' in event and event['kind'] != kind):
        raise ValuationRecordError('VALUATION_EVENT_KIND_DISAGREES')
    if any(not isinstance(r, dict) for r in REVIEWED_RECORDS):
        raise ValuationRecordError('VALUATION_REVIEW_REGISTRY_INVALID')
    matches = [r for r in REVIEWED_RECORDS if
               (r.get('ticker'), r.get('isin'), r.get('ex_date')) ==
               (ticker, isin, event['ex_date'])]
    if not matches:
        raise ValuationRecordError(kind + '_VERIFIED_PRICE_ADJUSTMENT_REQUIRED')
    if len(matches) != 1:
        raise ValuationRecordError('VALUATION_RECORD_AMBIGUOUS')
    record = deepcopy(matches[0])
    try:
        published = datetime.fromisoformat(record['published_at'])
        coverage = (date.fromisoformat(record['valid_for_first_session']),
                    date.fromisoformat(record['valid_through']))
        ratio = record['price_multiplier']
        if (not isinstance(ratio, dict) or set(ratio) != {'numerator', 'denominator'} or
                any(type(ratio[k]) is not int or not 1 <= ratio[k] <= 10**12
                    for k in ratio)):
            raise ValueError()
        price = Fraction(ratio['numerator'], ratio['denominator'])
        if (record['kind'] != kind or record['method'] != method or
                record['price_basis'] != 'CONTINUING_PARENT_PRICE_ONLY' or
                record['volume_basis'] != 'ORIGINAL_NSE_TRADED_QUANTITY' or
                record['method_applies_to'] != 'DAILY_OHLC_HISTORY' or
                record['precision_basis'] != 'PROVIDER_DOCUMENTED' or
                record['capital_change_scope'] != 'COMPLETE_EVENT_SCHEME' or
                record['rounding_rule'] not in (
                    'EXACT_FACTOR_NO_INTERMEDIATE_PRICE_ROUNDING',
                    'ROUND_PRICE_TO_CENTS_HALF_UP') or
                record['rounding_scope'] != 'FINAL_PRICE_AFTER_THIS_SINGLE_EVENT' or
                published.tzinfo is None or published.utcoffset() is None or
                published > _clock(now) or not 0 < price < 1 or
                not coverage[0] <= date.fromisoformat(event['ex_date']) <= coverage[1] or
                not isinstance(record['sources'], list) or
                not 1 <= len(record['sources']) <= 4):
            raise ValueError()
    except (KeyError, TypeError, ValueError, OverflowError):
        raise ValuationRecordError('VALUATION_REVIEWED_METHOD_INVALID') from None
    if kind == 'RIGHTS':
        try:
            terms = record['rights_terms']
            new, existing = terms['new_shares'], terms['existing_shares']
            total, application, later = (Decimal(str(terms[k])) for k in
                ('issue_price_inr', 'application_inr', 'later_calls_inr'))
            if (type(new) is not int or type(existing) is not int or
                    not 1 <= new <= 1000000 or not 1 <= existing <= 1000000 or
                    not all(x.is_finite() for x in (total, application, later)) or
                    not 0 < application <= total <= Decimal('10000000') or
                    later < 0 or application + later != total or
                    (new, existing, total, application, later) != RIGHTS_TERMS[ticker] or
                    (method == 'FULLY_PAID_RIGHTS' and later != 0) or
                    (method == 'PARTLY_PAID_RIGHTS' and later <= 0)):
                raise ValueError()
            if 'purpose' in event:
                match = re.search(r'\brights\s+(\d+)\s*:\s*(\d+)', event['purpose'], re.I)
                if not match or Fraction(int(match[1]), int(match[2])) != Fraction(new, existing):
                    raise ValueError()
        except (KeyError, TypeError, ValueError, InvalidOperation, ZeroDivisionError):
            raise ValuationRecordError('VALUATION_RIGHTS_TERMS_UNVERIFIED') from None
    return record, price


def _source(root, source, *, fetch, now, opener=None):
    try:
        if not isinstance(source, dict) or not isinstance(source.get('url'), str):
            raise ValueError()
        url = source['url']
        parts = urlsplit(url)
        digest = source['sha256']
        media = source['media_type']
        if (parts.scheme != 'https' or parts.username or parts.password or
                parts.port is not None or parts.query or parts.fragment or
                parts.hostname not in ('nsearchives.nseindia.com', 'nsearchives.nseindia.in',
                                       'api.upstox.com', 'upstox.com', 'assets.upstox.com') or
                '\\' in url or any(p in ('.', '..') for p in parts.path.split('/')) or
                media not in ('application/pdf', 'application/json', 'text/csv') or
                not isinstance(digest, str) or len(digest) != 64 or
                any(c not in '0123456789abcdef' for c in digest)):
            raise ValueError()
    except (KeyError, TypeError, ValueError):
        raise ValuationRecordError('VALUATION_SOURCE_ORIGIN_INVALID') from None
    if (parts.hostname == 'api.upstox.com' and
            not parts.path.startswith('/v2/fundamentals/')):
        raise ValuationRecordError('VALUATION_PROVIDER_ROUTE_UNVERIFIED')
    path = Path(root) / ROOT / (digest + '.original')
    if any(p.is_symlink() for p in (path, *path.parents)):
        raise ValuationRecordError('VALUATION_SOURCE_SYMLINK')
    if path.exists():
        if not path.is_file() or not 12 <= path.stat().st_size <= MAX_BYTES:
            raise ValuationRecordError('VALUATION_SOURCE_SIZE_INVALID')
        raw = path.read_bytes()
    elif fetch:
        headers = {'User-Agent': 'Mozilla/5.0', 'Accept': media}
        if parts.hostname == 'api.upstox.com':
            if opener is not None:
                raise ValuationRecordError('VALUATION_CREDENTIALED_TRANSPORT_UNVERIFIED')
            # Credentials are never sent to redirects, websites or arbitrary
            # paths. Only an explicitly reviewed fundamentals data route.
            from .provider_credentials import get_credential
            token = get_credential('UPSTOX_ANALYTICS_TOKEN', root=root, now=now)
            if not token:
                raise ValuationRecordError('READ_ONLY_UPSTOX_CREDENTIAL_REQUIRED')
            headers['Authorization'] = 'Bearer ' + token
        request = urllib.request.Request(url, headers=headers)
        # Refuse redirects before credentials can leave their reviewed origin.
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, response_headers, newurl):
                return None
        connect = opener or urllib.request.build_opener(NoRedirect()).open
        try:
            with connect(request, timeout=18) as reply:
                if reply.geturl() != url:
                    raise ValuationRecordError('VALUATION_SOURCE_REDIRECT_REFUSED')
                raw = reply.read(MAX_BYTES + 1)
        except urllib.error.HTTPError as exc:
            if exc.code in (301, 302, 303, 307, 308):
                raise ValuationRecordError('VALUATION_SOURCE_REDIRECT_REFUSED') from None
            if parts.hostname == 'api.upstox.com' and exc.code in (401, 403):
                raise ValuationRecordError('VALUATION_PROVIDER_ACCESS_DENIED') from None
            raise ValuationRecordError('VALUATION_ORIGINAL_SOURCE_UNAVAILABLE') from None
        except (OSError, TimeoutError):
            raise ValuationRecordError('VALUATION_ORIGINAL_SOURCE_UNAVAILABLE') from None
    else:
        raise ValuationRecordError('VALUATION_ORIGINAL_SOURCE_REQUIRED')
    if not 12 <= len(raw) <= MAX_BYTES or hashlib.sha256(raw).hexdigest() != digest:
        raise ValuationRecordError('VALUATION_SOURCE_HASH_MISMATCH')
    if media == 'application/pdf' and not raw.startswith(b'%PDF-'):
        raise ValuationRecordError('VALUATION_ORIGINAL_SOURCE_FORMAT_INVALID')
    if media == 'application/json':
        try:
            data = json.loads(raw)
            if not isinstance(data, (dict, list)):
                raise ValueError()
        except (ValueError, UnicodeError):
            raise ValuationRecordError('VALUATION_ORIGINAL_SOURCE_FORMAT_INVALID') from None
    if fetch and not path.exists():
        _write_once(path, raw)


def resolve(root, ticker, isin, event, first, as_of, *, now, opener=None):
    """Return a price-only recipe only from a reviewed original valuation."""
    now = _clock(now)
    record, price = _recipe(ticker, isin, event, now)
    if (not date.fromisoformat(record['valid_for_first_session']) <= first or
            not as_of <= date.fromisoformat(record['valid_through'])):
        raise ValuationRecordError('VALUATION_HISTORY_WINDOW_UNVERIFIED')
    for source in record['sources']:
        _source(root, source, fetch=True, now=now, opener=opener)
    return {'ex_date': event['ex_date'], 'kind': record['kind'],
        # Existing factors use inverse price multipliers. Rights/demergers
        # explicitly retain actual reported volumes instead of splitting them.
        'numerator': price.denominator, 'denominator': price.numerator,
        'volume_numerator': 1, 'volume_denominator': 1,
        'valuation_record': {'kind': 'REVIEWED_ORIGINAL_VALUATION_RECORD',
                             'review_sha256': _digest(record), 'record': record}}


def validate(root, ticker, isin, factor, first, as_of, *, now):
    """Revalidate source bytes, method, scope and multipliers on every load."""
    now = _clock(now)
    record, price = _recipe(ticker, isin, factor, now)
    expected = {'kind': 'REVIEWED_ORIGINAL_VALUATION_RECORD',
                'review_sha256': _digest(record), 'record': record}
    if (factor.get('valuation_record') != expected or
            type(factor.get('numerator')) is not int or
            type(factor.get('denominator')) is not int or
            (factor['numerator'], factor['denominator']) !=
            (price.denominator, price.numerator) or
            type(factor.get('volume_numerator')) is not int or
            type(factor.get('volume_denominator')) is not int or
            factor.get('volume_numerator') != 1 or factor.get('volume_denominator') != 1 or
            not date.fromisoformat(record['valid_for_first_session']) <= first or
            not as_of <= date.fromisoformat(record['valid_through'])):
        raise ValuationRecordError('VALUATION_FACTOR_PROOF_DISAGREES')
    for source in record['sources']:
        _source(root, source, fetch=False, now=now)
    return record