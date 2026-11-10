"""Step 10: retrospective-only NSE cash research replay and walk-forward contracts."""
from __future__ import annotations

from tests.nifty500_fixture import allow_synthetic_nifty500
from copy import deepcopy
from datetime import datetime, time, timedelta
import json
import math
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import pandas as pd

from india_trader.core import IST
from india_trader.market_scanner import trading_day
from india_trader import overnight_backtest as b
from india_trader import overnight_paper
from india_trader import swing_scan, positional_scan


def sample_tape(n=325):
    dates=[d.date() for d in pd.bdate_range(
        end="2026-11-03",periods=max(500,n+30))
        if (d.year!=2026 or trading_day(d.date())[0])][-n:]
    if len(dates)!=n:
        raise ValueError("Synthetic calendar fixture too short")
    stock=[]
    index=[]
    for i,d in enumerate(dates):
        p=110+i*0.70+math.sin(i/6)*0.45
        if i in (290,310,323):
            p*=1.07
        if i>0 and stock and stock[-1]["close"]>p*1.04:
            # Keep post-breakout path physically plausible.
            p=stock[-1]["close"]*0.997
        def row(price,vol):
            return {"date":d.isoformat(),"open":round(price*.998,4),
                "high":round(price*1.012,4),
                "low":round(price*.986,4),"close":round(price,4),
                "volume":vol}
        stock.append(row(p,6_000_000 if i in (290,310,323) else 2_000_000))
        index.append(row(150+i*.45+math.sin(i/9)*.35,5_000_000))
    captured=datetime.combine(dates[-1],time(19,0),IST)
    return {
        "schema":1,"market":"NSE_CASH_DELIVERY",
        "price_policy":"RAW_UNVERIFIED",
        "membership_policy":"RETROSPECTIVE_STATIC",
        "source_description":"Synthetic offline fixture, not market prices",
        "captured_at":captured.isoformat(),
        "membership_events":[{"observed_at":captured.isoformat(),
            "effective_date":dates[-1].isoformat(),
            "source":"Synthetic static symbol membership, hindsight biased",
            "members":["TEST.NS"]}],
        "history":{"^NSEI":index,"TEST.NS":stock},
    }


