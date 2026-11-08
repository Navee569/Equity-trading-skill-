"""Step 9 AI1–AI4 veto, zero-call boundaries, authentication and settings tests."""
from __future__ import annotations
import copy
from datetime import datetime
import importlib.util
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from india_trader.core import IST
from india_trader import overnight_ai, overnight_settings
from india_trader import overnight_paper, overnight_automation
from india_trader.web_dashboard import snapshot
from india_trader.web_settings import load_settings, save_settings
from tests.test_step8_overnight import swing_report, positional_report, NAME, SIGNAL_TIME


class FakeReviewAdapter:
    def __init__(self, decision="REJECT", error=None):
        self.calls=[]
        self.decision=decision
        self.error=error

    def invoke(self,spec,prompt,schema,max_answer_chars):
        self.calls.append(spec["id"])
        if self.error:
            raise self.error
        payload=json.loads(prompt[prompt.index("{"):])
        phase=payload["phase"]
        content=payload["payload"]
        evidence=content["evidence"] if phase=="final_judgment" else content
        candidates=evidence["candidates"]
        if spec["id"]=="AI4":
            answers=[{"candidate_id":c["candidate_id"],
                      "outcome":self.decision,
                      "rank":1 if self.decision=="SELECT" else 0,
                      "score":70 if self.decision=="SELECT" else 0,
                      "reasoning":"Veto-only assessment from supplied completed-EOD evidence.",
                      "evidence_ids":["MARKET_"+c["candidate_id"]],
                      "risk_concerns":["Unverified corporate-action adjustment"],
                      "entry_conditions":["Next-session verified paper risk gates"],
                      "valid_for_seconds":120} for c in candidates]
            answer={"overall_reasoning":"Only the original deterministic strategy can propose buys.",
                    "decisions":answers}
        else:
            answer={"analyst_id":spec["id"],"phase":phase,
                "assessments":[{"candidate_id":c["candidate_id"],
                    "stance":"UNCERTAIN","reasoning":"Source adjustment unverified",
                    "evidence_ids":["MARKET_"+c["candidate_id"]],
                    "risk_concerns":["Potential gap risk"],"challenges":[],
                    "confidence":0.4} for c in candidates]}
        return {"answer":answer,"usage":{
            "input_tokens":35,"output_tokens":25,
            "source":"PROVIDER","quota":None}}


