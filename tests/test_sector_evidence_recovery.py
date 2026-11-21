"""Regression coverage for recoverable sector gaps and immutable safety evidence."""
from contextlib import ExitStack
from datetime import date, datetime, timedelta
import hashlib
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from india_trader.core import IST
from india_trader import positional_eligibility_auto as auto
from india_trader import positional_sector_recovery as recovery
from india_trader.positional_eligibility import load, inspect, EligibilityError

DAY = date(2026, 11, 20)
NOW = datetime(2026, 11, 21, 12, tzinfo=IST)
TOKEN = 'synthetic-read-only-no-account-access'
MEMBERS = {'AAA.NS': 'INE000000001', 'BBB.NS': 'INE000000002'}

class SectorRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack(); self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(TemporaryDirectory()))
        self.path = self.root / auto.DEST / f'{DAY}.json'
        self.path.parent.mkdir(parents=True)
        self.doc = {
            'schema': 1, 'as_of': str(DAY), 'benchmark': 'NIFTY500',
            'orders_possible': False, 'paper_only': True,
            'source_kind': 'DATED_EXCHANGE_AND_ADJUSTMENT_AUDIT',
            'captured_at': '2026-11-20T19:00:00+05:30',
            'universe_sha256': hashlib.sha256('\n'.join(sorted(MEMBERS)).encode()).hexdigest(),
            'source': {k:'https://official.example/'+k for k in ('sector','circuit','surveillance','adjustments')},
            'stocks': {t:{'as_of':str(DAY),'sector':'' if t=='AAA.NS' else 'Bank',
                          'source_instrument_isin':isin,'adjusted_prices_verified':t!='AAA.NS',
                          'surveillance_verified':True,'circuit_history_verified':t!='AAA.NS',
                          'circuit_hits_120':3,'circuit_hits_126':4,'asm_stage':0,'gsm_stage':0,'t2t':False}
                       for t,isin in MEMBERS.items()},
        }
        self.save_base()
        self.stack.enter_context(patch.object(recovery.clock, 'sleep'))
        self.stack.enter_context(patch.object(auto, 'current_nifty500_master', return_value=MEMBERS))
        self.credentials = self.stack.enter_context(patch.object(auto, '_refresh_credentials', return_value=TOKEN))

    def save_base(self):
        self.original = json.dumps(self.doc, sort_keys=True).encode()
        self.path.write_bytes(self.original)

    def opener(self, req, **kwargs):
        self.assertEqual(req.get_header('Authorization'), 'Bearer '+TOKEN)
        class Response:
            def __enter__(self): return self
            def __exit__(self, *_): pass
            def read(self, *_): return b'{"status":"success","data":{"sector":"Pharmaceuticals"}}'
            def geturl(self): return req.full_url
        return Response()

    def repair(self, opener=None):
        return auto.build(self.root, DAY, now=NOW, opener=opener or self.opener)

    def test_frozen_partial_audit_recovers_without_modifying_original_or_other_flags(self):
        self.assertEqual(load(self.root, DAY, MEMBERS, now=NOW)['AAA.NS']['sector'], '')
        outcome = self.repair()
        self.assertEqual(outcome['sector_recovery']['pending'], 0)
        after = load(self.root, DAY, MEMBERS, now=NOW)
        self.assertEqual(after['AAA.NS']['sector'], 'Pharmaceuticals')
        self.assertFalse(after['AAA.NS']['adjusted_prices_verified'])
        self.assertFalse(after['AAA.NS']['circuit_history_verified'])
        for key,value in self.doc['stocks']['AAA.NS'].items():
            if key!='sector': self.assertEqual(after['AAA.NS'][key], value)
        self.assertEqual(after['BBB.NS'], self.doc['stocks']['BBB.NS'])
        self.assertEqual(self.path.read_bytes(), self.original)
        self.assertEqual(after['AAA.NS']['sector_recovered_at'], NOW.isoformat())
        status = inspect(self.root, DAY, MEMBERS, now=NOW)
        self.assertEqual(status['status'], 'COMPLETE')  # Membership compatibility.
        self.assertEqual(status['evidence_quality']['sector_missing'], 0)
        self.assertEqual(status['evidence_quality']['circuit_history_unverified'], 1)
        self.assertEqual(status['evidence_quality']['fully_verified_for_raw_screening'], 1)

    def test_recovery_is_not_visible_to_earlier_replay_and_never_refetches_success(self):
        self.repair()
        past = load(self.root, DAY, MEMBERS, now=NOW-timedelta(seconds=1))
        self.assertEqual(past['AAA.NS']['sector'], '')
        with patch.object(recovery, '_profile', side_effect=AssertionError('must use immutable recovery')):
            outcome = self.repair()
        self.assertEqual(outcome['status'], 'ALREADY_AUDITED')
        self.assertNotIn('sector_recovery', outcome)
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_transient_throttle_is_reported_and_retried_next_attempt(self):
        def throttled(req, **kwargs):
            raise HTTPError(req.full_url,429,'synthetic throttle',{},io.BytesIO(b'{}'))
        outcome = self.repair(throttled)['sector_recovery']
        self.assertEqual(outcome['pending'], 1)
        self.assertEqual(outcome['failures']['AAA.NS']['http_status'],429)
        self.assertEqual(outcome['failures']['AAA.NS']['reason'],'UPSTOX_PROFILE_HTTP_429')
        self.assertNotIn(TOKEN,json.dumps(outcome))
        self.assertFalse((self.root/recovery.DEST/str(DAY)/'AAA.NS.json').exists())
        self.assertEqual(self.repair()['sector_recovery']['pending'],0)
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_missing_or_expired_credential_does_not_publish_clean_flags(self):
        self.credentials.return_value=''
        with patch.object(recovery,'_profile') as profile:
            with self.assertRaisesRegex(recovery.RecoveryError,'CREDENTIAL_REQUIRED'): self.repair()
        profile.assert_not_called()
        self.assertEqual(self.path.read_bytes(),self.original)
        self.assertEqual(load(self.root,DAY,MEMBERS,now=NOW)['AAA.NS']['sector'],'')

    def test_response_without_sector_stays_unverified(self):
        def missing(req,**kwargs):
            result=self.opener(req,**kwargs)
            result.read=lambda *_:b'{"status":"success","data":{"company_profile":"Synthetic"}}'
            return result
        outcome=self.repair(missing)['sector_recovery']
        self.assertEqual(outcome['pending'],1)
        self.assertEqual(outcome['failures']['AAA.NS']['reason'],'UPSTOX_PROFILE_SECTOR_UNAVAILABLE')
        self.assertEqual(self.path.read_bytes(),self.original)

    def test_mismatched_base_isin_or_injected_safety_field_fails_closed(self):
        self.repair(); path=self.root/recovery.DEST/str(DAY)/'AAA.NS.json'
        original=json.loads(path.read_text())
        for field,value in [('base_audit_sha256','f'*64),('isin',MEMBERS['BBB.NS']),
                            ('adjusted_prices_verified',True),('response_sha256','not-a-hash'),
                            ('captured_at','2026-11-21T12:00:00')]:
            with self.subTest(field=field):
                doc=dict(original);doc[field]=value;path.write_text(json.dumps(doc))
                with self.assertRaises(EligibilityError):load(self.root,DAY,MEMBERS,now=NOW)
                self.assertEqual(self.path.read_bytes(),self.original)
        path.write_text(json.dumps(original))
        self.assertEqual(load(self.root,DAY,MEMBERS,now=NOW)['AAA.NS']['sector'],'Pharmaceuticals')

    def test_batch_is_bounded_and_incomplete_recovery_resumes(self):
        self.doc['stocks']['BBB.NS']['sector']='';self.save_base()
        first=recovery.recover(self.root,DAY,MEMBERS,token=TOKEN,now=NOW,opener=self.opener,limit=1)
        self.assertEqual(first['recovered'],['AAA.NS']);self.assertEqual(first['pending'],1)
        second=recovery.recover(self.root,DAY,MEMBERS,token=TOKEN,now=NOW,opener=self.opener,limit=1)
        self.assertEqual(second['recovered'],['BBB.NS']);self.assertEqual(second['pending'],0)
        self.assertEqual(self.path.read_bytes(),self.original)

    def test_symlinked_recovery_is_rejected(self):
        self.repair();path=self.root/recovery.DEST/str(DAY)/'AAA.NS.json'
        original=path.read_bytes();path.unlink();other=self.root/'redirect.json';other.write_bytes(original)
        try:path.symlink_to(other)
        except OSError:self.skipTest('Windows symlink privilege is unavailable')
        with self.assertRaisesRegex(EligibilityError,'SYMLINK_UNSAFE'):load(self.root,DAY,MEMBERS,now=NOW)

    def test_recovery_validates_the_base_before_reading_or_fetching(self):
        with patch('india_trader.positional_eligibility.load',side_effect=EligibilityError('UNSAFE_BASE')), \
                patch.object(Path,'read_bytes',side_effect=AssertionError('base must be validated first')):
            with self.assertRaisesRegex(EligibilityError,'UNSAFE_BASE'):
                recovery.recover(self.root,DAY,MEMBERS,token=TOKEN,now=NOW,opener=self.opener)

    def test_status_distinguishes_record_coverage_from_evidence_readiness(self):
        from contextlib import redirect_stdout
        class FixedClock(datetime):
            @classmethod
            def now(cls,tz=None):return NOW
        with patch.object(auto,'datetime',FixedClock), redirect_stdout(io.StringIO()) as output:
            self.assertEqual(auto.main(['status','--root',str(self.root),'--as-of',str(DAY)]),0)
        status=json.loads(output.getvalue())
        self.assertTrue(status['ready'])
        self.assertEqual(status['readiness_scope'],'MEMBERSHIP_COVERAGE_ONLY')
        self.assertEqual(status['evidence_quality']['sector_missing'],1)
        self.assertEqual(status['evidence_quality']['circuit_history_unverified'],1)

    def test_before_eod_worker_retries_only_existing_final_day(self):
        from datetime import datetime as RealDatetime
        class FixedClock(RealDatetime):
            @classmethod
            def now(cls,tz=None):return NOW
        # A same-day filename cannot authorize collection before final EOD.
        (self.path.parent/'2026-11-21.json').write_text('{}')
        with patch.object(auto,'datetime',FixedClock), patch.object(auto,'build',return_value={'status':'ALREADY_AUDITED'}) as build, \
                patch('time.sleep',side_effect=RuntimeError('END_TEST_LOOP')):
            with self.assertRaisesRegex(RuntimeError,'END_TEST_LOOP'):
                auto.main(['run','--root',str(self.root)])
        self.assertEqual(build.call_args.args[1],DAY)