class TapeValidationTests(unittest.TestCase):
    def setUp(self):
        self.payload=sample_tape()
    def test_00_five_year_tape_keeps_live_strategy_window_bounded(self):
        payload=sample_tape(1250)
        tape=b.ReplayTape(payload)
        self.assertEqual(len(tape.sessions),1250)
        self.assertEqual(len(tape.bars("TEST.NS",tape.sessions[-1])),
                         swing_scan.MAX_BARS)
        self.assertEqual(len(b.OfflineFeed(tape).history("TEST.NS",tape.sessions[-1])),
                         swing_scan.MAX_BARS)
        with self.assertRaises(swing_scan.SwingDataError):
            swing_scan._validated_rows(payload["history"]["TEST.NS"],
                                       tape.sessions[-1],max_age=0)
        oversized=deepcopy(payload)
        oversized["history"]["TEST.NS"] += oversized["history"]["TEST.NS"][:251]
        with self.assertRaisesRegex(b.BacktestError,"INVALID_OHLCV_COVERAGE"):
            b.ReplayTape(oversized)
    def test_00_official_index_can_temporarily_have_fifty_one_members(self):
        payload=sample_tape()
        for number in range(50):
            payload["history"][f"EXTRA{number:02d}.NS"]=deepcopy(
                payload["history"]["TEST.NS"])
        payload["membership_events"][0]["members"]=sorted(
            key for key in payload["history"] if key!="^NSEI")
        self.assertEqual(len(b.ReplayTape(payload).members_at(
            datetime.fromisoformat(payload["captured_at"]).date())),51)
        for number in range(13):
            payload["history"][f"FORMER{number:02d}.NS"]=deepcopy(
                payload["history"]["TEST.NS"])
        self.assertEqual(len(b.ReplayTape(payload).history)-1,64)
        payload["membership_events"][0]["members"].append("FORMER00.NS")
        payload["membership_events"][0]["members"].sort()
        with self.assertRaisesRegex(b.BacktestError,"INVALID_MEMBERSHIP_NAMES"):
            b.ReplayTape(payload)
    def test_00_announced_future_membership_waits_for_effective_session(self):
        payload=sample_tape()
        dates=[datetime.fromisoformat(row["date"]).date()
               for row in payload["history"]["^NSEI"]]
        payload["membership_policy"]="OBSERVED_AS_OF"
        payload["membership_events"][0]["observed_at"]=datetime.combine(
            dates[-10],time(19,0),IST).isoformat()
        payload["membership_events"][0]["effective_date"]=dates[-5].isoformat()
        tape=b.ReplayTape(payload)
        with self.assertRaisesRegex(b.BacktestError,"NO_MEMBERSHIP_KNOWN"):
            tape.members_at(dates[-6])
        self.assertEqual(tape.members_at(dates[-5]),["TEST.NS"])
    def test_01_tape_preserves_original_source_and_immutable_sha(self):
        first=b.ReplayTape(self.payload)
        second=b.ReplayTape(deepcopy(self.payload))
        self.assertEqual(first.digest,second.digest)
        self.assertEqual(first.source,self.payload["source_description"])
        self.assertIn("STATIC_MEMBERSHIP_SURVIVORSHIP_BIAS",first.audit_failures)
    def test_02_rejects_unknown_tape_fields_or_live_market(self):
        for key,value in (("api_key","secret"),("market","NSE_FUTURES"),
                          ("price_policy","CERTIFIED"),("schema",2)):
            with self.subTest(key=key):
                q=deepcopy(self.payload);q[key]=value
                with self.assertRaises(ValueError):
                    b.ReplayTape(q)
    def test_03_rejects_duplicate_or_reversed_history(self):
        for mutation in ("duplicate","reverse"):
            q=deepcopy(self.payload)
            rows=q["history"]["TEST.NS"]
            if mutation=="duplicate":
                rows[-1]=rows[-2]
            else:rows.reverse()
            with self.assertRaises(ValueError):
                b.ReplayTape(q)
    def test_04_rejects_fraudulent_future_or_bad_volume(self):
        q=deepcopy(self.payload)
        q["captured_at"]="2022-11-03T19:00:00+05:30"
        with self.assertRaises(ValueError): b.ReplayTape(q)
        q=deepcopy(self.payload);q["history"]["TEST.NS"][-1]["volume"]=-1
        with self.assertRaises(ValueError): b.ReplayTape(q)
    def test_05_no_index_or_non_nse_equity_is_rejected(self):
        q=deepcopy(self.payload);q["history"].pop("^NSEI")
        with self.assertRaises(ValueError): b.ReplayTape(q)
        q=deepcopy(self.payload);q["history"]["AAPL.US"]=q["history"].pop("TEST.NS")
        with self.assertRaises(ValueError): b.ReplayTape(q)
    def test_06_historical_membership_prevents_a_future_list_leak(self):
        q=deepcopy(self.payload);q["membership_policy"]="OBSERVED_AS_OF"
        tape=b.ReplayTape(q)
        with self.assertRaisesRegex(ValueError,"NO_MEMBERSHIP_KNOWN_AT_DECISION"):
            tape.members_at(tape.sessions[270])
        # Captured at 19:00 cannot be used in the same day's 18:00 decision.
        with self.assertRaisesRegex(ValueError,"NO_MEMBERSHIP_KNOWN_AT_DECISION"):
            tape.members_at(tape.sessions[-1])
        self.assertEqual(tape.members_at(tape.sessions[-1]+timedelta(days=1)),["TEST.NS"])
    def test_07_static_membership_labeled_biased_and_not_certified(self):
        tape=b.ReplayTape(self.payload)
        self.assertEqual(tape.members_at(tape.sessions[260]),["TEST.NS"])
        self.assertTrue(any("BIAS" in item for item in tape.audit_failures))
    def test_08_membership_event_cannot_be_future_observed_or_duplicate(self):
        q=deepcopy(self.payload)
        q["membership_events"][0]["observed_at"]="2027-01-01T19:00:00+05:30"
        with self.assertRaises(ValueError):b.ReplayTape(q)
        q=deepcopy(self.payload)
        q["membership_events"].append(deepcopy(q["membership_events"][0]))
        with self.assertRaises(ValueError):b.ReplayTape(q)
    def test_09_missing_real_session_fails_closed_no_forward_fill(self):
        tape=b.ReplayTape(self.payload)
        doc=tape.bars("TEST.NS",tape.sessions[275])
        self.assertEqual(doc[-1]["date"],tape.sessions[275].isoformat())
        self.assertLessEqual(len(doc),800)
        no=deepcopy(self.payload)
        deleted=no["history"]["TEST.NS"].pop(275)
        other=b.ReplayTape(no)
        with self.assertRaisesRegex(ValueError,"MISSING_COMPLETED_REPLAY_SESSION"):
            other.bars("TEST.NS",other.sessions[275])
        self.assertNotEqual(deleted["date"],other.bars("TEST.NS",other.sessions[274])[-1]["date"])
    def test_10_offline_feed_prohibits_future_access_and_real_orders(self):
        tape=b.ReplayTape(self.payload)
        feed=b.OfflineFeed(tape)
        day=tape.sessions[280]
        raw=feed.fetch_daily("TEST.NS",end_day=day)
        self.assertEqual(raw["bars"][-1]["date"],day.isoformat())
        self.assertFalse(raw["orders_possible"])
        self.assertIn("OFFLINE",raw["source"])
        with self.assertRaises(ValueError):
            feed.history("TEST.NS",tape.sessions[-1]+timedelta(days=7))
        self.assertEqual(feed.calls,[("TEST.NS",day.isoformat())])
    def test_11_canonical_sha_changes_after_one_ohlcv_mutation(self):
        q=deepcopy(self.payload)
        q["history"]["TEST.NS"][-1]["volume"]+=100
        self.assertNotEqual(b.ReplayTape(q).digest,b.ReplayTape(self.payload).digest)
    def test_12_zero_or_nan_cash_and_non_integer_folds_rejected(self):
        for capital in (0,float("nan"),True,-1):
            with self.assertRaises(ValueError):
                b.evaluate(self.payload,"swing",capital=capital)
        with self.assertRaises(ValueError):
            b.evaluate(self.payload,"swing",folds=True)
    def test_13_cannot_evaluate_without_260_session_warmup_and_test_slices(self):
        q=sample_tape(270)
        with self.assertRaisesRegex(ValueError,"INSUFFICIENT_WALK_FORWARD"):
            b.evaluate(q,"swing")
    def test_14_invalid_review_weekday_and_stress_setting_rejected(self):
        tape=b.ReplayTape(self.payload)
        for setting in (True,-1,5):
            with self.assertRaises(ValueError):
                b._run_one(tape,"positional",review_weekday=setting)
        for slip in (-1,101,True):
            with self.assertRaises(ValueError):
                b._run_one(tape,"swing",slippage_bps=slip)