class AIAndWebStep9(unittest.TestCase):
    def test_midnight_completed_session_veto_select_and_reject(self):
        midnight=datetime(2026,11,4,0,30,tzinfo=IST)
        for outcome, expected in (("SELECT",1),("REJECT",0)):
            with self.subTest(outcome=outcome):
                adapter=FakeReviewAdapter(outcome)
                report,status=overnight_ai.veto_buys(
                    self.root,"swing",self.sreport,now=midnight,
                    adapter=adapter)
                self.assertEqual(len(report["signals"]),expected)
                self.assertGreater(len(adapter.calls),0)
                (self.root/overnight_ai.ROOT_STATE).unlink(missing_ok=True)

    def setUp(self):
        tmp=tempfile.TemporaryDirectory(prefix="step9ai-",dir=Path.cwd())
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        (self.root/"examples").mkdir()
        example=Path(__file__).resolve().parents[1]/"examples"
        for f in ("ai_committee_config.json","paper_lifecycle_config.json"):
            shutil.copyfile(example/f,self.root/"examples"/f)
        self.sreport=swing_report()
        self.preport=positional_report()

    def test_01_ai_disabled_if_there_are_no_new_buys(self):
        feed=copy.deepcopy(self.sreport)
        feed["signals"]=[]
        adapter=FakeReviewAdapter()
        out,status=overnight_ai.veto_buys(self.root,"swing",feed,
                                           now=SIGNAL_TIME,adapter=adapter)
        self.assertEqual(status["status"],"NO_BUY_CANDIDATES_NO_AI_CALL")
        self.assertEqual(adapter.calls,[])
        self.assertFalse((self.root/overnight_ai.ROOT_STATE).exists())
        self.assertEqual(out["signals"],[])

    def test_02_existing_ai_models_are_invoked_in_order_and_can_reject(self):
        adapter=FakeReviewAdapter("REJECT")
        output,status=overnight_ai.veto_buys(self.root,"swing",self.sreport,
                                             now=SIGNAL_TIME,adapter=adapter)
        self.assertEqual(status["status"],"AI4_VETO_COMPLETE")
        self.assertEqual(adapter.calls[-1],"AI4")
        self.assertTrue(all(x.startswith("AI") for x in adapter.calls))
        self.assertEqual(output["signals"],[])
        self.assertTrue(self.sreport["signals"])

    def test_03_ai4_selection_does_not_change_original_idea(self):
        adapter=FakeReviewAdapter("SELECT")
        output,status=overnight_ai.veto_buys(self.root,"swing",self.sreport,
                                             now=SIGNAL_TIME,adapter=adapter)
        self.assertEqual(status["status"],"AI4_VETO_COMPLETE")
        self.assertEqual(output["signals"],self.sreport["signals"])
        self.assertFalse(output["orders_possible"])
        self.assertFalse(output["signals"][0]["entry_ready"])

    def test_04_cached_same_day_veto_uses_zero_additional_api_calls(self):
        adapter=FakeReviewAdapter("SELECT")
        first,_=overnight_ai.veto_buys(self.root,"swing",self.sreport,
                                       now=SIGNAL_TIME,adapter=adapter)
        used=len(adapter.calls)
        second,status=overnight_ai.veto_buys(self.root,"swing",self.sreport,
                                              now=SIGNAL_TIME,adapter=adapter)
        self.assertEqual(len(adapter.calls),used)
        self.assertEqual(status["status"],"CACHED_AI4_VETO")
        self.assertEqual(first["signals"],second["signals"])

    def test_05_no_go_ahead_without_judge_or_model(self):
        from india_trader.ai_provider import AIProviderError
        adapter=FakeReviewAdapter(error=AIProviderError("AI_RATE_LIMIT"))
        result,status=overnight_ai.veto_buys(self.root,"swing",self.sreport,
                                             now=SIGNAL_TIME,adapter=adapter)
        self.assertEqual(result["signals"],[])
        self.assertEqual(status["status"],"AI_UNAVAILABLE_NO_NEW_BUYS")
        self.assertGreater(len(adapter.calls),0)

    def test_06_existing_model_daily_call_cap_applies_to_eod_usage(self):
        path=self.root/"trader/settings/ai_committee.json"
        path.parent.mkdir(parents=True)
        config=json.loads((self.root/"examples/ai_committee_config.json").read_text())
        config["max_calls_per_day"]=2
        path.write_text(json.dumps(config))
        from india_trader.ai_committee import _blank_state, _save
        usage_path=self.root/overnight_ai.ROOT_STATE
        state=_blank_state(SIGNAL_TIME.date().isoformat())
        state["usage"]["calls"]=2
        _save(usage_path,state)
        adapter=FakeReviewAdapter("SELECT")
        filtered,status=overnight_ai.veto_buys(self.root,"swing",self.sreport,
                                               now=SIGNAL_TIME,adapter=adapter)
        self.assertEqual(filtered["signals"],[])
        self.assertEqual(status["status"],"AI_UNAVAILABLE_NO_NEW_BUYS")
        self.assertEqual(adapter.calls,[])
        self.assertEqual(json.loads(usage_path.read_text())["usage"]["calls"],2)

    def test_07_malformed_actions_rejected_before_ai_usage(self):
        bad=copy.deepcopy(self.sreport)
        bad["signals"]=["not-a-dict"]
        adapter=FakeReviewAdapter()
        with self.assertRaises(ValueError):
            overnight_ai.veto_buys(self.root,"swing",bad,
                                   now=SIGNAL_TIME,adapter=adapter)
        self.assertFalse(adapter.calls)

    def test_08_positional_exit_proposals_are_not_ai_vetoed(self):
        modified=copy.deepcopy(self.preport)
        modified["proposals"]=[{"action":"SELL","ticker":NAME,
            "orders_possible":False,"entry_ready":False}]
        adapter=FakeReviewAdapter()
        result,status=overnight_ai.veto_buys(self.root,"positional",modified,
                                             now=SIGNAL_TIME,adapter=adapter)
        self.assertEqual(result["proposals"],modified["proposals"])
        self.assertEqual(adapter.calls,[])
        self.assertEqual(status["status"],"NO_BUY_CANDIDATES_NO_AI_CALL")

    def test_09_positional_buys_require_explicit_ai4_select(self):
        adapter=FakeReviewAdapter("REJECT")
        result,_=overnight_ai.veto_buys(self.root,"positional",self.preport,
                                        now=SIGNAL_TIME,adapter=adapter)
        self.assertFalse([p for p in result["proposals"] if p["action"]=="BUY"])
        self.assertFalse(result["orders_possible"])

    def test_10_ai_fails_closed_when_more_than_allowed_batch(self):
        feed=copy.deepcopy(self.sreport)
        feed["signals"]=feed["signals"]*6
        filtered,status=overnight_ai.veto_buys(self.root,"swing",feed,
                          now=SIGNAL_TIME,adapter=FakeReviewAdapter("SELECT"))
        self.assertEqual(filtered["signals"],[])
        self.assertEqual(status["status"],"AI_CANDIDATE_BATCH_LIMIT")

    def test_11_ai_usage_is_persisted_with_no_credentials(self):
        adapter=FakeReviewAdapter("REJECT")
        overnight_ai.veto_buys(self.root,"swing",self.sreport,now=SIGNAL_TIME,
                                adapter=adapter)
        doc=json.loads((self.root/overnight_ai.ROOT_STATE).read_text())
        self.assertGreater(doc["usage"]["calls"],0)
        self.assertEqual(doc["day"],"2026-11-03")
        self.assertFalse(doc["orders_possible"])
        self.assertNotIn("api_key",json.dumps(doc).lower())

    def test_12_ai_cannot_authorize_rejected_source_capital_or_broker_order(self):
        bad=copy.deepcopy(self.sreport)
        bad["orders_possible"]=True
        with self.assertRaises(ValueError):
            overnight_ai.veto_buys(self.root,"swing",bad,now=SIGNAL_TIME,
                                    adapter=FakeReviewAdapter("SELECT"))

    def test_13_dashboard_includes_overnight_setting_defaults_and_two_modes(self):
        doc=snapshot(self.root,SIGNAL_TIME)
        self.assertEqual(set(doc["overnight"]),{"swing","positional"})
        self.assertTrue(doc["settings"]["overnight"]["automation_enabled"])
        self.assertTrue(doc["settings"]["overnight"]["universe_enabled"])
        self.assertTrue(doc["settings"]["overnight"]["swing"]["enabled"])
        self.assertTrue(doc["settings"]["overnight"]["positional"]["enabled"])
        self.assertFalse(doc["settings"]["overnight"]["ai_veto_enabled"])
        self.assertEqual(doc["overnight"]["swing"]["backtest"]["status"],"NOT_VERIFIED")
        self.assertFalse(doc["overnight"]["positional"]["orders_possible"])

    def test_14_credential_strings_are_never_permitted_in_saved_settings(self):
        original=load_settings(self.root,"overnight")
        bad={**original,"broker_access_token":"do-not-store"}
        with self.assertRaises(ValueError):
            save_settings(self.root,"overnight",bad)
        self.assertFalse((self.root/"trader/settings/overnight_automation.json").exists())


