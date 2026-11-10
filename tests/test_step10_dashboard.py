"""Step 10 verified dashboard contract: archived exploratory runs never claim acceptance."""
from __future__ import annotations

from tests.nifty500_fixture import allow_synthetic_nifty500
from copy import deepcopy
from datetime import datetime
import importlib.util
import json
from pathlib import Path
import shutil
import tempfile
import unittest

from india_trader import overnight_backtest,overnight_paper
from india_trader.web_dashboard import snapshot
from india_trader.core import IST
from tests.test_step10_backtest import sample_tape


class Step10DashboardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from unittest.mock import patch
        from tests.nifty500_fixture import SyntheticApproval
        with patch("india_trader.nifty500_universe.current_nifty500_master",
                   return_value=SyntheticApproval()):
            cls.report=overnight_backtest.evaluate(
                sample_tape(),"swing",folds=2,holdout_sessions=10)

    def setUp(self):
        allow_synthetic_nifty500(self)
        tmp=tempfile.TemporaryDirectory(prefix="step10-dashboard-")
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        (self.root/"examples").mkdir()
        examples=Path(__file__).resolve().parents[1]/"examples"
        for name in ("paper_lifecycle_config.json","ai_committee_config.json"):
            shutil.copyfile(examples/name,self.root/"examples"/name)
        overnight_paper.initialize(self.root,"swing",500000,
                    now=datetime(2026,11,3,19,tzinfo=IST))
        self.path=self.root/"trader/state/overnight/backtests/swing.json"
        self.path.parent.mkdir(parents=True,exist_ok=True)
        self.path.write_text(json.dumps(self.report,allow_nan=False),
                             encoding="utf-8")

    def test_01_existing_dashboard_shows_uncertified_results_and_holdings(self):
        value=snapshot(self.root,datetime(2026,11,3,20,tzinfo=IST))
        self.assertEqual(value["overnight"]["swing"]["status"],"ACTIVE")
        research=value["overnight"]["swing"]["backtest"]
        self.assertEqual(research["status"],"REPLAY_COMPLETE_UNCERTIFIED")
        self.assertEqual(research["acceptance"],"NOT_ACCEPTED")
        self.assertEqual(len(research["folds"]),2)
        self.assertEqual(len(research["curve"]),20)
        self.assertIsInstance(research["oos"]["test_sessions"],int)
        self.assertFalse(value["summary"]["ledger_started"])
        self.assertEqual(value["health"]["errors"],[])

    def test_02_unverified_backtest_cannot_upgrade_to_accepted(self):
        forged=deepcopy(self.report)
        forged["acceptance"]="ACCEPTED"
        self.path.write_text(json.dumps(forged))
        observed=snapshot(self.root,datetime(2026,11,3,20,tzinfo=IST))
        self.assertEqual(observed["overnight"]["swing"]["backtest"]["status"],
                         "NOT_VERIFIED")
        self.assertTrue(any("swing backtest:" in x
                            for x in observed["health"]["errors"]))

    def test_03_forged_finite_metrics_cannot_pass(self):
        forged=deepcopy(self.report)
        forged["walk_forward"][0]["metrics"]["return_pct"]=float("nan")
        self.path.write_text(json.dumps(forged),encoding="utf-8")
        observed=snapshot(self.root,datetime(2026,11,3,20,tzinfo=IST))
        self.assertEqual(observed["overnight"]["swing"]["backtest"]["status"],
                         "NOT_VERIFIED")
        self.assertTrue(observed["health"]["errors"])

    def test_04_cannot_inject_live_orders_through_backtest_report(self):
        forged=deepcopy(self.report)
        forged["orders_possible"]=True
        self.path.write_text(json.dumps(forged))
        observed=snapshot(self.root,datetime(2026,11,3,20,tzinfo=IST))
        self.assertEqual(observed["overnight"]["swing"]["backtest"]["status"],
                         "NOT_VERIFIED")
        self.assertFalse(observed["overnight"]["swing"]["orders_possible"])

    def test_05_dashboard_backtest_does_not_mutate_swing_paper_ledger(self):
        state=overnight_paper._path(self.root,"swing")
        initial=state.read_bytes()
        snapshot(self.root,datetime(2026,11,3,20,tzinfo=IST))
        self.assertEqual(state.read_bytes(),initial)


@unittest.skipUnless(importlib.util.find_spec("fastapi") and
                     importlib.util.find_spec("httpx"),
                     "Optional web packages unavailable")
class Step10APIAuthenticationTests(Step10DashboardTests):
    def test_06_review_requires_existing_bearer_auth(self):
        from fastapi.testclient import TestClient
        from india_trader.web_api import create_app
        token="step-ten-private-dashboard-token-key-1234"
        api=create_app(root=self.root,token=token,
                       frontend_dist=self.root/"does-not-exist")
        with TestClient(api) as client:
            denied=client.get("/api/overnight/swing")
            self.assertEqual(denied.status_code,401)
            passed=client.get("/api/overnight/swing",headers={
                "Authorization":"Bearer "+token})
            self.assertEqual(passed.status_code,200)
            self.assertEqual(passed.json()["backtest"]["acceptance"],"NOT_ACCEPTED")
            self.assertNotIn(token,passed.text)


if __name__=="__main__":
    unittest.main()