class ResearchReplayTests(unittest.TestCase):
    def setUp(self):
        allow_synthetic_nifty500(self)

    @classmethod
    def setUpClass(cls):
        cls.record=sample_tape()
        cls.tape=b.ReplayTape(cls.record)
    def test_15_swing_replays_pinned_source_and_step8_broker_only(self):
        with patch.object(swing_scan,"screen_swing",wraps=swing_scan.screen_swing) as spy:
            report=b._run_one(self.tape,"swing",first=280,last=291)
        self.assertGreater(spy.call_count,0)
        self.assertEqual(report["status"],"REPLAY_COMPLETE",report["diagnostics"])
        self.assertEqual(report["expected_sessions"],12)
        self.assertEqual(report["completed_sessions"],12)
        self.assertEqual(report["fill_model"],"NEXT_COMPLETED_SESSION_CLOSE_RETROSPECTIVE")
        self.assertFalse(report["orders_possible"])
        self.assertEqual(len(report["equity_curve"]),12)
    def test_15_risk_off_swing_session_is_valid_no_entry(self):
        def risk_off(*args, **kwargs):
            return {"status":"RISK_OFF","as_of":kwargs["as_of"].isoformat()}
        with patch.object(swing_scan,"screen_swing",side_effect=risk_off), \
             patch.object(overnight_paper,"stage") as stage:
            report=b._run_one(self.tape,"swing",first=280,last=280)
        self.assertEqual(report["status"],"REPLAY_COMPLETE",report["diagnostics"])
        self.assertEqual(report["equity_curve"][0]["status"],"RISK_OFF_NO_ENTRY")
        stage.assert_not_called()
    def test_16_positional_reuses_clenow_and_weekly_gate(self):
        with patch.object(positional_scan,"screen_positional",
                          wraps=positional_scan.screen_positional) as spy:
            report=b._run_one(self.tape,"positional",first=280,last=292,
                              review_weekday=4)
        self.assertGreater(spy.call_count,0)
        self.assertEqual(report["status"],"REPLAY_COMPLETE",report["diagnostics"])
        self.assertTrue(any(x["status"]=="WAIT_POSITIONAL_WEEKLY_REVIEW"
                            for x in report["equity_curve"]))
    def test_17_no_scan_accesses_future_bars_during_replay(self):
        seen=[]
        original=self.tape.bars
        def guard(ticker,day):
            seen.append((ticker,day))
            return original(ticker,day)
        with patch.object(self.tape,"bars",side_effect=guard):
            report=b._run_one(self.tape,"swing",first=280,last=285)
        self.assertEqual(report["status"],"REPLAY_COMPLETE",report["diagnostics"])
        self.assertTrue(all(day<=self.tape.sessions[285] for _,day in seen))
    def test_18_identical_run_has_identical_equity_and_costs(self):
        x=b._run_one(self.tape,"swing",first=280,last=284)
        y=b._run_one(self.tape,"swing",first=280,last=284)
        self.assertEqual(x["metrics"],y["metrics"])
        self.assertEqual(x["equity_curve"],y["equity_curve"])
        self.assertEqual(x["status"],"REPLAY_COMPLETE")
    def test_19_missing_broker_bar_cannot_be_hidden_as_flat_pnl(self):
        altered=deepcopy(self.record)
        altered["history"]["TEST.NS"].pop(282)
        tape=b.ReplayTape(altered)
        result=b._run_one(tape,"swing",first=280,last=285)
        self.assertEqual(result["status"],"REPLAY_BLOCKED")
        self.assertFalse(result["completed_sessions"]==result["expected_sessions"])
        self.assertTrue(result["diagnostics"])
    def test_20_returns_and_drawdown_are_math_consistent(self):
        curve=[{"equity_inr":100},{"equity_inr":110},{"equity_inr":90}]
        accounting={"daily":[]}
        result=b._metrics(curve,100,[],accounting)
        self.assertEqual(result["return_pct"],-10)
        self.assertEqual(result["max_drawdown_pct"],round((1-90/110)*100,4))
        self.assertIsNone(result["win_rate_pct"])
        self.assertIsNone(result["profit_factor"])
    def test_21_profitable_backtest_cannot_override_missing_PIT_evidence(self):
        report=b.evaluate(self.record,"swing",folds=2,holdout_sessions=10)
        self.assertEqual(report["acceptance"],"NOT_ACCEPTED")
        self.assertFalse(report["backtest_ready"])
        self.assertFalse(report["source_provenance_independently_verified"])
        self.assertIn("STATIC_MEMBERSHIP_SURVIVORSHIP_BIAS",
                      report["acceptance_blockers"])
        self.assertEqual(report["upstream_revision"],overnight_paper.PINS["swing"])
    def test_22_walk_forward_is_deterministic_and_independently_reset(self):
        a=b.evaluate(self.record,"swing",folds=2,holdout_sessions=10)
        z=b.evaluate(self.record,"swing",folds=2,holdout_sessions=10)
        self.assertEqual(a,z)
        self.assertEqual(len(a["walk_forward"]),2)
        self.assertEqual(len(a["slippage_stress"]),2)
        self.assertLess(a["walk_forward"][0]["end_session"],
                        a["walk_forward"][1]["start_session"])
        self.assertTrue(all(x["capital_inr"]==500000 for x in a["walk_forward"]))
    def test_23_incomplete_price_evidence_can_never_pass(self):
        q=deepcopy(self.record)
        q["membership_policy"]="OBSERVED_AS_OF"
        result=b.evaluate(q,"swing",folds=2,holdout_sessions=10)
        self.assertEqual(result["acceptance"],"NOT_ACCEPTED")
        self.assertTrue(any(x["status"]=="REPLAY_BLOCKED" for x in result["walk_forward"]))
    def test_24_never_uses_nvidia_or_remote_api_in_offline_replay(self):
        with patch("india_trader.ai_committee.AICommittee.review",
                   side_effect=AssertionError("AI invoked")), \
             patch("india_trader.market_data_manager.MarketDataManager.fetch_daily",
                   side_effect=AssertionError("Live provider invoked")):
            result=b._run_one(self.tape,"swing",first=280,last=283)
        self.assertEqual(result["status"],"REPLAY_COMPLETE",result["diagnostics"])
    def test_25_all_reports_are_serializable_without_special_nan_values(self):
        result=b.evaluate(self.record,"positional",folds=2,holdout_sessions=10)
        payload=json.dumps(result,allow_nan=False)
        self.assertNotIn("api_key",payload.lower())
        self.assertNotIn("access_token",payload.lower())
        self.assertFalse(result["orders_possible"])


