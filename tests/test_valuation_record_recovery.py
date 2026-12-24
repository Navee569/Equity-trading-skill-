"""Deferred unit cases only. Fixtures are NOT genuine provider evidence."""
from copy import deepcopy
from datetime import date, datetime, timedelta
import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from india_trader.core import IST
from india_trader import positional_valuation_records as vr
from india_trader.positional_evidence_recovery import adjusted_bars, _validate_valuation_factors

TICKER = 'NATCOPHARM.NS'
ISIN = 'INE987B01026'
FIRST = date(2026, 9, 29)
LAST = date(2026, 10, 1)
NOW = datetime(2026, 12, 24, 12, tzinfo=IST)
# Explicit synthetic fixture; no production registry entry uses this content.
BLOB = b'%PDF-1.4 UNIT_TEST_ONLY_NOT_PROVIDER_EVIDENCE\n'


def registration():
    return {'ticker': TICKER, 'isin': ISIN, 'ex_date': str(LAST),
        'kind': 'RIGHTS', 'method': 'FULLY_PAID_RIGHTS',
        'price_basis': 'CONTINUING_PARENT_PRICE_ONLY',
        'volume_basis': 'ORIGINAL_NSE_TRADED_QUANTITY',
        'method_applies_to': 'DAILY_OHLC_HISTORY',
        'precision_basis': 'PROVIDER_DOCUMENTED',
        'capital_change_scope': 'COMPLETE_EVENT_SCHEME',
        'rounding_rule': 'EXACT_FACTOR_NO_INTERMEDIATE_PRICE_ROUNDING',
        'rounding_scope': 'FINAL_PRICE_AFTER_THIS_SINGLE_EVENT',
        'published_at': '2026-10-01T18:00:00+05:30',
        'valid_for_first_session': str(FIRST), 'valid_through': str(LAST),
        'price_multiplier': {'numerator': 9, 'denominator': 10},
        'rights_terms': {'new_shares': 2, 'existing_shares': 21,
            'issue_price_inr': '750', 'application_inr': '750', 'later_calls_inr': '0'},
        'sources': [{'url': 'https://nsearchives.nseindia.com/content/circulars/UNIT_TEST_ONLY.pdf',
            'sha256': hashlib.sha256(BLOB).hexdigest(), 'media_type': 'application/pdf'}]}


def event():
    return {'ex_date': str(LAST), 'purpose': 'Rights 2:21 @ Premium Rs 748/-',
            'classification': 'CAPITAL_PRICE_CHANGE'}


def original(root, record):
    path = Path(root)/vr.ROOT/(record['sources'][0]['sha256']+'.original')
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(BLOB)
    return path


def reports():
    return [{'as_of': d, 'stocks': {TICKER: {'bar': {'date': d,
        'open': 150, 'high': 200, 'low': 100, 'close': 160, 'volume': 1000}}}}
        for d in ('2026-09-29', '2026-09-30', '2026-10-01')]


def provider(ratio='2:21'):
    return {'status': 'success', 'data': [{'name': 'Rights Issue',
        'expiry_date': str(LAST), 'ratio': ratio, 'amount': 0,
        'event_details': []}]}


