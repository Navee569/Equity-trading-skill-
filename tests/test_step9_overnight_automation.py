"""Step 9: EOD automation, shared coordination and protective monitoring tests."""
from __future__ import annotations
import copy
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from tests.nifty500_fixture import allow_synthetic_nifty500
from india_trader.core import IST
from india_trader import overnight_automation as runner
from india_trader import overnight_settings as settings
from india_trader import overnight_paper as account
from india_trader import swing_scan
from india_trader.entry_control import control_path, set_control
from india_trader.orchestrator import step, claim, finish
from india_trader.web_settings import load_settings, save_settings
from india_trader.web_dashboard import snapshot as web_snapshot
from india_trader.deployment import _checked_state
from tests.test_step8_overnight import (
    swing_report, positional_report, NAME, SIGNAL_TIME,
    SETTLE_TIME, SECOND_TIME, NextDayFeed,
)
from tests.test_step5_swing_daily import FakeManager as SwingManager, fetch_source
from tests.test_step6_positional import Manager as PosManager, historical_source

class Step9Automation(unittest.TestCase):
    def setUp(self):
        allow_synthetic_nifty500(self)
        tmp=tempfile.TemporaryDirectory(prefix="step9-",dir=Path.cwd())
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        (self.root/"examples").mkdir()
        originals=Path(__file__).resolve().parents[1]/"examples"
        for item in ("paper_lifecycle_config.json","ai_committee_config.json"):
            shutil.copyfile(originals/item,self.root/"examples"/item)
        self.cfg=settings.load(self.root)
        self.cfg["automation_enabled"]=True
        # Legacy direct EOD worker cases use the watchlist mode, while the
        # new default full-universe worker is tested separately.
        self.cfg["universe_enabled"]=False
        self.cfg["swing"]={"enabled":True,"symbols":[NAME]}
        self.cfg["positional"]={"enabled":False,"symbols":[NAME],"review_weekday":4}

    def _run(self,at=SIGNAL_TIME,**kwargs):
        return runner.once(self.root,now=at,settings=self.cfg,
            manager=kwargs.pop("manager",SwingManager()),
            history_fetcher=kwargs.pop("history_fetcher",fetch_source()),
            **kwargs)

    def _account(self,mode="swing"):
        account.initialize(self.root,mode,500000,now=SIGNAL_TIME)

    def _batches(self,mode="swing"):
        return account._load(account._path(self.root,mode),mode)["overnight_batches"]

    def test_01_default_swing_positional_auto_and_ai_off_without_implicit_persistence(self):
        loaded=settings.load(self.root)
        self.assertTrue(loaded["automation_enabled"])
        self.assertTrue(loaded["universe_enabled"])
        self.assertTrue(loaded["swing"]["enabled"])
        self.assertTrue(loaded["positional"]["enabled"])
        self.assertFalse(loaded["ai_veto_enabled"])
        self.assertTrue(loaded["monitor_stops"])
        # Turning scanning on by default must NEVER manufacture accounts,
        # staged orders or simulated BUY fills.
        self.assertFalse((self.root/"trader/settings/overnight_automation.json").exists())
        self.assertFalse(account._path(self.root,"swing").exists())
        self.assertFalse(account._path(self.root,"positional").exists())

    def test_02_settings_validate_canonical_names_unique_and_bounded(self):
        settings.validate(self.cfg)
        for symbol_list in (["TEST.BO"],["AAPL.US"],[],[NAME]*2,[NAME]*51):
            invalid=copy.deepcopy(self.cfg)
            invalid["swing"]["symbols"]=symbol_list
            with self.subTest(symbol_list=symbol_list[:3]):
                with self.assertRaises(ValueError):
                    settings.validate(invalid)

    def test_03_settings_reject_new_credential_and_invalid_ai_switch(self):
        for field,value in (("api_key","secret"),("ai_veto_enabled","true"),
                            ("automation_enabled",1),("max_report_candidates",51)):
            bad=copy.deepcopy(self.cfg)
            bad[field]=value
            with self.subTest(field=field):
                with self.assertRaises(ValueError):
                    settings.validate(bad)

    def test_04_settings_validation_rejects_weekend_review_day(self):
        for value in (-1,5,True,"Friday"):
            payload=copy.deepcopy(self.cfg)
            payload["positional"]["review_weekday"]=value
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    settings.validate(payload)

    def test_05_save_settings_persist_across_worker_restart(self):
        saved=save_settings(self.root,"overnight",self.cfg)
        self.assertTrue(saved["saved"])
        self.assertTrue(load_settings(self.root,"overnight")["automation_enabled"])
        self.assertEqual(load_settings(self.root,"overnight")["swing"]["symbols"],[NAME])
        self.assertFalse(load_settings(self.root,"overnight")["positional"]["enabled"])

    def test_06_invalid_settings_change_cannot_replace_good_saved_file(self):
        save_settings(self.root,"overnight",self.cfg)
        target=self.root/"trader/settings/overnight_automation.json"
        original=target.read_bytes()
        bad={**self.cfg,"api_token":"secret"}
        with self.assertRaises(ValueError):
            save_settings(self.root,"overnight",bad)
        self.assertEqual(target.read_bytes(),original)

    def test_07_worker_does_not_create_missing_paper_account(self):
        outcome=self._run()
        self.assertEqual(outcome["status"],"OVERNIGHT_ATTENTION_REQUIRED")
        self.assertEqual(outcome["strategies"][0]["status"],"ACCOUNT_NOT_INITIALIZED")
        self.assertFalse(account._path(self.root,"swing").exists())

    def test_08_no_auto_schedule_when_entire_worker_disabled(self):
        self._account()
        disabled={**settings.load(self.root), "automation_enabled": False}
        with patch.object(runner,"_scan",side_effect=AssertionError("scanner used")), \
             patch("india_trader.overnight_ai.veto_buys",side_effect=AssertionError("AI")):
            report=runner.once(self.root,now=SIGNAL_TIME,settings=disabled,
                              manager=SwingManager(),history_fetcher=fetch_source())
        self.assertEqual(report["status"],"OVERNIGHT_CYCLE_OK")
        self.assertEqual(report["strategies"][0]["status"],"ENTRY_AUTOMATION_DISABLED")
        self.assertEqual(self._batches(),[])

    def test_09_pre_eod_does_not_scan_ai_or_settle(self):
        self._account()
        early=datetime(2026,11,3,16,0,tzinfo=IST)
        with patch.object(runner,"_scan",side_effect=AssertionError("scan")), \
             patch("india_trader.overnight_ai.veto_buys",side_effect=AssertionError("AI")):
            response=self._run(at=early)
        self.assertEqual(response["strategies"][0]["status"],"WAIT_FOR_FINAL_EOD")
        self.assertEqual(self._batches(),[])

    def test_10_weekend_does_not_scan_or_use_ai(self):
        self._account()
        saturday=datetime(2026,11,7,19,0,tzinfo=IST)
        with patch.object(runner,"_scan",side_effect=AssertionError("scan")):
            result=self._run(at=saturday)
        self.assertEqual(result["strategies"][0]["status"],"WAIT_FOR_FINAL_EOD")
        self.assertEqual(self._batches(),[])

    def test_11_successful_swing_eod_creates_single_staged_batch(self):
        self._account()
        result=self._run()
        self.assertEqual(result["status"],"OVERNIGHT_CYCLE_OK")
        self.assertEqual(result["strategies"][0]["status"],"STAGED")
        self.assertEqual(result["strategies"][0]["ai_status"],"DISABLED")
        self.assertEqual(self._batches()[0]["status"],"STAGED")
        path=self.root/runner.REPORT_DIR/"swing.json"
        self.assertTrue(path.is_file())
        self.assertIs(json.loads(path.read_text())["orders_possible"],False)
        self.assertEqual(account.snapshot(self.root,"swing")["positions"],{})

    def test_11_disabled_stop_monitor_cannot_stage_new_buy(self):
        self._account()
        self.cfg["monitor_stops"]=False
        with patch.object(runner,"_scan",side_effect=AssertionError("scan must be blocked")):
            result=self._run()
        self.assertEqual(result["status"],"OVERNIGHT_ATTENTION_REQUIRED")
        self.assertEqual(result["strategies"][0]["status"],
                         "ENTRY_BLOCKED_MONITOR_DISABLED")
        self.assertEqual(self._batches(),[])

    def test_11_disabled_monitor_with_holding_requires_attention(self):
        self._account()
        account.stage(self.root,"swing",swing_report(),now=SIGNAL_TIME)
        settled=account.settle(self.root,"swing",
            manager=NextDayFeed({NAME:swing_report()["signals"][0]["entry"]}),
            now=SETTLE_TIME)
        self.assertEqual(settled["status"],"SETTLED")
        self.cfg["monitor_stops"]=False
        with patch.object(runner,"_scan",side_effect=AssertionError("scan must be blocked")):
            result=self._run(at=SECOND_TIME)
        self.assertEqual(result["status"],"OVERNIGHT_ATTENTION_REQUIRED")
        self.assertEqual(result["strategies"][0]["status"],
                         "MONITOR_DISABLED_OPEN_POSITION")
        self.assertTrue(account.snapshot(self.root,"swing")["positions"])

    def test_12_replay_same_eod_cannot_simulate_fill_or_rescan(self):
        self._account()
        self._run()
        original=account._path(self.root,"swing").read_bytes()
        with patch.object(runner,"_scan",side_effect=AssertionError("rescan")):
            again=self._run()
        self.assertEqual(again["strategies"][0]["status"],"WAIT_NEXT_COMPLETED_SESSION")
        self.assertEqual(account._path(self.root,"swing").read_bytes(),original)

    def test_13_no_duplicate_orders_even_if_automation_state_is_missing(self):
        self._account()
        self._run()
        (self.root/runner.ROOT_STATE).unlink()
        original=account._path(self.root,"swing").read_bytes()
        again=self._run()
        self.assertEqual(again["strategies"][0]["status"],"WAIT_NEXT_COMPLETED_SESSION")
        self.assertEqual(account._path(self.root,"swing").read_bytes(),original)

    def test_14_positional_weekly_gate_skips_wrong_weekday(self):
        self._account("positional")
        self.cfg["swing"]["enabled"]=False
        self.cfg["positional"]["enabled"]=True
        result=self._run(manager=PosManager(),history_fetcher=historical_source())
        self.assertEqual(result["strategies"][0]["strategy"],"positional")
        self.assertEqual(result["strategies"][0]["status"],"WAIT_WEEKLY_REVIEW_DAY")
        self.assertEqual(self._batches("positional"),[])

    def test_15_positional_configured_weekday_stages_original_weekly_actions(self):
        self._account("positional")
        self.cfg["swing"]["enabled"]=False
        self.cfg["positional"]["enabled"]=True
        self.cfg["positional"]["review_weekday"]=1
        result=self._run(manager=PosManager(),history_fetcher=historical_source())
        self.assertEqual(result["strategies"][0]["strategy"],"positional")
        self.assertEqual(result["strategies"][0]["status"],"STAGED")
        self.assertEqual(self._batches("positional")[0]["status"],"STAGED")
        self.assertTrue((self.root/runner.REPORT_DIR/"positional.json").exists())

    def test_16_stale_index_research_does_not_trigger_ai_or_stage(self):
        self._account()
        old=copy.deepcopy(swing_report())
        old["as_of"]="2026-11-02"
        self.cfg["ai_veto_enabled"]=True
        with patch.object(runner,"_scan",return_value=old) as source, \
             patch("india_trader.overnight_ai.veto_buys",
                   side_effect=AssertionError("AI called")):
            result=self._run()
        source.assert_called_once()
        self.assertEqual(result["strategies"][0]["status"],"SCREEN_STALE_EOD")
        self.assertEqual(result["status"], "OVERNIGHT_ATTENTION_REQUIRED")
        state = json.loads((self.root / runner.ROOT_STATE).read_text())
        self.assertNotIn("swing", state["last_scan"])
        self.assertEqual(self._batches(),[])

    def test_stale_screen_retries_after_data_recovers_same_evening(self):
        self._account()
        stale = copy.deepcopy(swing_report())
        stale["as_of"] = "2026-11-02"
        with patch.object(runner, "_scan", side_effect=[stale, swing_report()]) as scan:
            first = self._run()
            second = self._run()
        self.assertEqual(scan.call_count, 2)
        self.assertEqual(first["strategies"][0]["status"], "SCREEN_STALE_EOD")
        self.assertEqual(second["strategies"][0]["status"], "STAGED")
        self.assertEqual(len(self._batches()), 1)

    def test_unavailable_benchmark_is_reported_and_retried(self):
        self._account()
        blocked = {**swing_report(), "status": "BLOCKED",
                   "reason": "BENCHMARK_UNAVAILABLE_OR_INVALID"}
        with patch.object(runner, "_scan", side_effect=[blocked, swing_report()]) as scan:
            first = self._run()
            second = self._run()
        self.assertEqual(first["status"], "OVERNIGHT_ATTENTION_REQUIRED")
        self.assertEqual(first["strategies"][0]["reason"],
                         "BENCHMARK_UNAVAILABLE_OR_INVALID")
        self.assertEqual(second["strategies"][0]["status"], "STAGED")
        self.assertEqual(scan.call_count, 2)

    def test_17_unavailable_scanner_is_documented_without_phantom_order(self):
        self._account()
        with patch.object(runner,"_scan",side_effect=RuntimeError("provider error")):
            out=self._run()
        self.assertEqual(out["status"],"OVERNIGHT_ATTENTION_REQUIRED")
        self.assertEqual(out["strategies"][0]["status"],"EOD_ERROR")
        self.assertEqual(out["strategies"][0]["error_category"],"RuntimeError")
        self.assertEqual(self._batches(),[])

    def test_18_global_emergency_entry_halt_vetoes_all_buys(self):
        self._account()
        set_control(control_path(self.root/"trader/state/paper-lifecycle.json"),
                    True,"Safety halt test")
        out=self._run()
        self.assertEqual(out["strategies"][0]["status"],"NO_ACTIONS")
        self.assertEqual(out["strategies"][0]["ai_status"],"GLOBAL_ENTRY_HALT")
        self.assertEqual(self._batches(),[])

    def test_19_automation_state_is_paper_only_and_replay_readable(self):
        self._account()
        out=self._run()
        state=json.loads((self.root/runner.ROOT_STATE).read_text())
        self.assertFalse(state["orders_possible"])
        self.assertEqual(state["last_cycle"],out)
        self.assertEqual(state["last_scan"]["swing"],"2026-11-03")
        self.assertFalse(_checked_state(self.root,"overnight") is None)

    def test_20_orchestrator_does_not_queue_overnight_when_no_accounts(self):
        clock=datetime(2026,11,3,6,tzinfo=timezone.utc)
        step(self.root,clock)
        self.assertIsNone(claim(self.root,"overnight",clock))

    def test_21_orchestrator_reuses_queue_and_role_lease_when_enabled(self):
        self._account()
        save_settings(self.root,"overnight",self.cfg)
        clock=datetime(2026,11,3,6,tzinfo=timezone.utc)
        first=step(self.root,clock)
        self.assertTrue(first["paper_only"])
        job=claim(self.root,"overnight",clock,lease_seconds=90)
        self.assertIsNotNone(job)
        self.assertIsNone(claim(self.root,"overnight",clock,lease_seconds=90))
        self.assertTrue(finish(self.root,job,True,clock))
        self.assertFalse(finish(self.root,job,True,clock))

    def test_22_orchestrator_monitors_positions_without_new_entries(self):
        self._account()
        disabled={**settings.load(self.root), "automation_enabled": False}
        save_settings(self.root,"overnight",disabled)
        clock=datetime(2026,11,3,6,tzinfo=timezone.utc)
        step(self.root,clock)
        self.assertIsNotNone(claim(self.root,"overnight",clock,lease_seconds=90))

    def test_23_web_snapshot_exposes_independent_account_without_intraday_reset(self):
        self._account()
        view=web_snapshot(self.root,SIGNAL_TIME)
        self.assertEqual(view["overnight"]["swing"]["status"],"ACTIVE")
        self.assertEqual(view["overnight"]["positional"]["status"],"NOT_INITIALIZED")
        self.assertEqual(view["overnight"]["swing"]["backtest"]["status"],"NOT_VERIFIED")
        self.assertFalse(view["overnight"]["swing"]["orders_possible"])
        self.assertFalse(view["summary"]["ledger_started"])

    def test_24_web_snapshot_shows_fresh_strategy_signal_and_batches(self):
        self._account()
        self._run()
        # Explicitly isolate underlying account and report projection failures.
        from india_trader.web_dashboard import _json_state
        account.overview(self.root,"swing")
        self.assertIsNotNone(_json_state(
            self.root / runner.REPORT_DIR / "swing.json",2_000_000))
        view=web_snapshot(self.root,SIGNAL_TIME)
        self.assertEqual(view["overnight"]["swing"]["status"],"ACTIVE",
                         view["health"]["errors"])
        screen=view["overnight"]["swing"]["research"]
        self.assertEqual(screen["status"],"SCANNED")
        self.assertGreaterEqual(screen["ranked_count"],1)
        self.assertIsInstance(screen["ranked"],list)
        self.assertTrue(screen["signals"])
        self.assertFalse(screen["backtest_ready"])
        self.assertEqual(len(view["overnight"]["swing"]["account"]["batches"]),1)
        self.assertEqual(view["overnight_automation"]["status"],"OVERNIGHT_CYCLE_OK")

    def test_25_invalid_ledger_fails_closed_in_dashboard_not_leak_secret(self):
        self._account()
        path=account._path(self.root,"swing")
        state=json.loads(path.read_text())
        state["cash_inr"]=999999
        path.write_text(json.dumps(state))
        response=web_snapshot(self.root,SIGNAL_TIME)
        self.assertEqual(response["overnight"]["swing"]["status"],"LEDGER_UNAVAILABLE")
        self.assertTrue(any("overnight account" in e for e in response["health"]["errors"]))

    def test_26_staged_previous_day_settles_only_after_verified_next_EOD(self):
        self._account()
        self._run()
        entry=float(swing_report()["signals"][0]["entry"])
        feed=NextDayFeed({NAME:entry})
        # Today's batch remains untouched until after next completed EOD.
        done=runner.once(self.root,now=SETTLE_TIME,settings=self.cfg,
                         manager=feed,history_fetcher=fetch_source())
        self.assertEqual(self._batches()[0]["status"],"SETTLED")
        self.assertEqual(len(account.snapshot(self.root,"swing")["positions"]),1)
        self.assertTrue(any(x["status"] in ("SCREEN_STALE_EOD","STAGED","SCREEN_NOT_ELIGIBLE")
                            for x in done["strategies"]))

    def test_27_no_market_data_cannot_settle_and_keeps_batch_queued(self):
        self._account()
        self._run()
        before=account._path(self.root,"swing").read_bytes()
        bad=runner.once(self.root,now=SETTLE_TIME,settings=self.cfg,
                         manager=NextDayFeed(fail=True),history_fetcher=fetch_source())
        self.assertEqual(bad["strategies"][0]["status"],"SETTLEMENT_BLOCKED")
        self.assertEqual(account._path(self.root,"swing").read_bytes(),before)

    def test_28_untrusted_report_file_cannot_enable_real_orders(self):
        self._account()
        with patch.object(runner,"_scan",return_value={
            "orders_possible":True,"status":"SCANNED","mode":"LIVE"}):
            out=self._run()
        self.assertEqual(out["strategies"][0]["status"],"EOD_ERROR")
        self.assertEqual(self._batches(),[])
        self.assertFalse((self.root/runner.REPORT_DIR/"swing.json").exists())

    def test_29_automation_readonly_quote_wait_before_18_ist(self):
        self._account()
        at=SIGNAL_TIME.replace(hour=17)
        with patch.object(runner,"_scan",side_effect=AssertionError("scan")):
            out=self._run(at=at)
        self.assertEqual(out["strategies"][0]["status"],"WAIT_FOR_FINAL_EOD")

    def test_30_readonly_worker_status_does_not_steal_other_portfolio(self):
        self._account()
        account.initialize(self.root,"positional",700000,now=SIGNAL_TIME)
        other=account._path(self.root,"positional").read_bytes()
        self._run()
        self.assertEqual(account._path(self.root,"positional").read_bytes(),other)

    def test_31_configured_ai_eod_candidate_limit_blocks_unreviewed_buys(self):
        self._account()
        self.cfg["ai_veto_enabled"]=True
        self.cfg["max_report_candidates"]=1
        source=copy.deepcopy(swing_report())
        second=copy.deepcopy(source["signals"][0])
        second["ticker"]="OTHER.NS"
        source["signals"].append(second)
        with patch.object(runner,"_scan",return_value=source), \
             patch("india_trader.overnight_ai.veto_buys",
                   side_effect=AssertionError("Model should not be called")):
            result=self._run()
        self.assertEqual(result["strategies"][0]["status"],"NO_ACTIONS")
        self.assertEqual(result["strategies"][0]["ai_status"],
                         "AI_EOD_CANDIDATE_LIMIT_NO_NEW_BUYS")
        self.assertEqual(self._batches(),[])