class CLIContractTests(unittest.TestCase):
    def setUp(self):
        allow_synthetic_nifty500(self)

    def test_26_local_json_report_file_and_no_live_ledger(self):
        with tempfile.TemporaryDirectory() as t:
            source=Path(t)/"prices.json"
            out=Path(t)/"swing.backtest.json"
            source.write_text(json.dumps(sample_tape()),encoding="utf-8")
            code=b.main(["--input",str(source),"--strategy","swing",
                         "--folds","2","--holdout-sessions","10","--out",str(out)])
            self.assertEqual(code,0)
            doc=json.loads(out.read_text())
            self.assertEqual(doc["acceptance"],"NOT_ACCEPTED")
            self.assertFalse((Path(t)/"trader").exists())
    def test_27_cli_rejects_malformed_tape_without_secrets(self):
        with tempfile.TemporaryDirectory() as t:
            path=Path(t)/"tape.json"
            path.write_text('{"auth_token":"not-accepted"}')
            code=b.main(["--input",str(path),"--strategy","swing"])
            self.assertEqual(code,2)
            self.assertFalse((Path(t)/"trader").exists())


if __name__=="__main__":
    unittest.main()

class SafetyAndBenchmarkTests(unittest.TestCase):
    def setUp(self):
        allow_synthetic_nifty500(self)

    @classmethod
    def setUpClass(cls):
        cls.record=sample_tape()
        cls.tape=b.ReplayTape(cls.record)

    def test_28_folds_compare_against_same_period_nifty_index_not_future(self):
        result=b._run_one(self.tape,"swing",first=280,last=285)
        info=result["metrics"]
        prev=self.tape.history["^NSEI"][280]["close"]
        last=self.tape.history["^NSEI"][285]["close"]
        expected=round((last/prev-1)*100,4)
        self.assertEqual(info["nifty_reference_return_pct"],expected)
        self.assertEqual(info["excess_vs_nifty_pct_points"],
                         round(info["return_pct"]-expected,4))
    def test_29_incremental_stress_can_only_lower_or_match_reported_equity(self):
        normal=b._run_one(self.tape,"swing",first=280,last=291)
        stress=b._run_one(self.tape,"swing",first=280,last=291,slippage_bps=40)
        self.assertEqual(stress["status"],"REPLAY_COMPLETE")
        self.assertEqual(stress["friction_model"],
                         "EX_POST_ADDITIONAL_FRICTION_NO_ORDER_RESIZING")
        self.assertLessEqual(stress["metrics"]["final_equity_inr"],
                             normal["metrics"]["final_equity_inr"])
    def test_30_report_cli_rejects_overwriting_an_existing_ledger(self):
        with tempfile.TemporaryDirectory() as t:
            source=Path(t)/"tape.json"
            source.write_text(json.dumps(self.record))
            target=Path(t)/"ledger.json"
            target.write_text("DO NOT MODIFY")
            code=b.main(["--input",str(source),"--strategy","swing","--folds","2",
                         "--holdout-sessions","10","--out",str(target)])
            self.assertEqual(code,2)
            self.assertEqual(target.read_text(),"DO NOT MODIFY")
    def test_31_protected_policy_never_mutates_step8_fee_assumptions(self):
        from india_trader.overnight_paper import RISK_POLICY,DELIVERY_SCHEDULE
        before=(dict(RISK_POLICY),dict(DELIVERY_SCHEDULE))
        b._run_one(self.tape,"swing",first=280,last=283,slippage_bps=50)
        self.assertEqual((RISK_POLICY,DELIVERY_SCHEDULE),before)

