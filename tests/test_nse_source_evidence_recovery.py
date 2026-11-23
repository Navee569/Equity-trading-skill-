"""NSE PR report recovery: real source shape, no fabricated market data claims."""
import copy
from datetime import date, datetime, timedelta
import hashlib
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import zipfile

from india_trader.core import IST
from india_trader import positional_nse_price_reports as pr
from india_trader import positional_evidence_recovery as er
from india_trader.swing_corporate_adjust import multiplier

DAY=date(2026,11,20)
NOW=datetime(2026,11,21,13,tzinfo=IST)
ISIN='INE002A01018'
README='bhddmmyyyy.csv file contains a list of securities which have hit their price bands during the day.'
PD='MKT,SERIES,SYMBOL,PREV_CL_PR,OPEN_PRICE,HIGH_PRICE,LOW_PRICE,CLOSE_PRICE,NET_TRDQTY\nN,EQ,AAA,100,100,105,95,101,10000\nN,EQ,BBB,200,200,210,190,205,20000\n'

def archive(day=DAY, hits='AAA,EQ,H\n', pd=PD, readme=README, duplicate=False):
 b=io.BytesIO()
 with zipfile.ZipFile(b,'w') as z:
  z.writestr('readme.txt',readme)
  z.writestr('bh'+day.strftime('%d%m%Y')+'.csv','SYMBOL,SERIES,HIGH/LOW\n'+hits)
  z.writestr('pd'+day.strftime('%d%m%Y')+'.csv',pd)
  if duplicate:z.writestr('../bad.txt','bad')
 return b.getvalue()


def provider(kind='Bonus',ratio='1:1',day='2026-11-10'):
 return {'status':'success','data':[{'name':kind,'ratio':ratio,'expiry_date':day,'event_details':[]}]}


def nse(purpose='Bonus 1:1',day='2026-11-10'):
 return {'sha256':'a'*64,'stocks':{'AAA.NS':[{'purpose':purpose,'ex_date':day,'classification':'CAPITAL_PRICE_CHANGE'}]}}


def raw_reports(count=260):
 return [{'as_of':(DAY-timedelta(days=count-1-i)).isoformat(),'stocks':{'AAA.NS':{'hit':0,'bar':{'date':(DAY-timedelta(days=count-1-i)).isoformat(),'open':100,'high':110,'low':90,'close':100,'volume':1000}}}} for i in range(count)]


