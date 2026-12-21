"""Regression coverage for mounted monitor credentials and large legacy research handoff."""
import copy
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from india_trader import provider_credentials as cred, overnight_paper as ov
from india_trader.core import IST
from tests.test_step8_overnight import positional_report, SIGNAL_TIME


class MountedCredentialsTests(unittest.TestCase):
    def setUp(self):
        self.temp=TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name);self.mounted=self.root/'mounted';self.mounted.mkdir()
        self.token=self.mounted/'upstox_analytics_token'
        self.token.write_text('fixture-read-only-token',encoding='utf-8')
        original=cred._read_compose
        self.reader=patch.object(cred,'_read_compose',side_effect=lambda directory,provider:
            original(self.mounted if directory=='/run/secrets' else directory,provider))
        self.reader.start();self.addCleanup(self.reader.stop)
        self.env=patch.dict(os.environ,{},clear=True);self.env.start();self.addCleanup(self.env.stop)

    def test_direct_get_and_status_discover_mounted_secret_without_environment_injection(self):
        self.assertEqual(cred.get_credential('UPSTOX_ANALYTICS_TOKEN',root=self.root),'fixture-read-only-token')
        status=cred.credential_status(self.root)['upstox']
        self.assertEqual(status['source'],'compose_secret')
        self.assertTrue(status['configured'])
        self.assertNotIn('fixture-read-only-token',json.dumps(status))

    def test_rotation_is_seen_on_next_read_and_expired_mount_cannot_fall_back_to_environment(self):
        self.token.write_text('rotated-fixture-token',encoding='utf-8')
        self.assertEqual(cred.get_credential('UPSTOX_ANALYTICS_TOKEN',root=self.root),'rotated-fixture-token')
        now=datetime(2026,12,21,9,20,tzinfo=IST)
        (self.mounted/'upstox_analytics_expires_at').write_text((now-timedelta(seconds=1)).isoformat())
        with patch.dict(os.environ,{'UPSTOX_ANALYTICS_TOKEN':'environment-token'}):
            self.assertEqual(cred.get_credential('UPSTOX_ANALYTICS_TOKEN',root=self.root,now=now),'')
        self.assertEqual(cred.credential_status(self.root,now=now)['upstox']['status'],'EXPIRED')

    def test_explicit_none_disables_mount_discovery_and_incomplete_pair_stays_blocked(self):
        self.assertNotIn('UPSTOX_ANALYTICS_TOKEN',cred.resolve_credentials(self.root,compose_dir=None))
        (self.mounted/'fyers_app_id').write_text('FIXTURE-100')
        with patch.dict(os.environ,{'FYERS_ACCESS_TOKEN':'unpaired-token'}):
            result=cred.resolve_credentials(self.root)
        self.assertNotIn('FYERS_APP_ID',result)
        self.assertNotIn('FYERS_ACCESS_TOKEN',result)