class FillTimingAndCostsTests(unittest.TestCase):
    def setUp(self):
        allow_synthetic_nifty500(self)

    @classmethod
    def setUpClass(cls):
        cls.raw=sample_tape()
        cls.tape=b.ReplayTape(cls.raw)

    def test_32_real_step8_broker_fills_earliest_following_day_only(self):
        from tests.test_step8_overnight import swing_report
        original=swing_report()
        decision_day=self.tape.sessions[280].isoformat()
        expected_next=self.tape.sessions[281].isoformat()
        observed=[]
        def force_first_day(*args,**kwargs):
            today=kwargs["as_of"].isoformat()
            entry=float(self.tape.bars("TEST.NS",kwargs["as_of"])[-1]["close"])
            report=deepcopy(original)
            report["as_of"]=today
            report["generated_at"]=datetime.combine(
                kwargs["as_of"],time(19,0),IST).isoformat()
            report["source_quality"]["TEST.NS"]["latest_date"]=today
            if today!=decision_day:
                report["signals"]=[]
            else:
                row=report["signals"][0]
                row["as_of"]=today
                row["entry"]=round(entry,2)
                row["stop"]=round(entry*.95,2)
                row["t1"]=round(entry*1.10,2)
                row["t2"]=round(entry*1.15,2)
                row["sizing"]["qty"]=10
                observed.append(today)
            return report
        with patch.object(swing_scan,"screen_swing",side_effect=force_first_day):
            before=b._run_one(self.tape,"swing",first=280,last=280)
            after=b._run_one(self.tape,"swing",first=280,last=282)
        self.assertEqual(before["metrics"]["simulated_fills"],0)
        self.assertEqual(after["status"],"REPLAY_COMPLETE",after["diagnostics"])
        self.assertEqual(after["metrics"]["simulated_fills"],1)
        self.assertGreater(after["metrics"]["filled_buy_shares"],0)
        self.assertEqual(after["metrics"]["filled_sell_shares"],0)
        self.assertIn(decision_day,observed)
        self.assertIn(expected_next,[x["session"] for x in after["equity_curve"]])

    def test_33_same_candles_higher_frictions_cannot_increase_profit(self):
        main=b._run_one(self.tape,"swing",first=280,last=290)
        stress=b._run_one(self.tape,"swing",first=280,last=290,slippage_bps=80)
        self.assertLessEqual(stress["metrics"]["final_equity_inr"],
                             main["metrics"]["final_equity_inr"])
        self.assertLessEqual(stress["metrics"]["return_pct"],
                             main["metrics"]["return_pct"])