class PriceReportTests(unittest.TestCase):
 def test_official_report_hits_include_no_static_band_assumption(self):
  d=pr.parse(archive(),DAY)
  self.assertEqual(d['stocks']['AAA.NS']['hit'],1)
  self.assertEqual(d['stocks']['BBB.NS']['hit'],0)
  self.assertEqual(d['sha256'],hashlib.sha256(archive()).hexdigest())
 def test_dual_upper_lower_hit_counts_once(self):
  self.assertEqual(pr.parse(archive(hits='AAA,EQ,H\nAAA,EQ,L\n'),DAY)['stocks']['AAA.NS']['hit'],1)
 def test_header_only_no_hits_is_valid_with_full_traded_price_rows(self):
  self.assertEqual(pr.parse(archive(hits=''),DAY)['stocks']['AAA.NS']['hit'],0)
 def test_wrong_archive_date_is_rejected(self):
  with self.assertRaises(pr.PriceReportError):pr.parse(archive(),DAY-timedelta(days=1))
 def test_archive_scope_must_be_documented(self):
  with self.assertRaises(pr.PriceReportError):pr.parse(archive(readme='Unknown report'),DAY)
 def test_zip_traversal_rejected(self):
  with self.assertRaises(pr.PriceReportError):pr.parse(archive(duplicate=True),DAY)
 def test_report_series_mismatch_does_not_hide_other_stocks_or_prove_eq_history(self):
  d=pr.parse(archive(hits='AAA,EQ,H\n',pd=PD.replace('N,EQ,AAA','N,BE,AAA')),DAY)
  self.assertNotIn('AAA.NS',d['stocks'])
  self.assertEqual(d['stocks']['BBB.NS']['hit'],0)
 def test_unknown_band_direction_rejected(self):
  with self.assertRaises(pr.PriceReportError):pr.parse(archive(hits='AAA,EQ,?\n'),DAY)
 def test_hit_missing_from_price_coverage_rejected(self):
  with self.assertRaises(pr.PriceReportError):pr.parse(archive(hits='CCC,EQ,H\n'),DAY)
 def test_truncated_price_row_rejected(self):
  with self.assertRaises(pr.PriceReportError):pr.parse(archive(pd=PD+'N,EQ,CCC\n'),DAY)
 def test_zero_volume_is_unknown_never_zero_hit(self):
  d=pr.parse(archive(hits='',pd=PD.replace('101,10000','101,0')),DAY)
  self.assertIsNone(d['stocks']['AAA.NS'])
 def test_missing_stock_stays_unverified_and_windows_are_independent(self):
  seq=raw_reports(126)
  seq[0]['stocks']['AAA.NS']['hit']=1
  seq[-1]['stocks']['AAA.NS']['hit']=1
  counts=pr.circuit_counts(seq,['AAA.NS','MISSING.NS'])
  self.assertEqual([counts['AAA.NS'][f'circuit_hits_{n}'] for n in (126,120,5)],[2,1,1])
  self.assertFalse(counts['MISSING.NS']['circuit_history_verified'])
  seq[0]['stocks']['AAA.NS']=None
  self.assertFalse(pr.circuit_counts(seq,['AAA.NS'])['AAA.NS']['circuit_history_verified'])
 def test_wrong_window_and_duplicate_dates_rejected(self):
  with self.assertRaises(pr.PriceReportError):pr.circuit_counts(raw_reports(125),['AAA.NS'])
  seq=raw_reports(126);seq[-1]=seq[-2]
  with self.assertRaises(pr.PriceReportError):pr.circuit_counts(seq,['AAA.NS'])
 def test_nonfinal_day_never_fetched(self):
  with TemporaryDirectory() as d,patch.object(pr.urllib.request,'urlopen',side_effect=AssertionError('network')):
   with self.assertRaises(pr.PriceReportError):pr.collect(d,DAY,now=datetime(2026,11,20,17,tzinfo=IST))
 def test_valid_raw_archive_is_reused_and_never_rewritten(self):
  with TemporaryDirectory() as d:
   p=Path(d)/pr.ROOT/(str(DAY)+'.zip');p.parent.mkdir(parents=True);p.write_bytes(archive());before=p.read_bytes()
   with patch.object(pr.urllib.request,'urlopen',side_effect=AssertionError('network')):pr.collect(d,DAY,now=NOW)
   self.assertEqual(before,p.read_bytes())
 def test_provider_outage_does_not_publish_archive(self):
  with TemporaryDirectory() as d:
   with patch.object(pr.urllib.request,'urlopen',side_effect=OSError('secret not for logs')):
    with self.assertRaisesRegex(pr.PriceReportError,'^DATED_NSE_PRICE_REPORT_UNAVAILABLE$'):pr.collect(d,DAY,now=NOW)
   self.assertFalse(list(Path(d).rglob('*.zip')))


