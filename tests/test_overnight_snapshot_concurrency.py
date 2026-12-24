"""Dashboard snapshots stay available during protective writers; no safety bypass."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from india_trader import overnight_paper as ov,paper_lifecycle as lifecycle
from india_trader.json_snapshot import load_json_snapshot,snapshot_handle,replace_snapshot


class OvernightSnapshotConcurrencyTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        for strategy in ['swing','positional']:ov.initialize(self.root,strategy,200000)

    def test_dashboard_reads_both_accounts_while_writers_hold_exclusive_locks(self):
        for strategy in ['swing','positional']:
            with self.subTest(strategy=strategy):
                path=ov._path(self.root,strategy);before=path.read_bytes()
                with lifecycle._state_lock(path):
                    view=ov.overview(self.root,strategy)
                    self.assertEqual(view['accounting']['balance']['status'],'BALANCED')
                    self.assertEqual(view['accounting']['balance']['cash_inr'],200000)
                    with self.assertRaises(lifecycle.LifecycleError):
                        with lifecycle._state_lock(path):pass
                self.assertEqual(path.read_bytes(),before)

    def test_policy_tampering_is_still_rejected_during_writer_activity(self):
        path=ov._path(self.root,'swing');doc=json.loads(path.read_text());doc['overnight_risk_policy']['max_positions']=999;path.write_text(json.dumps(doc));before=path.read_bytes()
        with lifecycle._state_lock(path):
            with self.assertRaisesRegex(ov.OvernightError,'OVERNIGHT_ASSUMPTIONS_CHANGED'):ov.overview(self.root,'swing')
        self.assertEqual(path.read_bytes(),before)

    def test_corrupt_ledger_never_falls_back_to_previous_good_view(self):
        path=ov._path(self.root,'swing');ov.overview(self.root,'swing');path.write_text('{broken')
        with lifecycle._state_lock(path):
            with self.assertRaisesRegex(ov.OvernightError,'INVALID_OVERNIGHT_LEDGER'):ov.overview(self.root,'swing')
        self.assertEqual(path.read_text(),'{broken')

    def test_one_document_is_validated_even_if_file_is_replaced_during_validation(self):
        other=self.root/'other';ov.initialize(other,'swing',300000);replacement=ov._path(other,'swing').read_bytes();path=ov._path(self.root,'swing')
        real=lifecycle._validated_state
        def replace_then_validate(document,cfg):
            temp=path.with_suffix('.new');temp.write_bytes(replacement);os.replace(temp,path)
            return real(document,cfg)
        with patch.object(ov,'_validated_state',side_effect=replace_then_validate) as validator:
            old=ov.overview(self.root,'swing')
        self.assertEqual(validator.call_count,1)
        self.assertEqual(old['accounting']['balance']['cash_inr'],200000)
        self.assertEqual(ov.overview(self.root,'swing')['accounting']['balance']['cash_inr'],300000)
        self.assertEqual(path.read_bytes(),replacement)

    def test_open_snapshot_is_one_generation_and_read_handles_are_closed(self):
        path=self.root/'snapshot.json';path.write_bytes(b'{"generation":1}');new=path.with_suffix('.new');new.write_bytes(b'{"generation":2}')
        with snapshot_handle(path) as stream:
            if os.name!='nt':os.replace(new,path)
            self.assertEqual(json.loads(stream.read()),{'generation':1})
        if os.name=='nt':os.replace(new,path)
        self.assertEqual(load_json_snapshot(path),{'generation':2})

    def test_snapshot_rejects_arrays_and_oversized_documents(self):
        path=self.root/'bad.json'
        for data,limit in [(b'[]',100),(b'{"value":"too long"}',4),('{}'.encode('utf-16'),100),(b'\xef\xbb\xbf{}',100)]:
            path.write_bytes(data)
            with self.assertRaises(ValueError):load_json_snapshot(path,maximum=limit)

    def test_snapshot_refuses_symlink(self):
        original=self.root/'original.json';original.write_text('{}');link=self.root/'link.json'
        try:link.symlink_to(original)
        except OSError:self.skipTest('Windows symlink privilege unavailable')
        with self.assertRaises(ValueError):load_json_snapshot(link)

    def test_stale_quote_rules_are_unchanged_during_writer_activity(self):
        from tests.test_swing_market_hours import SwingProtectionTests,TapeFeed,NOW
        from india_trader.swing_protection import once
        from datetime import timedelta
        fixture=SwingProtectionTests('test_stop_breach_executes_without_ai_and_uses_bid_below_stop');fixture.setUp();self.addCleanup(fixture.doCleanups)
        position=fixture._state()['positions'][0];once(fixture.root,now=NOW,manager=TapeFeed(NOW,float(position['average_cost_inr'])))
        with lifecycle._state_lock(ov._path(fixture.root,'swing')):
            view=ov.overview(fixture.root,'swing',now=NOW+timedelta(seconds=31))
        row=view['swing_protected_positions'][0]
        self.assertNotEqual(row['market_mark_status'],'FRESH');self.assertIsNone(row['market_price_inr']);self.assertIsNone(row['unrealized_mark_pnl_inr'])

    def test_windows_sharing_retry_preserves_old_snapshot_until_commit(self):
        source=self.root/'new.json';target=self.root/'old.json';source.write_text('{"generation":2}');target.write_text('{"generation":1}')
        real=os.replace;calls=[]
        def intermittent(a,b):
            calls.append(1)
            if len(calls)==1:
                self.assertEqual(json.loads(target.read_text()),{'generation':1})
                error=PermissionError('synthetic Windows sharing violation');error.winerror=32;raise error
            return real(a,b)
        with patch('india_trader.json_snapshot.os.replace',side_effect=intermittent),patch('india_trader.json_snapshot.time.sleep'):
            replace_snapshot(source,target)
        self.assertEqual(len(calls),2);self.assertEqual(json.loads(target.read_text()),{'generation':2})

    def test_persistent_sharing_failure_never_discards_authoritative_ledger(self):
        path=ov._path(self.root,'swing');before=path.read_bytes();document=ov._load(path,'swing')
        error=PermissionError('synthetic persistent Windows sharing violation');error.winerror=32
        with patch('india_trader.json_snapshot.os.replace',side_effect=error) as replace,patch('india_trader.json_snapshot.time.sleep'):
            with self.assertRaises(PermissionError):lifecycle._save(path,document)
        self.assertEqual(replace.call_count,5);self.assertEqual(path.read_bytes(),before)
        self.assertEqual(list(path.parent.glob('*.tmp')),[])