class LargePositionalHandoffTests(unittest.TestCase):
    def setUp(self):
        self.temp=TemporaryDirectory();self.addCleanup(self.temp.cleanup);self.root=Path(self.temp.name)
        ov.initialize(self.root,'positional',200000,now=SIGNAL_TIME)
        self.state=json.loads(ov._path(self.root,'positional').read_bytes())
        base=positional_report();prototype=copy.deepcopy(base['proposals'][0])
        meta=copy.deepcopy(base['source_quality'][prototype['ticker']])
        rank=copy.deepcopy(next(row for row in base['ranked'] if row['ticker']==prototype['ticker']))
        self.report=copy.deepcopy(base);self.report['proposals']=[];self.report['ranked']=[];self.report['source_quality']={}
        for i in range(78):
            ticker=f'F{i:03d}.NS'
            self.report['proposals'].append(dict(prototype,ticker=ticker))
            self.report['ranked'].append(dict(rank,ticker=ticker,rank=78-i))
            self.report['source_quality'][ticker]=copy.deepcopy(meta)

    def plan(self):
        return ov._legacy_positional_stage_plan(self.report,self.state,SIGNAL_TIME,root=self.root)

    def test_78_candidates_choose_ten_best_ranks_without_changing_research_or_caps(self):
        original=json.dumps(self.report,sort_keys=True)
        selected,plan=self.plan()
        self.assertEqual(len(selected['proposals']),10)
        self.assertEqual({r['ticker'] for r in selected['proposals']},{f'F{i:03d}.NS' for i in range(68,78)})
        self.assertEqual(plan['source_proposals'],78)
        self.assertEqual(len(plan['deferred_buy_tickers']),68)
        self.assertEqual(ov.MAX_ACTIONS,30)
        self.assertEqual(self.state['overnight_risk_policy']['max_positions'],10)
        self.assertEqual(json.dumps(self.report,sort_keys=True),original)
        _,_,actions=ov._report_actions(selected,'positional',self.state,SIGNAL_TIME,root=self.root)
        self.assertEqual(len(actions),10)

    def test_invalid_deferred_source_is_not_hidden_by_selection(self):
        self.report['source_quality']['F000.NS']['corporate_actions_verified']=True
        with self.assertRaisesRegex(ov.OvernightError,'UNVERIFIED_RESEARCH_SOURCE_QUALITY'):
            self.plan()

    def test_duplicate_across_chunks_and_missing_rank_fail_closed(self):
        original=copy.deepcopy(self.report)
        self.report['proposals'][-1]['ticker']='F000.NS'
        with self.assertRaisesRegex(ov.OvernightError,'DUPLICATE'):
            self.plan()
        self.report=original;self.report['ranked'][0].pop('rank')
        with self.assertRaisesRegex(ov.OvernightError,'RANKING_UNVERIFIED'):
            self.plan()

    def test_existing_holdings_and_pending_buys_reduce_available_slots(self):
        self.state['positions']=[{'ticker':f'HELD{i}.NS','quantity':1} for i in range(8)]
        self.state['orders']=[{'ticker':'PENDING.NS','side':'BUY','status':'PENDING'}]
        selected,plan=self.plan()
        self.assertEqual(len(selected['proposals']),1)
        self.assertEqual(plan['available_new_slots'],1)

    def test_sells_and_resizes_are_kept_and_staging_creates_no_order_or_fill(self):
        row=self.report['proposals'][0]
        row.update(action='SELL',held_shares=1,target_shares=0,change_shares=-1)
        self.state['positions']=[{'ticker':row['ticker'],'quantity':1}]
        selected,plan=self.plan()
        self.assertIn(row,selected['proposals'])
        self.assertEqual(len(selected['proposals']),11)
        self.state=json.loads(ov._path(self.root,'positional').read_bytes())
        self.report['proposals'][0].update(action='BUY',held_shares=0,target_shares=1,change_shares=1)
        approved={row['ticker']:'fixture-isin' for row in self.report['proposals']}
        with patch('india_trader.nifty500_universe.current_nifty500_master',return_value=approved):
            result=ov.stage(self.root,'positional',self.report,now=SIGNAL_TIME)
        saved=json.loads(ov._path(self.root,'positional').read_bytes())
        self.assertEqual(result['status'],'STAGED')
        self.assertEqual(len(saved['overnight_batches'][0]['actions']),10)
        self.assertEqual(saved['overnight_batches'][0]['staging_plan']['source_proposals'],78)
        self.assertEqual(saved['orders'],[]);self.assertEqual(saved['events'],[])
        self.assertEqual(saved['cash_inr'],200000)
        restarted=ov._load(ov._path(self.root,'positional'),'positional')
        self.assertEqual(restarted['overnight_batches'][0]['staging_plan'],saved['overnight_batches'][0]['staging_plan'])

    def test_large_input_and_modified_risk_policy_are_rejected(self):
        original=copy.deepcopy(self.report)
        self.report['proposals']*=13
        with self.assertRaisesRegex(ov.OvernightError,'INVALID_RESEARCH_ACTION_COUNT'):
            self.plan()
        self.report=original;self.state['overnight_risk_policy']['max_positions']=100
        with self.assertRaises(ov.OvernightError):self.plan()


if __name__=='__main__':unittest.main()