class PriceAdjustmentTests(unittest.TestCase):
 def make(self,p=None,n=None):
  raw=raw_reports();return er.adjusted_bars('AAA.NS',raw,n or nse(),p or provider(),date.fromisoformat(raw[0]['as_of']),DAY,isin=ISIN)
 def test_split_singular_rupee_nse_purpose(self):
  self.assertEqual(multiplier('Face Value Split (Sub-Division) - From Rs 10/- Per Share To Re 1/- Per Share')[0],10)
 def test_bonus_rebuilds_official_raw_prices_and_volume_without_mutation(self):
  original=raw_reports();saved=copy.deepcopy(original)
  adjusted,factors=er.adjusted_bars('AAA.NS',original,nse(),provider(),date.fromisoformat(original[0]['as_of']),DAY,isin=ISIN)
  self.assertEqual(original,saved);self.assertEqual(adjusted[0]['close'],50);self.assertEqual(adjusted[0]['volume'],2000)
  self.assertEqual(adjusted[-1]['close'],100);self.assertEqual(factors[0]['numerator'],2)
 def test_fractional_bonus_uses_exact_factor(self):
  bars,_=self.make(provider(ratio='1:3'),nse('Bonus 1:3'))
  self.assertEqual(bars[0]['close'],75)
 def test_independent_ratio_disagreement_is_blocked(self):
  with self.assertRaisesRegex(ValueError,'DISAGREES'):self.make(provider(ratio='3:1'))
 def test_missing_broker_ratio_is_blocked(self):
  with self.assertRaises(ValueError):self.make(provider(ratio=None))
 def test_rights_and_demerger_need_independent_valuation(self):
  for name in ('Rights','Demerger'):
   with self.subTest(name=name),self.assertRaises(ValueError):self.make(provider(name),nse(name))
 def test_nse_only_event_never_becomes_identity_adjusted(self):
  with self.assertRaisesRegex(ValueError,'EVENT_SET_DISAGREES'):self.make({'status':'success','data':[]})
 def test_buyback_record_does_not_rescale_holder_history(self):
  bars,factors=self.make({'status':'success','data':[]},nse('Buy Back'))
  self.assertEqual(factors,[]);self.assertEqual(bars[0]['close'],100)
 def test_missing_exchange_session_is_blocked(self):
  raw=raw_reports();raw[20]['stocks']={}
  with self.assertRaisesRegex(ValueError,'MISSING_SESSION'):er.adjusted_bars('AAA.NS',raw,nse(),provider(),date.fromisoformat(raw[0]['as_of']),DAY,isin=ISIN)
 def test_verified_history_view_checks_hash_and_latest_source_mark(self):
  bars,_=self.make();e={'as_of':str(DAY),'_verified_adjusted_ticker':'AAA.NS','_verified_adjusted_history':bars,'price_history_sha256':er._digest(bars)}
  rows=raw_reports()[-1]['stocks']['AAA.NS']['bar'];self.assertEqual(er.normalized_history('AAA.NS',[rows],DAY,e),bars)
  with self.assertRaisesRegex(ValueError,'DISAGREES'):er.normalized_history('AAA.NS',[{**rows,'close':200}],DAY,e)
  bars[0]['close']=1
  with self.assertRaisesRegex(ValueError,'HISTORY_MISMATCH'):er.normalized_history('AAA.NS',[rows],DAY,e)

 def test_orb_view_uses_nse_history_and_records_close_method_difference(self):
  bars,_=self.make()
  e={'as_of':str(DAY),'_verified_adjusted_ticker':'AAA.NS',
     '_verified_adjusted_history':bars,'price_history_sha256':er._digest(bars)}
  rows=[{'date':str(DAY),'open':100,'high':110,'low':90,
         'close':100.23,'volume':1000}]
  normalized,check=er.normalized_history_for_orb(
      'AAA.NS',rows,DAY,e,provider='UPSTOX')
  self.assertEqual(normalized[-1]['close'],bars[-1]['close'])
  self.assertEqual(check['status'],'WITHIN_NSE_SESSION_RANGE_DIFFERENCE')
  self.assertEqual(check['provider_close'],'100.23')
  with self.assertRaisesRegex(ValueError,'DISAGREES'):
   er.normalized_history('AAA.NS',rows,DAY,e)
  with self.assertRaisesRegex(ValueError,'OUTSIDE_NSE_RANGE'):
   er.normalized_history_for_orb(
       'AAA.NS',[{**rows[-1],'close':120}],DAY,e,provider='UPSTOX')
 def test_legacy_history_without_recovery_is_unchanged(self):
  rows=[{'date':str(DAY),'close':100}];self.assertIs(er.normalized_history('AAA.NS',rows,DAY,{}),rows)
 def test_base_hash_and_future_capture_are_checked(self):
  raw=b'{}';base={'as_of':str(DAY),'_verified_adjusted_ticker':'AAA.NS','captured_at':datetime(2026,11,20,19,tzinfo=IST).isoformat()};doc=er._common(base,raw,NOW)
  self.assertTrue(er._valid_common(doc,base,raw,NOW))
  self.assertFalse(er._valid_common(doc,base,raw,NOW-timedelta(seconds=1)))
  with self.assertRaisesRegex(ValueError,'BASE_PROVENANCE'):er._valid_common(doc,base,b'changed',NOW)
 def test_recovery_revision_changes_without_modifying_original_audit(self):
  with TemporaryDirectory() as d:
   self.assertIsNone(er.revision(d,DAY))
   p=Path(d)/er.DEST/str(DAY)/'circuits-identity.json';er._publish(p,{'synthetic':'revision-test'})
   self.assertIsNotNone(er.revision(d,DAY));before=p.read_bytes();er._publish(p,{'synthetic':'replacement'})
   self.assertEqual(before,p.read_bytes())