class ProfitTargetDeferredExitTests(unittest.TestCase):
    def setUp(self):
        allow_synthetic_nifty500(self)

    def test_34_target_breach_stages_only_next_session_sell(self):
        from tests.test_step8_overnight import (
            swing_report,NAME,SIGNAL_TIME,SETTLE_TIME,SECOND_TIME,NextDayFeed,
        )
        import tempfile
        from india_trader.overnight_paper import initialize,stage,settle,monitor_eod,_load,_path,snapshot
        with tempfile.TemporaryDirectory(prefix="step10-target-") as folder:
            root=Path(folder)
            idea=swing_report()
            initialize(root,"swing",500000,now=SIGNAL_TIME)
            stage(root,"swing",idea,now=SIGNAL_TIME)
            price=float(idea["signals"][0]["entry"])
            accepted=settle(root,"swing",manager=NextDayFeed({NAME:price}),
                            now=SETTLE_TIME)
            self.assertEqual(accepted["status"],"SETTLED")
            original=_load(_path(root,"swing"),"swing")
            self.assertEqual(len(original["positions"]),1)
            target=original["positions"][0]["target_inr"]
            lots=original["positions"][0]["quantity"]
            before_cash=original["cash_inr"]
            before_orders=len(original["orders"])
            checked=monitor_eod(root,"swing",
                manager=NextDayFeed({NAME:float(target)*1.4},
                                    day=SECOND_TIME.date()),
                now=SECOND_TIME)
            self.assertEqual(checked["status"],"TARGET_EXITS_STAGED")
            self.assertEqual(checked["target_exits"],1)
            post=_load(_path(root,"swing"),"swing")
            self.assertEqual(post["overnight_batches"][-1]["status"],"STAGED")
            self.assertEqual(post["overnight_batches"][-1]["actions"][0]["source_action"],
                             "EOD_TARGET_MONITOR")
            self.assertEqual(post["overnight_batches"][-1]["actions"][0]["quantity"],lots)
            self.assertEqual(post["cash_inr"],before_cash)
            self.assertEqual(len(post["orders"]),before_orders)
            self.assertEqual(len(post["positions"]),1)

class ExplicitCutoffNoLookaheadTests(unittest.TestCase):
    def test_35_offline_feed_blocks_future_requests_at_every_replay_session(self):
        tape=b.ReplayTape(sample_tape())
        feed=b.OfflineFeed(tape)
        cutoff=tape.sessions[280]
        feed.set_session(cutoff)
        allowed=feed.history("TEST.NS",cutoff)
        self.assertEqual(allowed[-1]["date"],cutoff.isoformat())
        future=tape.sessions[281]
        with self.assertRaisesRegex(ValueError,"LOOKAHEAD_DAILY_SOURCE_REQUEST"):
            feed.history("TEST.NS",future)
        with self.assertRaisesRegex(ValueError,"LOOKAHEAD_DAILY_SOURCE_REQUEST"):
            feed.fetch_daily("TEST.NS",end_day=future)
        self.assertEqual(feed.calls,[])
        with self.assertRaisesRegex(ValueError,"UNRECOGNIZED_REPLAY_SESSION"):
            feed.set_session(future+timedelta(days=700))
