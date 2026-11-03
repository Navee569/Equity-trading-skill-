"""Step 10: prove archive-to-tape conversion never upgrades Step7's evidence."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime,time
import json
from pathlib import Path
import tempfile
import unittest

import pandas as pd

from india_trader import backtest_archive,overnight_backtest,research_history
from india_trader.core import IST
from tests.test_step10_backtest import sample_tape


class ArchiveTapeTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(prefix="backtest-archive-")
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.archive=self.root/"archive"
        self.store=research_history.ResearchArchive(self.archive)
        self.raw=sample_tape()
        self.day=self.raw["history"]["^NSEI"][-1]["date"]
        self.at=datetime.combine(datetime.fromisoformat(self.day).date(),
                                 time(19,0),IST)
        def ingest(name,rows,benchmark=False):
            frame=pd.DataFrame(rows)
            frame.index=pd.to_datetime(frame.pop("date"))
            return self.store.capture_daily(name,frame,self.day,{
                "recent_provider":"NSE","history_provider":"YAHOO",
                "recent_bars":70,"verified_overlap":0,
                "latest_date":self.day,"bars":len(frame),
                "corporate_actions_verified":False},
                observed_at=self.at,benchmark=benchmark)["snapshot_id"]
        self.index_id=ingest("^NSEI",self.raw["history"]["^NSEI"],True)
        self.stock_id=ingest("TEST.NS",self.raw["history"]["TEST.NS"])
        self.members_id=self.store.capture_universe(["TEST.NS"],
                        universe_kind="CUSTOM_NSE_EQ",effective_date=self.day,
                        source="Step7 observed NSE equity universe fixture",
                        observed_at=self.at)["snapshot_id"]

    def test_01_reuses_original_step7_content_addressed_snapshots(self):
        result=backtest_archive.archive_tape(self.archive,self.members_id,
                             self.index_id,{"TEST.NS":self.stock_id})
        replay=overnight_backtest.ReplayTape(result)
        self.assertEqual(len(replay.sessions),325)
        self.assertEqual(result["membership_policy"],"RETROSPECTIVE_STATIC")
        self.assertEqual(result["price_policy"],"RAW_UNVERIFIED")
        self.assertIn("STATIC_MEMBERSHIP_SURVIVORSHIP_BIAS",replay.audit_failures)

    def test_02_cannot_upgrade_corporate_action_pit_provenance(self):
        result=backtest_archive.archive_tape(self.archive,self.members_id,
                             self.index_id,{"TEST.NS":self.stock_id})
        verdict=overnight_backtest.evaluate(result,"swing",folds=2,holdout_sessions=10)
        self.assertEqual(verdict["acceptance"],"NOT_ACCEPTED")
        self.assertFalse(verdict["historical_corporate_actions_verified"])
        self.assertFalse(verdict["source_provenance_independently_verified"])

    def test_03_wrong_stock_snapshot_is_rejected(self):
        with self.assertRaises(ValueError):
            backtest_archive.archive_tape(self.archive,self.members_id,
                              self.index_id,{"OTHER.NS":self.stock_id})
        with self.assertRaises(ValueError):
            backtest_archive.archive_tape(self.archive,self.members_id,
                              self.index_id,{"TEST.NS":self.index_id})

    def test_04_missing_archive_or_tampered_digest_cannot_be_used(self):
        file=self.archive/(self.stock_id+".json")
        file.write_bytes(file.read_bytes()+b"tampered")
        with self.assertRaises(research_history.ProvenanceError):
            backtest_archive.archive_tape(self.archive,self.members_id,
                              self.index_id,{"TEST.NS":self.stock_id})

    def test_05_cli_writes_local_tape_without_mutating_archive(self):
        mapping=self.root/"stocks.json"
        mapping.write_text(json.dumps({"TEST.NS":self.stock_id}))
        output=self.root/"step10.tape.json"
        original=(self.archive/(self.stock_id+".json")).read_bytes()
        result=backtest_archive.main([
            "--archive-dir",str(self.archive),
            "--universe-id",self.members_id,
            "--benchmark-id",self.index_id,
            "--stocks-json",str(mapping),
            "--out",str(output)])
        self.assertEqual(result,0)
        self.assertIsNotNone(overnight_backtest.ReplayTape(json.loads(
            output.read_text())))
        self.assertEqual((self.archive/(self.stock_id+".json")).read_bytes(),
                         original)
        self.assertEqual(backtest_archive.main([
            "--archive-dir",str(self.archive),
            "--universe-id",self.members_id,
            "--benchmark-id",self.index_id,
            "--stocks-json",str(mapping),
            "--out",str(output)]),2)

    def test_06_archive_builder_cannot_overwrite_paper_ledger(self):
        mapping=self.root/"stocks.json"
        mapping.write_text(json.dumps({"TEST.NS":self.stock_id}))
        target=self.root/"ledger.json"
        target.write_text("DO_NOT_CHANGE")
        self.assertEqual(backtest_archive.main([
            "--archive-dir",str(self.archive),
            "--universe-id",self.members_id,
            "--benchmark-id",self.index_id,
            "--stocks-json",str(mapping),
            "--out",str(target)]),2)
        self.assertEqual(target.read_text(),"DO_NOT_CHANGE")


if __name__=="__main__":
    unittest.main()