class RecoveryIntegrationTests(unittest.TestCase):
 def setUp(self):
  self.temp=TemporaryDirectory();self.addCleanup(self.temp.cleanup);self.root=Path(self.temp.name)
  self.members={'AAA.NS':ISIN,'BBB.NS':'INE009A01011'}
  row={'as_of':str(DAY),'sector':'Services','adjusted_prices_verified':False,'circuit_history_verified':False,'surveillance_verified':True,'source_instrument_isin':ISIN,'asm_stage':0,'gsm_stage':0,'t2t':False,'circuit_hits_126':0,'circuit_hits_120':0,'circuit_hits_5':0}
  self.record={'schema':1,'as_of':str(DAY),'benchmark':'NIFTY500','source_kind':'DATED_EXCHANGE_AND_ADJUSTMENT_AUDIT','audit_method':'AUTOMATED_NSE_REG1_BHAVCOPY_BANDS_UPSTOX_ACTIONS','captured_at':datetime(2026,11,20,19,tzinfo=IST).isoformat(),'orders_possible':False,'paper_only':True,'universe_sha256':hashlib.sha256('\n'.join(sorted(self.members)).encode()).hexdigest(),'source':{k:'https://example.test/'+k for k in ('sector','surveillance','circuit','adjustments')},'stocks':{'AAA.NS':row,'BBB.NS':{**row,'adjusted_prices_verified':True,'source_instrument_isin':self.members['BBB.NS']}}}
  self.path=self.root/'trader/state/overnight/eligibility'/f'{DAY}.json';self.path.parent.mkdir(parents=True);self.path.write_text(json.dumps(self.record));self.original=self.path.read_bytes()
  self.reports=[]
  for i in range(260):
   day=DAY-timedelta(days=259-i);raw=archive(day,hits='');p=self.root/pr.ROOT/(str(day)+'.zip');p.parent.mkdir(parents=True,exist_ok=True);p.write_bytes(raw);self.reports.append(pr.parse(raw,day))
  self.manager=unittest.mock.Mock();self.manager.fetch_daily_history.return_value={'provider':'UPSTOX','bars':[r['stocks']['AAA.NS']['bar'] for r in self.reports]}
 def recover(self, now=NOW):
  with patch.object(pr,'history',return_value=self.reports),patch('india_trader.positional_nse_actions.collect',return_value=nse()),patch('india_trader.positional_upstox_actions._download',return_value=provider()),patch.object(er,'_collect_listings',return_value={'source_url':er.LISTING_URL,'sha256':'c'*64,'listing_dates':{}}),patch('india_trader.positional_nse_security_history.collect',side_effect=ValueError('SYNTHETIC_IDENTITY_UNAVAILABLE')):
   return er.recover(self.root,DAY,manager=self.manager,token='synthetic-private-test-token',now=now,capture_clock=lambda:now)
 def load(self,now=NOW):
  from india_trader.positional_eligibility import load
  return load(self.root,DAY,self.members,now=now)
 def test_recovery_loads_exact_counts_and_normalized_prices_preserving_base(self):
  d=self.recover();self.assertEqual(d['price_recovered'],['AAA.NS']);self.assertEqual(d['circuit_verified'],2)
  loaded=self.load();self.assertTrue(loaded['AAA.NS']['adjusted_prices_verified']);self.assertTrue(loaded['AAA.NS']['circuit_history_verified']);self.assertEqual(loaded['AAA.NS']['circuit_hits_120'],0)
  self.assertEqual(loaded['AAA.NS']['_verified_adjusted_history'][0]['close'],50.5)
  self.assertEqual(self.path.read_bytes(),self.original)
 def test_earlier_replay_cannot_use_later_recovery(self):
  self.recover();loaded=self.load(now=NOW-timedelta(seconds=1));self.assertFalse(loaded['AAA.NS']['adjusted_prices_verified']);self.assertFalse(loaded['AAA.NS']['circuit_history_verified'])
 def test_modified_original_audit_invalidates_recovery(self):
  self.recover();self.record['extra']='changed';self.path.write_text(json.dumps(self.record))
  with self.assertRaisesRegex(ValueError,'BASE_PROVENANCE'):self.load()
 def test_missing_original_archive_blocks_recovered_clean_flags(self):
  self.recover();(self.root/pr.ROOT/(str(DAY)+'.zip')).unlink()
  with self.assertRaises(ValueError):self.load()
 def test_modified_archive_blocks_recovered_clean_flags(self):
  self.recover();p=self.root/pr.ROOT/(str(DAY)+'.zip');p.write_bytes(b'changed archive')
  with self.assertRaisesRegex(ValueError,'ARCHIVE_HASH'):self.load()
 def test_price_carrier_hash_tampering_is_rejected(self):
  self.recover();p=self.root/er.DEST/str(DAY)/'price-AAA.NS.json';d=json.loads(p.read_text());d['bars'][0]['close']=1;p.write_text(json.dumps(d))
  with self.assertRaisesRegex(ValueError,'PRICE_RECOVERY_PROVENANCE'):self.load()
 def test_impossible_circuit_counts_rejected(self):
  self.recover();p=next((self.root/er.DEST/str(DAY)).glob('circuits-identity-*.json'));d=json.loads(p.read_text());d['stocks']['AAA.NS']['circuit_hits_5']=6;p.write_text(json.dumps(d))
  with self.assertRaisesRegex(ValueError,'COUNTS_INVALID'):self.load()
 def test_retry_uses_progress_and_never_rewrites_success(self):
  self.recover();p=self.root/er.DEST/str(DAY)/'price-AAA.NS.json';raw=p.read_bytes()
  with patch.object(pr,'history',side_effect=AssertionError('must resume')):
   er.recover(self.root,DAY,manager=self.manager,token='synthetic-private-test-token',now=NOW+timedelta(minutes=1))
  self.assertEqual(raw,p.read_bytes());self.assertEqual(self.path.read_bytes(),self.original)
 def test_missing_credentials_never_publish_positive_evidence(self):
  with self.assertRaisesRegex(ValueError,'CREDENTIAL_REQUIRED'):er.recover(self.root,DAY,manager=self.manager,token=None,now=NOW)
  self.assertFalse(list((self.root/er.DEST).rglob('*.json')))
 def test_archive_outage_preserves_original_flags(self):
  with patch.object(pr,'history',side_effect=pr.PriceReportError('DATED_NSE_PRICE_REPORT_UNAVAILABLE')):
   with self.assertRaises(pr.PriceReportError):er.recover(self.root,DAY,manager=self.manager,token='synthetic-private-test-token',now=NOW)
  self.assertFalse(self.load()['AAA.NS']['adjusted_prices_verified']);self.assertEqual(self.path.read_bytes(),self.original)
 def test_source_recovery_updates_shared_research_revision(self):
  from india_trader.positional_sector_recovery import revision
  before=revision(self.root,DAY);self.recover();self.assertNotEqual(before,revision(self.root,DAY))
 def test_later_circuit_recovery_is_append_only_and_does_not_change_earlier_replay(self):
  original=self.reports[-10]['stocks'].pop('AAA.NS')
  self.recover()
  self.assertFalse(self.load()['AAA.NS']['circuit_history_verified'])
  self.reports[-10]['stocks']['AAA.NS']=original
  self.recover(now=NOW+timedelta(hours=7))
  self.assertTrue(self.load(now=NOW+timedelta(hours=8))['AAA.NS']['circuit_history_verified'])
  self.assertFalse(self.load(now=NOW+timedelta(hours=6))['AAA.NS']['circuit_history_verified'])
  self.assertEqual(len(list((self.root/er.DEST/str(DAY)).glob('circuits-identity-*.json'))),2)
  self.assertEqual(self.path.read_bytes(),self.original)