class ResearchRefreshTests(unittest.TestCase):
    def test_new_sector_evidence_refreshes_completed_research_without_looping(self):
        from india_trader import overnight_universe as universe
        class Morning(datetime):
            @classmethod
            def now(cls,tz=None):return NOW.replace(hour=7)
        with TemporaryDirectory() as root, \
                patch.object(universe,'datetime',Morning), \
                patch.object(universe,'_source_day',return_value=DAY), \
                patch.object(recovery,'revision',side_effect=['old','old','new','new']), \
                patch.object(universe,'once',return_value={'status':'COMPLETE','paper_only':True,'orders_possible':False}) as once, \
                patch.object(universe.clock_time,'sleep',side_effect=[None,None,None,RuntimeError('END_TEST_LOOP')]):
            with self.assertRaisesRegex(RuntimeError,'END_TEST_LOOP'):
                universe.main(['run','--root',root])
        self.assertEqual(once.call_count,2)

    def test_invalid_recovery_revision_never_dispatches_research(self):
        from india_trader import overnight_universe as universe
        class Morning(datetime):
            @classmethod
            def now(cls,tz=None):return NOW.replace(hour=7)
        with TemporaryDirectory() as root, \
                patch.object(universe,'datetime',Morning), \
                patch.object(universe,'_source_day',return_value=DAY), \
                patch.object(recovery,'revision',side_effect=recovery.RecoveryError('SECTOR_RECOVERY_SOURCE_INVALID')), \
                patch.object(universe,'once') as once, \
                patch.object(universe.clock_time,'sleep',side_effect=RuntimeError('END_TEST_LOOP')):
            with self.assertRaisesRegex(RuntimeError,'END_TEST_LOOP'):
                universe.main(['run','--root',root])
        once.assert_not_called()