@unittest.skipUnless(importlib.util.find_spec("fastapi") and
                     importlib.util.find_spec("httpx"),
                     "Optional authenticated web test dependencies missing")
class OvernightAPITests(AIAndWebStep9):
    def _client(self):
        from fastapi.testclient import TestClient
        from india_trader.web_api import create_app
        token="step-nine-private-paper-ui-key-at-least-24"
        return TestClient(create_app(root=self.root,token=token,
                    frontend_dist=self.root/"missing")),{"Authorization":"Bearer "+token}

    def test_15_overnight_api_requires_existing_auth(self):
        client,auth=self._client()
        with client:
            self.assertEqual(client.get("/api/overnight/swing").status_code,401)
            self.assertEqual(client.post("/api/overnight/swing/init",json={
                "confirmation":"CREATE OVERNIGHT PAPER ACCOUNT",
                "initial_capital_inr":100000}).status_code,401)
            self.assertEqual(client.get("/api/overnight/swing",headers=auth).status_code,200)

    def test_16_valid_explicit_account_initialization_is_idempotent(self):
        client,auth=self._client()
        data={"confirmation":"CREATE OVERNIGHT PAPER ACCOUNT",
              "initial_capital_inr":500000}
        with client:
            a=client.post("/api/overnight/swing/init",headers=auth,json=data)
            b=client.post("/api/overnight/swing/init",headers=auth,json=data)
            self.assertEqual(a.status_code,200)
            self.assertEqual(a.json()["status"],"INITIALIZED")
            self.assertEqual(b.json()["status"],"ALREADY_INITIALIZED")
            self.assertFalse(b.json()["orders_possible"])

    def test_17_cannot_reset_account_or_submit_fake_confirmation(self):
        client,auth=self._client()
        with client:
            wrong=client.post("/api/overnight/swing/init",headers=auth,json={
                "confirmation":"REAL_TRADE","initial_capital_inr":10000})
            self.assertEqual(wrong.status_code,400)
            valid={"confirmation":"CREATE OVERNIGHT PAPER ACCOUNT",
                   "initial_capital_inr":10000}
            self.assertEqual(client.post("/api/overnight/swing/init",headers=auth,
                                         json=valid).status_code,200)
            valid["initial_capital_inr"]=20000
            self.assertEqual(client.post("/api/overnight/swing/init",headers=auth,
                                         json=valid).status_code,400)

    def test_18_unknown_mode_cannot_create_paper_account(self):
        client,auth=self._client()
        with client:
            self.assertEqual(client.post("/api/overnight/../../escape/init",
                                        headers=auth,json={}).status_code,404)
            self.assertEqual(client.get("/api/overnight/futures",headers=auth).status_code,404)

    def test_19_overnight_settings_are_auth_protected_and_persist(self):
        client,auth=self._client()
        config=overnight_settings.load(self.root)
        config["automation_enabled"]=True
        with client:
            self.assertEqual(client.put("/api/settings/overnight",json=config).status_code,401)
            response=client.put("/api/settings/overnight",headers=auth,json=config)
            self.assertEqual(response.status_code,200)
            self.assertTrue(load_settings(self.root,"overnight")["automation_enabled"])
            self.assertNotIn("access_token",response.text)

    def test_20_cancel_endpoint_requires_explicit_auth_and_valid_payload(self):
        client,auth=self._client()
        with client:
            self.assertEqual(client.post("/api/overnight/swing/cancel",json={}).status_code,401)
            bad=client.post("/api/overnight/swing/cancel",headers=auth,
                            json={"batch_id":"../ledger","reason":"USER_WITHDREW"})
            self.assertEqual(bad.status_code,400)

    def test_21_initial_account_can_be_read_from_overview_without_secrets(self):
        client,auth=self._client()
        with client:
            client.post("/api/overnight/positional/init",headers=auth,json={
                "confirmation":"CREATE OVERNIGHT PAPER ACCOUNT",
                "initial_capital_inr":450000})
            detail=client.get("/api/overnight/positional",headers=auth)
            self.assertEqual(detail.json()["status"],"ACTIVE")
            self.assertFalse(detail.json()["orders_possible"])
            overview=client.get("/api/overview",headers=auth).json()
            self.assertEqual(overview["overnight"]["positional"]["status"],"ACTIVE")
            self.assertFalse(overview["overnight"]["swing"]["orders_possible"])

    def test_22_settings_bad_schema_returns_400_does_not_mutate(self):
        client,auth=self._client()
        clean=overnight_settings.load(self.root)
        corrupt={**clean,"ai_veto_enabled":"yes"}
        with client:
            response=client.put("/api/settings/overnight",headers=auth,json=corrupt)
            self.assertEqual(response.status_code,400)
            self.assertEqual(overnight_settings.load(self.root),clean)

    def test_23_shared_eod_ai_budget_counts_prior_intraday_usage(self):
        from india_trader.ai_committee import _blank_state, _save
        config=json.loads((self.root/"examples/ai_committee_config.json").read_text())
        intraday=_blank_state(SIGNAL_TIME.date().isoformat())
        intraday["usage"]["calls"]=config["max_calls_per_day"]
        path=self.root/"trader/state/ai-committee.json"
        _save(path,intraday)
        adapter=FakeReviewAdapter("SELECT")
        report,status=overnight_ai.veto_buys(
            self.root,"swing",self.sreport,now=SIGNAL_TIME,adapter=adapter)
        self.assertEqual(report["signals"],[])
        self.assertEqual(status["status"],"COMBINED_AI_USAGE_BUDGET_EXHAUSTED")
        self.assertEqual(adapter.calls,[])
        self.assertEqual(json.loads(path.read_text())["usage"]["calls"],
                         config["max_calls_per_day"])

    def test_24_eod_ai_refuses_market_hours_and_weekend_even_with_buys(self):
        intraday=SIGNAL_TIME.replace(hour=14)
        saturday=SIGNAL_TIME.replace(day=7)
        for clock in (intraday,saturday):
            with self.subTest(clock=clock):
                with self.assertRaises(ValueError):
                    overnight_ai.veto_buys(self.root,"swing",self.sreport,
                                           now=clock,adapter=FakeReviewAdapter())