class SecurityIdentityRecoveryTests(unittest.TestCase):
 def setUp(self):
  from india_trader import positional_nse_security_history as sh
  self.sh=sh;self.temp=TemporaryDirectory();self.addCleanup(self.temp.cleanup);self.root=Path(self.temp.name)
 def gzip_master(self,rows='AAA,EQ,INE002A01018\n'):
  import gzip
  return gzip.compress(('TckrSymb,SctySrs,ISIN\n'+rows).encode())
 def observations(self,pd,hits=''):
  raw=archive(pd=pd,hits=hits);path=self.root/pr.ROOT/(str(DAY)+'.zip');path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(raw)
  d=pr.parse(raw,DAY);return [{**d,'stocks':{'AAA.NS':d['stocks'].get('AAA.NS')}}]
 def master(self,identities):return {'as_of':str(DAY),'source_url':self.sh.URL.format(day=DAY.strftime('%d%m%Y')),'sha256':'d'*64,'identities':identities}
 def test_strict_isin_master_parser(self):
  self.assertEqual(self.sh.parse(self.gzip_master()),{ISIN:[('AAA','EQ')]})
 def test_duplicate_identity_is_rejected(self):
  with self.assertRaises(ValueError):self.sh.parse(self.gzip_master('AAA,EQ,INE002A01018\nAAA,EQ,INE002A01018\n'))
 def test_truncated_master_is_rejected(self):
  with self.assertRaises(ValueError):self.sh.parse(self.gzip_master('AAA,EQ\n'))
 def test_broker_and_exchange_test_symbols_cannot_establish_real_identity(self):
  with self.assertRaises(ValueError):self.sh.parse(self.gzip_master('TEST,EQ,DUMMYSAN005\n'))
 def test_verified_be_series_restores_real_cash_limit_hits(self):
  obs=self.observations(PD.replace('N,EQ,AAA','N,BE,AAA'),hits='AAA,BE,H\n')
  with patch.object(self.sh,'collect',return_value=self.master({ISIN:[('AAA','BE')]})):
   d=self.sh.resolve(self.root,obs,{'AAA.NS':ISIN},{},now=NOW)
  self.assertEqual(d[0]['stocks']['AAA.NS']['hit'],1);self.assertIn('security_source',d[0])
 def test_exact_historical_isin_restores_renamed_symbol(self):
  obs=self.observations(PD.replace(',AAA,',',OLD,'),hits='OLD,EQ,H\n')
  with patch.object(self.sh,'collect',return_value=self.master({ISIN:[('OLD','EQ')]})):
   d=self.sh.resolve(self.root,obs,{'AAA.NS':ISIN},{},now=NOW)
  self.assertEqual(d[0]['stocks']['AAA.NS']['hit'],1)
 def test_different_isin_never_attaches_old_parent_history(self):
  obs=self.observations(PD.replace(',AAA,',',OLD,'),hits='OLD,EQ,H\n')
  with patch.object(self.sh,'collect',return_value=self.master({'INE009A01011':[('OLD','EQ')]})):
   d=self.sh.resolve(self.root,obs,{'AAA.NS':ISIN},{},now=NOW)
  self.assertIsNone(d[0]['stocks']['AAA.NS'])
 def test_missing_security_file_preserves_unknown(self):
  obs=self.observations(PD.replace('N,EQ,AAA','N,BE,AAA'),hits='AAA,BE,H\n')
  with patch.object(self.sh,'collect',side_effect=ValueError('SOURCE_UNAVAILABLE')):
   d=self.sh.resolve(self.root,obs,{'AAA.NS':ISIN},{},now=NOW)
  self.assertIsNone(d[0]['stocks']['AAA.NS'])
 def test_no_candles_or_circuit_zeros_are_created_before_listing(self):
  obs=self.observations(PD.replace(',AAA,',',OLD,'),hits='OLD,EQ,H\n')
  with patch.object(self.sh,'collect',side_effect=AssertionError('must not fetch before listing')):
   d=self.sh.resolve(self.root,obs,{'AAA.NS':ISIN},{'AAA.NS':str(DAY+timedelta(days=1))},now=NOW)
  self.assertIsNone(d[0]['stocks']['AAA.NS'])
 def test_nonfinal_master_is_not_fetched(self):
  with self.assertRaises(ValueError):self.sh.collect(self.root,DAY,now=datetime(2026,11,20,17,tzinfo=IST))

 def test_eod_rename_requires_both_masters_and_no_conflicting_isin(self):
  obs=self.observations(PD.replace(',AAA,',',OLD,'),hits='OLD,EQ,H\n')
  prior={**obs[0],'as_of':str(DAY-timedelta(days=1)),'stocks':{'AAA.NS':{'hit':0}}}
  current=self.master({ISIN:[('NEW','EQ')]})
  previous=self.master({ISIN:[('OLD','EQ')]});previous['as_of']=prior['as_of']
  def master(root,day,**kwargs):return previous if day<DAY else current
  with patch.object(self.sh,'collect',side_effect=master):
   d=self.sh.resolve(self.root,[prior,*obs],{'AAA.NS':ISIN},{},now=NOW)
  self.assertEqual(d[-1]['stocks']['AAA.NS']['hit'],1)
  self.assertIn('security_previous_source',d[-1])
  # Reuse of the old symbol by a new demerged entity is NOT a rename match.
  current['identities']['INE009A01011']=[('OLD','EQ')]
  with patch.object(self.sh,'collect',side_effect=master):
   d=self.sh.resolve(self.root,[prior,*obs],{'AAA.NS':ISIN},{},now=NOW)
  self.assertIsNone(d[-1]['stocks']['AAA.NS'])

if __name__ == "__main__":
    unittest.main()