class CompletedCheckpointRefreshTests(unittest.TestCase):
    def setUp(self):
        from tests.nifty500_fixture import allow_synthetic_nifty500
        allow_synthetic_nifty500(self,overnight_members=True)

    def run_checkpoint_case(self,gemini):
        from india_trader import overnight_universe as universe
        from india_trader.overnight_paper import initialize,activate_swing_donchian,_path
        from india_trader.overnight_settings import DEFAULT
        from tests.test_step5_swing_daily import FakeManager,_rows
        now=datetime(2026,11,4,0,30,tzinfo=IST)
        day=date(2026,11,3)
        with TemporaryDirectory() as folder:
            root=Path(folder);(root/'trader/settings').mkdir(parents=True)
            (root/'trader/universe.txt').write_text('TEST.NS\n')
            (root/'trader/settings/overnight_automation.json').write_text(json.dumps(
                {**DEFAULT,'automation_enabled':True,'universe_enabled':True}))
            initialize(root,'swing',500000,now=now)
            if gemini:activate_swing_donchian(root,now=now)
            ledger=_path(root,'swing').read_bytes()
            fetch=lambda ticker,cutoff:{'provider':'UPSTOX','bars':_rows(breakout=True)}
            report={'as_of':str(day),'status':'RISK_OFF','signals':[],'watchlist':[],
                    'universe_coverage':{'total':1,'valid':1,'excluded':0,'complete':True,'paper_staging_eligible':True}}
            with patch.object(recovery,'revision',return_value='before') as revision, \
                    patch('india_trader.swing_scan.screen_swing',return_value=report) as screen:
                first=universe.once(root,now=now,manager=FakeManager(),history_fetcher=fetch,swing_only=True)
                self.assertEqual(first['status'],'COMPLETE')
                self.assertEqual(screen.call_count,1)
                cache=root/universe.STATE/str(day)/'TEST_NS.json';saved=cache.read_bytes()
                def no_fetch(*args,**kwargs):raise AssertionError('completed prices must not be refetched')
                class NoRefetch:
                    fetch_daily=staticmethod(no_fetch)
                second=universe.once(root,now=now,manager=NoRefetch(),history_fetcher=no_fetch,swing_only=True)
                self.assertEqual(second['status'],'COMPLETE');self.assertEqual(screen.call_count,1)
                revision.return_value='after'
                third=universe.once(root,now=now,manager=NoRefetch(),history_fetcher=no_fetch,swing_only=True)
                self.assertEqual(third['status'],'COMPLETE')
                self.assertEqual(screen.call_count,2 if gemini else 1)
                self.assertEqual(cache.read_bytes(),saved)
                self.assertEqual(_path(root,'swing').read_bytes(),ledger)

    def test_completed_gemini_checkpoint_rescreens_changed_evidence_without_refetch_or_orders(self):
        self.run_checkpoint_case(True)

    def test_completed_legacy_checkpoint_ignores_gemini_sector_refresh(self):
        self.run_checkpoint_case(False)


if __name__=='__main__':unittest.main()