class ValuationRecordRecoveryTests(unittest.TestCase):
    def test_production_review_registry_contains_no_fabricated_certificates(self):
        self.assertEqual(vr.REVIEWED_RECORDS, ())

    def test_all_four_unregistered_events_remain_blocked(self):
        with TemporaryDirectory() as root:
            for (ticker, isin, day), (kind, _) in vr.EVENTS.items():
                with self.subTest(ticker=ticker), self.assertRaisesRegex(
                        ValueError, kind+'_VERIFIED_PRICE_ADJUSTMENT_REQUIRED'):
                    vr.resolve(root, ticker, isin, {'ex_date': day,
                        'purpose': 'Rights 2:21' if kind == 'RIGHTS' else 'Demerger',
                        'classification': 'CAPITAL_PRICE_CHANGE'},
                        date(2025,12,5), date(2026,12,23), now=NOW)

    def test_runtime_json_cannot_self_authorize_a_factor(self):
        with TemporaryDirectory() as root:
            path=Path(root)/vr.ROOT/'reviewed.json'
            path.parent.mkdir(parents=True)
            path.write_text('{"reviewed":true,"adjusted_prices_verified":true}')
            with self.assertRaisesRegex(ValueError, 'VERIFIED_PRICE_ADJUSTMENT_REQUIRED'):
                vr.resolve(root,TICKER,ISIN,event(),FIRST,LAST,now=NOW)

    def test_reviewed_original_price_recipe_keeps_real_volumes(self):
        record=registration()
        with TemporaryDirectory() as root, patch.object(vr,'REVIEWED_RECORDS',(record,)):
            original(root,record)
            raw=reports(); before=deepcopy(raw)
            bars,factors=adjusted_bars(TICKER,raw,{'stocks':{TICKER:[event()]}},
                provider(),FIRST,LAST,isin=ISIN,root=root,now=NOW)
            self.assertEqual(raw,before)
            self.assertEqual(bars[0]['close'],144)
            self.assertEqual(bars[0]['volume'],1000)
            self.assertEqual(bars[-1]['close'],160)
            self.assertEqual(factors[0]['volume_numerator'],1)

    def test_partly_paid_and_demergers_require_their_own_reviewed_methods(self):
        for (ticker,isin,day),(kind,method) in vr.EVENTS.items():
            record=registration()
            record.update(ticker=ticker,isin=isin,ex_date=day,kind=kind,method=method,
                valid_for_first_session='2025-12-05',valid_through='2026-12-23')
            if method=='PARTLY_PAID_RIGHTS':
                record['rights_terms']={'new_shares':2,'existing_shares':25,
                    'issue_price_inr':'27','application_inr':'16.20','later_calls_inr':'10.80'}
            e={'ex_date':day,'purpose':('Rights 2:25' if method=='PARTLY_PAID_RIGHTS'
                else 'Rights 2:21' if kind=='RIGHTS' else 'Demerger'),
                'classification':'CAPITAL_PRICE_CHANGE'}
            with self.subTest(ticker=ticker), TemporaryDirectory() as root, patch.object(vr,'REVIEWED_RECORDS',(record,)):
                original(root,record)
                factor=vr.resolve(root,ticker,isin,e,date(2025,12,5),date(2026,12,23),now=NOW)
                vr.validate(root,ticker,isin,factor,date(2025,12,5),date(2026,12,23),now=NOW)
                self.assertEqual(factor['volume_numerator'],1)

    def test_wrong_provider_entitlement_and_reciprocal_ratio_are_rejected(self):
        record=registration()
        for ratio in ('2:25','21:2',None):
            with self.subTest(ratio=ratio), TemporaryDirectory() as root, patch.object(vr,'REVIEWED_RECORDS',(record,)):
                original(root,record)
                with self.assertRaisesRegex(ValueError,'ENTITLEMENT_DISAGREES'):
                    adjusted_bars(TICKER,reports(),{'stocks':{TICKER:[event()]}},
                        provider(ratio),FIRST,LAST,isin=ISIN,root=root,now=NOW)

    def test_original_hash_is_checked_again_on_every_consume(self):
        record=registration()
        with TemporaryDirectory() as root, patch.object(vr,'REVIEWED_RECORDS',(record,)):
            path=original(root,record)
            factor=vr.resolve(root,TICKER,ISIN,event(),FIRST,LAST,now=NOW)
            path.write_bytes(BLOB+b'tampered')
            with self.assertRaisesRegex(ValueError,'HASH_MISMATCH'):
                vr.validate(root,TICKER,ISIN,factor,FIRST,LAST,now=NOW)

    def test_missing_original_is_not_accepted_on_restart(self):
        record=registration()
        with TemporaryDirectory() as root, patch.object(vr,'REVIEWED_RECORDS',(record,)):
            path=original(root,record)
            factor=vr.resolve(root,TICKER,ISIN,event(),FIRST,LAST,now=NOW)
            path.unlink()
            with self.assertRaisesRegex(ValueError,'ORIGINAL_SOURCE_REQUIRED'):
                vr.validate(root,TICKER,ISIN,factor,FIRST,LAST,now=NOW)

    def test_modified_price_or_volume_factor_is_rejected(self):
        record=registration()
        with TemporaryDirectory() as root, patch.object(vr,'REVIEWED_RECORDS',(record,)):
            original(root,record)
            factor=vr.resolve(root,TICKER,ISIN,event(),FIRST,LAST,now=NOW)
            for key,value in [('numerator',11),('volume_numerator',2),('volume_denominator',True)]:
                altered={**factor,key:value}
                with self.subTest(key=key), self.assertRaisesRegex(ValueError,'PROOF_DISAGREES'):
                    vr.validate(root,TICKER,ISIN,altered,FIRST,LAST,now=NOW)

    def test_factor_cannot_be_relabelled_as_split(self):
        record=registration()
        with TemporaryDirectory() as root, patch.object(vr,'REVIEWED_RECORDS',(record,)):
            original(root,record)
            factor=vr.resolve(root,TICKER,ISIN,event(),FIRST,LAST,now=NOW)
            factor['kind']='SPLIT'
            with self.assertRaisesRegex(ValueError,'MISSING_OR_EXTRA'):
                _validate_valuation_factors(root,TICKER,ISIN,[factor],FIRST,LAST,NOW)

    def test_compound_valuation_scheme_cannot_be_double_counted(self):
        record=registration()
        with TemporaryDirectory() as root, patch.object(vr,'REVIEWED_RECORDS',(record,)):
            original(root,record)
            bonus={**event(),'purpose':'Bonus 1:1'}
            with self.assertRaisesRegex(ValueError,'COMPOUND_EVENT_SCOPE_UNVERIFIED'):
                adjusted_bars(TICKER,reports(),{'stocks':{TICKER:[event(),bonus]}},
                    provider(),FIRST,LAST,isin=ISIN,root=root,now=NOW)

    def test_wrong_window_future_publication_and_schedule_only_record_fail(self):
        for change in ({'valid_for_first_session':'2026-09-30'},
                {'published_at':(NOW+timedelta(days=1)).isoformat()},
                {'method_applies_to':'SPOS_SCHEDULE_ONLY'},
                {'precision_basis':'INFERRED_FROM_ROUNDED_HIGH'},
                {'capital_change_scope':'DEMERGER_ONLY_OMITS_AMALGAMATION'}):
            record={**registration(),**change}
            with self.subTest(change=change), TemporaryDirectory() as root, patch.object(vr,'REVIEWED_RECORDS',(record,)):
                original(root,record)
                with self.assertRaises(ValueError):
                    vr.resolve(root,TICKER,ISIN,event(),FIRST,LAST,now=NOW)

    def test_partly_paid_terms_cannot_ignore_unpaid_call(self):
        record=registration()
        record.update(ticker='OLAELEC.NS',isin='INE0LXG01040',ex_date='2026-10-13',
            method='PARTLY_PAID_RIGHTS',valid_through='2026-10-13')
        record['rights_terms']={'new_shares':2,'existing_shares':25,
            'issue_price_inr':'27','application_inr':'16.20','later_calls_inr':'0'}
        with TemporaryDirectory() as root, patch.object(vr,'REVIEWED_RECORDS',(record,)):
            original(root,record)
            with self.assertRaisesRegex(ValueError,'TERMS_UNVERIFIED'):
                vr.resolve(root,'OLAELEC.NS','INE0LXG01040',
                    {'ex_date':'2026-10-13','purpose':'Rights 2:25',
                     'classification':'CAPITAL_PRICE_CHANGE'},FIRST,date(2026,10,13),now=NOW)

    def test_unsafe_source_url_and_redirect_cannot_be_accepted(self):
        record=registration()
        for url in ('https://evil.example/x.pdf',
                    'https://api.upstox.com/v2/fundamentals/x?access_token=UNIT_TEST'):
            record=registration();record['sources'][0]['url']=url
            with self.subTest(url=url), TemporaryDirectory() as root, patch.object(vr,'REVIEWED_RECORDS',(record,)):
                original(root,record)
                with self.assertRaisesRegex(ValueError,'ORIGIN_INVALID'):
                    vr.resolve(root,TICKER,ISIN,event(),FIRST,LAST,now=NOW)
        class Reply:
            def __enter__(self):return self
            def __exit__(self,*args):pass
            def geturl(self):return 'https://evil.example/redirected'
            def read(self,*args):raise AssertionError('redirected body must not be read')
        record=registration()
        with TemporaryDirectory() as root, patch.object(vr,'REVIEWED_RECORDS',(record,)):
            with self.assertRaisesRegex(ValueError,'REDIRECT_REFUSED'):
                vr.resolve(root,TICKER,ISIN,event(),FIRST,LAST,now=NOW,
                    opener=lambda request,timeout:Reply())
    def test_known_valuation_event_cannot_be_removed_from_a_recovery_proof(self):
        with TemporaryDirectory() as root:
            with self.assertRaisesRegex(ValueError,'MISSING_OR_EXTRA'):
                _validate_valuation_factors(root,TICKER,ISIN,[],FIRST,LAST,NOW)

    def test_documented_cent_rounding_is_applied_only_before_the_event(self):
        record=registration()
        record['rounding_rule']='ROUND_PRICE_TO_CENTS_HALF_UP'
        with TemporaryDirectory() as root, patch.object(vr,'REVIEWED_RECORDS',(record,)):
            original(root,record)
            raw=reports()
            raw[0]['stocks'][TICKER]['bar']['close']=160.127
            bars,_=adjusted_bars(TICKER,raw,{'stocks':{TICKER:[event()]}},
                provider(),FIRST,LAST,isin=ISIN,root=root,now=NOW)
            self.assertEqual(bars[0]['close'],144.11)
            self.assertEqual(bars[-1]['close'],160)
            self.assertEqual(bars[0]['volume'],1000)

    def test_separate_capital_event_outside_the_reviewed_scheme_is_rejected(self):
        record=registration()
        other={**event(),'ex_date':'2026-09-30','purpose':'Bonus 1:1'}
        with TemporaryDirectory() as root, patch.object(vr,'REVIEWED_RECORDS',(record,)):
            original(root,record)
            with self.assertRaisesRegex(ValueError,'COMPOUND_EVENT_SCOPE_UNVERIFIED'):
                adjusted_bars(TICKER,reports(),{'stocks':{TICKER:[other,event()]}},
                    provider(),FIRST,LAST,isin=ISIN,root=root,now=NOW)
    def test_certificate_published_after_proof_capture_is_not_historical_evidence(self):
        record=registration()
        with TemporaryDirectory() as root, patch.object(vr,'REVIEWED_RECORDS',(record,)):
            original(root,record)
            factor=vr.resolve(root,TICKER,ISIN,event(),FIRST,LAST,now=NOW)
            with self.assertRaisesRegex(ValueError,'METHOD_INVALID'):
                vr.validate(root,TICKER,ISIN,factor,FIRST,LAST,
                    now=datetime(2026,10,1,17,tzinfo=IST))

    def test_api_certificate_cannot_use_a_redirect_capable_custom_transport(self):
        record=registration()
        record['sources'][0]['url']='https://api.upstox.com/v2/fundamentals/INE987B01026/UNIT_TEST_ONLY'
        with TemporaryDirectory() as root, patch.object(vr,'REVIEWED_RECORDS',(record,)):
            with self.assertRaisesRegex(ValueError,'TRANSPORT_UNVERIFIED'):
                vr.resolve(root,TICKER,ISIN,event(),FIRST,LAST,now=NOW,
                    opener=lambda *args,**kwargs:None)
    def test_reviewed_record_revision_changes_when_an_original_is_registered(self):
        before=vr.revision()
        with patch.object(vr,'REVIEWED_RECORDS',(registration(),)):
            self.assertNotEqual(vr.revision(),before)
        self.assertEqual(vr.revision(),before)