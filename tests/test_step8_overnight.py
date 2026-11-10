"""Step 8: isolated overnight paper ledger, actual existing broker, no live orders."""
from __future__ import annotations

from tests.nifty500_fixture import allow_synthetic_nifty500
import copy
from datetime import date, datetime, timedelta, time
from decimal import Decimal
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from india_trader.core import IST
from india_trader import overnight_paper as ov
from india_trader import paper_accounting, positional_scan, swing_scan
from india_trader.paper_costs import fill_charges, validate_schedule
from tests.test_step5_swing_daily import (
    NOW as SIGNAL_TIME, SYMBOL as NAME, FakeManager as ScreenManager,
    fetch_source as swing_source, _rows as swing_rows,
)
from tests.test_step6_positional import (
    Manager as PositionalManager, historical_source,
)

SETTLE_TIME = datetime(2026,11,4,19,0,tzinfo=IST)
SECOND_TIME = datetime(2026,11,5,19,0,tzinfo=IST)
SOURCE_DAY = date(2026,11,3)
SETTLE_DAY = date(2026,11,4)
SECOND_DAY = date(2026,11,5)


def swing_report():
    report=swing_scan.screen_swing([NAME],manager=ScreenManager(),
                                   history_fetcher=swing_source(),now=SIGNAL_TIME)
    assert report["status"]=="SCANNED" and len(report["signals"])==1,report
    return report


def positional_report():
    report=positional_scan.screen_positional([NAME],manager=PositionalManager(),
                                    history_fetcher=historical_source(),now=SIGNAL_TIME)
    assert report["status"]=="SCANNED" and any(
        x["action"]=="BUY" for x in report["proposals"]),report
    return report


def broker_rows(price, *, last=SETTLE_DAY, volume=5000000):
    before=[dict(x) for x in swing_rows(breakout=True)[-69:]]
    if last>=SETTLE_DAY:
        p=float(price)
        before.append({"date":SETTLE_DAY.isoformat(),"open":p*.998,
                 "high":p*1.01,"low":p*.99,"close":p,"volume":volume})
    if last>=SECOND_DAY:
        p=float(price)*1.01
        before.append({"date":SECOND_DAY.isoformat(),"open":p*.998,
                 "high":p*1.01,"low":p*.99,"close":p,"volume":volume})
    return before


class NextDayFeed:
    def __init__(self, prices=None, provider="UPSTOX", day=SETTLE_DAY,
                 volume=5_000_000, fail=False, live=False, future=False):
        self.prices=prices or {NAME:210.0}
        self.provider=provider
        self.day=day
        self.volume=volume
        self.fail=fail
        self.live=live
        self.future=future
        self.calls=[]

    def fetch_daily(self,ticker,end_day=None):
        self.calls.append((ticker,end_day))
        if self.fail:
            raise RuntimeError("provider offline")
        price=self.prices[ticker]
        data=broker_rows(price,last=self.day,volume=self.volume)
        if self.day==SOURCE_DAY:
            data=[dict(x) for x in swing_rows(breakout=True)[-70:]]
        if self.future:
            data.append({"date":"2026-11-06","open":200,"high":210,"low":190,
                         "close":205,"volume":100000})
        return {"provider":self.provider, "bars":data,
                "orders_possible":not self.live and False if not self.live else True,
                "entry_ready":self.live}


class OvernightPaperTests(unittest.TestCase):
    def setUp(self):
        allow_synthetic_nifty500(self)
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        self.sreport=swing_report()
        self.preport=positional_report()
        self.entry=float(self.sreport["signals"][0]["entry"])
        self.pentry=float(next(x for x in self.preport["proposals"]
                               if x["action"]=="BUY")["reference_close"])

    def _init(self, strategy="swing",capital=500000):
        return ov.initialize(self.root,strategy,capital,now=SIGNAL_TIME)

    def _state(self,strategy="swing"):
        return json.loads(ov._path(self.root,strategy).read_text(encoding="utf-8"))

    def _stage(self,strategy="swing",report=None,now=SIGNAL_TIME):
        return ov.stage(self.root,strategy,report or (self.sreport
                   if strategy=="swing" else self.preport),now=now)

    def _settle(self,strategy="swing",price=None,when=SETTLE_TIME,**feedopts):
        px=price if price is not None else (
            self.entry if strategy=="swing" else self.pentry)
        feed=NextDayFeed({NAME:px},**feedopts)
        return ov.settle(self.root,strategy,manager=feed,now=when)

    def _roundtrip(self,strategy="swing",**opts):
        self._init(strategy)
        self._stage(strategy)
        return self._settle(strategy,**opts)

    def test_01_private_overnight_accounts_use_distinct_paths(self):
        self._init("swing")
        self._init("positional")
        a=ov._path(self.root,"swing")
        b=ov._path(self.root,"positional")
        self.assertNotEqual(a,b)
        self.assertTrue(a.is_file() and b.is_file())
        self.assertFalse((self.root/"trader/state/paper-lifecycle.json").exists())
        self.assertEqual(self._state("swing")["overnight_strategy"],"swing")
        self.assertEqual(self._state("positional")["overnight_strategy"],"positional")

    def test_02_creation_is_idempotent_but_capital_cannot_change(self):
        self.assertEqual(self._init()["status"],"INITIALIZED")
        self.assertEqual(self._init()["status"],"ALREADY_INITIALIZED")
        with self.assertRaisesRegex(ov.OvernightError,"INITIAL_CAPITAL_IS_IMMUTABLE"):
            self._init(capital=600000)

    def test_03_reject_unknown_strategy_and_path_injection(self):
        for value in ("../swing","Swing","intraday","",None):
            with self.subTest(value=value):
                with self.assertRaises(ov.OvernightError):
                    ov.initialize(self.root,value,500000,now=SIGNAL_TIME)

    def test_04_reject_invalid_initial_capital(self):
        for value in (None,float("nan"),float("inf"),1,999,100000001,
                      -5,True,"1000.001"):
            with self.subTest(value=value):
                with self.assertRaises(ov.OvernightError):
                    self._init(capital=value)

    def test_05_stage_requires_initialized_isolated_ledger(self):
        with self.assertRaisesRegex(ov.OvernightError,"NOT_INITIALIZED"):
            self._stage()

    def test_06_swing_report_stages_without_order_or_fill(self):
        self._init()
        result=self._stage()
        self.assertEqual(result["status"],"STAGED")
        ledger=self._state()
        self.assertEqual(len(ledger["overnight_batches"]),1)
        self.assertEqual(len(ledger["orders"]),0)
        self.assertEqual(len(ledger["events"]),0)
        self.assertEqual(len(ledger["positions"]),0)
        self.assertEqual(ledger["cash_inr"],500000.0)
        self.assertEqual(paper_accounting.reconcile(ledger)["status"],"BALANCED")

    def test_07_repeated_stage_is_idempotent_without_duplicate_batch(self):
        self._init()
        a=self._stage()
        b=self._stage()
        self.assertEqual(b["status"],"ALREADY_STAGED")
        self.assertEqual(a["batch_id"],b["batch_id"])
        self.assertEqual(len(self._state()["overnight_batches"]),1)

    def test_08_different_signal_on_same_day_cannot_replace_pending(self):
        self._init()
        self._stage()
        changed=copy.deepcopy(self.sreport)
        changed["signals"][0]["sizing"]["qty"]-=1
        with self.assertRaisesRegex(ov.OvernightError,"ALREADY_ACTIVE"):
            self._stage(report=changed)

    def test_09_cannot_feed_positional_report_to_swing_account(self):
        self._init("swing")
        with self.assertRaisesRegex(ov.OvernightError,"UNTRUSTED_RESEARCH_REPORT"):
            self._stage("swing",self.preport)

    def test_10_live_flag_or_nonresearch_mode_rejected(self):
        self._init()
        for field,value in (("orders_possible",True),("entry_ready",True),
                            ("mode","LIVE"),("upstream_revision","wrong")):
            with self.subTest(field=field):
                doc=copy.deepcopy(self.sreport)
                doc[field]=value
                with self.assertRaises(ov.OvernightError):
                    self._stage(report=doc)

    def test_11_missing_or_unverified_daily_source_rejected(self):
        self._init()
        for quality in ({}, {NAME:{"latest_date":SOURCE_DAY.isoformat(),
                                   "corporate_actions_verified":True}}):
            doc=copy.deepcopy(self.sreport)
            doc["source_quality"]=quality
            with self.assertRaisesRegex(ov.OvernightError,"UNVERIFIED_RESEARCH_SOURCE_QUALITY"):
                self._stage(report=doc)

    def test_12_reject_stale_or_unfinalized_research_signal(self):
        self._init()
        stale=copy.deepcopy(self.sreport)
        stale["generated_at"]="2026-10-25T19:00:00+05:30"
        with self.assertRaises(ov.OvernightError):
            self._stage(report=stale,now=SIGNAL_TIME)
        early=copy.deepcopy(self.sreport)
        early["generated_at"]="2026-11-03T15:00:00+05:30"
        with self.assertRaises(ov.OvernightError):
            self._stage(report=early)

    def test_13_swing_invalid_bracket_quantity_and_duplicate_ticker(self):
        self._init()
        for mutation in ("stop","qty","duplicate"):
            doc=copy.deepcopy(self.sreport)
            if mutation=="stop":
                doc["signals"][0]["stop"]=doc["signals"][0]["entry"]
            elif mutation=="qty":
                doc["signals"][0]["sizing"]["qty"]=0
            else:
                doc["signals"].append(copy.deepcopy(doc["signals"][0]))
            with self.subTest(mutation=mutation):
                with self.assertRaises(ov.OvernightError):
                    self._stage(report=doc)

    def test_14_no_same_session_close_as_signal_fills(self):
        self._init();self._stage()
        before=ov._path(self.root,"swing").read_bytes()
        blocked=self._settle(day=SOURCE_DAY)
        self.assertEqual(blocked["status"],"BLOCKED")
        self.assertEqual(before,ov._path(self.root,"swing").read_bytes())

    def test_15_next_session_completed_broker_close_fills_and_reconciles(self):
        done=self._roundtrip()
        self.assertEqual(done["status"],"SETTLED")
        self.assertEqual(done["fill_model"],"NEXT_COMPLETED_SESSION_CLOSE")
        self.assertIs(done["execution_is_real"],False)
        self.assertIs(done["orders_possible"],False)
        self.assertEqual(len(done["fills"]),1)
        self.assertEqual(done["fills"][0]["status"],"FILLED")
        ledger=self._state()
        self.assertEqual(len(ledger["positions"]),1)
        self.assertEqual(ledger["overnight_batches"][0]["status"],"SETTLED")
        self.assertEqual(ledger["last_settlement_session"],"2026-11-04")
        self.assertEqual(paper_accounting.reconcile(ledger)["status"],"BALANCED")

    def test_16_replay_cannot_double_buy_or_double_charge(self):
        self._roundtrip()
        before=ov._path(self.root,"swing").read_bytes()
        doc=self._settle()
        self.assertEqual(doc["status"],"NO_STAGED_BATCH")
        self.assertEqual(before,ov._path(self.root,"swing").read_bytes())

    def test_17_existing_intraday_ledger_remains_untouched(self):
        intraday=self.root/"trader/state/paper-lifecycle.json"
        intraday.parent.mkdir(parents=True,exist_ok=True)
        intraday.write_text("DO NOT TOUCH",encoding="utf-8")
        self._roundtrip()
        self.assertEqual(intraday.read_text(),"DO NOT TOUCH")

    def test_18_overnight_position_survives_across_session_boundaries(self):
        self._roundtrip()
        # No intraday forced-flattening controller runs; next day still held.
        later=self._state()
        self.assertEqual(len(later["positions"]),1)
        self.assertEqual(later["positions"][0]["flat_by_ist"],"OVERNIGHT_HOLD")
        self.assertEqual(later["last_settlement_session"],"2026-11-04")

    def test_19_positional_buy_uses_same_broker_and_accounting_schema(self):
        done=self._roundtrip("positional")
        self.assertEqual(done["status"],"SETTLED")
        state=self._state("positional")
        self.assertEqual(len(state["positions"]),1)
        self.assertEqual(state["weekly_reviews"],1)
        self.assertEqual(paper_accounting.reconcile(state)["status"],"BALANCED")
        snap=ov.snapshot(self.root,"positional")
        self.assertEqual(snap["week_count"],1)
        self.assertEqual(snap["positions"][NAME]["shares"],state["positions"][0]["quantity"])
        self.assertTrue(type(snap["positions"][NAME]["shares"]) is int)

    def test_20_swing_and_positional_cash_state_never_mix(self):
        self._roundtrip("swing")
        self._init("positional")
        before=self._state("swing")
        self._stage("positional")
        after=self._state("swing")
        self.assertEqual(before,after)
        self.assertEqual(self._state("positional")["cash_inr"],500000.0)

    def test_21_delivery_specific_stt_stamp_dp_schedule_reused(self):
        sch=ov.DELIVERY_SCHEDULE
        self.assertEqual(validate_schedule(sch)["market"],"NSE_CASH_DELIVERY_ILLUSTRATIVE")
        buy=fill_charges(sch,"BUY",10000)
        sell=fill_charges(sch,"SELL",10000)
        self.assertEqual(buy["stt_inr"],10.0)
        self.assertEqual(sell["stt_inr"],10.0)
        self.assertEqual(buy["stamp_inr"],1.5)
        self.assertEqual(sell["stamp_inr"],0)
        self.assertEqual(sell["dp_inr"],15.93)

    def test_22_cost_components_reconcile_to_fills(self):
        self._roundtrip()
        state=self._state()
        fill=next(x for x in state["events"] if x["kind"]=="SIMULATED_FILL")
        self.assertEqual(fill["fee_inr"],fill["charges"]["total_inr"])
        self.assertGreater(fill["charges"]["stt_inr"],0)
        self.assertGreater(fill["charges"]["stamp_inr"],0)
        self.assertEqual(fill["charges"]["dp_inr"],0)

    def test_23_position_and_total_exposure_risk_limits(self):
        self._roundtrip()
        state=self._state()
        holding=state["positions"][0]
        self.assertLessEqual(holding["quantity"]*self.entry,500000*0.20+1)
        self.assertLessEqual(holding["quantity"]*self.entry,500000*0.60+1)
        self.assertGreaterEqual(state["cash_inr"],500000*.10-10)

    def test_24_low_completed_volume_causes_partial_or_no_fill(self):
        self._init();self._stage()
        doc=self._settle(volume=20)
        self.assertEqual(doc["status"],"SETTLED")
        self.assertEqual(len(doc["fills"]),1)
        self.assertEqual(doc["fills"][0]["quantity"],1)
        state=self._state()
        self.assertEqual(state["positions"][0]["quantity"],1)
        self.assertEqual(state["orders"][0]["status"],"FILLED")
        self.assertEqual(len(doc["sizing_reductions"]),1)
        self.assertEqual(doc["sizing_reductions"][0]["approved_shares"],1)
        self.assertGreater(doc["sizing_reductions"][0]["requested_shares"],1)
        self.assertEqual(paper_accounting.reconcile(state)["status"],"BALANCED")

    def test_25_zero_next_session_volume_blocks_whole_batch(self):
        self._init();self._stage()
        before=ov._path(self.root,"swing").read_bytes()
        doc=self._settle(volume=0)
        self.assertEqual(doc["status"],"BLOCKED")
        self.assertEqual(before,ov._path(self.root,"swing").read_bytes())

    def test_26_nonbroker_yahoo_source_cannot_fill(self):
        self._init();self._stage()
        doc=self._settle(provider="YAHOO")
        self.assertEqual(doc["status"],"BLOCKED")
        self.assertFalse(self._state()["positions"])

    def test_27_untrusted_order_ready_flag_blocks_settlement(self):
        self._init();self._stage()
        before=ov._path(self.root,"swing").read_bytes()
        doc=self._settle(live=True)
        self.assertEqual(doc["status"],"BLOCKED")
        self.assertEqual(before,ov._path(self.root,"swing").read_bytes())

    def test_28_broker_failure_does_not_advance_batch(self):
        self._init();self._stage()
        before=ov._path(self.root,"swing").read_bytes()
        doc=self._settle(fail=True)
        self.assertEqual(doc["status"],"BLOCKED")
        self.assertEqual(before,ov._path(self.root,"swing").read_bytes())
        self.assertEqual(self._state()["overnight_batches"][0]["status"],"STAGED")

    def test_29_completed_date_from_the_future_does_not_settle(self):
        self._init();self._stage()
        doc=self._settle(future=True)
        self.assertEqual(doc["status"],"BLOCKED")

    def test_30_next_day_bar_not_complete_until_after_18_ist(self):
        self._init();self._stage()
        early=datetime(2026,11,4,15,30,tzinfo=IST)
        doc=self._settle(when=early)
        self.assertEqual(doc["status"],"BLOCKED")
        self.assertFalse(self._state()["positions"])

    def test_31_max_reference_gap_blocks_chasing_entry(self):
        self._init();self._stage()
        doc=self._settle(price=self.entry*1.10)
        self.assertEqual(doc["status"],"SETTLED")
        self.assertFalse(doc["fills"])
        self.assertIn("NEXT_SESSION_GAP_TOO_WIDE",str(doc["skipped"]))
        self.assertEqual(len(self._state()["positions"]),0)

    def test_32_broker_fill_exception_does_not_commit_partial_disk_ledger(self):
        self._init();self._stage()
        original=ov._path(self.root,"swing").read_bytes()
        with patch("india_trader.overnight_paper.LocalPaperBroker.fill",
                   side_effect=RuntimeError("unexpected simulated fill error")):
            out=self._settle()
        self.assertEqual(out["status"],"BLOCKED")
        self.assertEqual(original,ov._path(self.root,"swing").read_bytes())

    def test_33_tampered_cash_rejected_by_original_reconciler(self):
        self._roundtrip()
        path=ov._path(self.root,"swing")
        state=self._state()
        state["cash_inr"]+=100
        path.write_text(json.dumps(state))
        with self.assertRaises(ov.OvernightError):
            ov.overview(self.root,"swing")

    def test_34_summary_reuses_accounting_and_eod_mark_provenance(self):
        self._roundtrip()
        doc=ov.overview(self.root,"swing")
        self.assertEqual(doc["accounting"]["balance"]["status"],"BALANCED")
        self.assertEqual(doc["valuation_status"],"LAST_SETTLEMENT_EOD")
        self.assertIsNotNone(doc["eod_marked_equity_inr"])
        self.assertFalse(doc["orders_possible"])

    def test_35_summary_before_settlement_has_no_fabricated_marks(self):
        self._init()
        doc=ov.overview(self.root,"swing")
        self.assertEqual(doc["valuation_status"],"NO_VERIFIED_EOD_MARK")
        self.assertIsNone(doc["eod_marked_equity_inr"])

    def test_36_positional_cannot_sell_more_than_held(self):
        self._roundtrip("positional")
        p=self._state("positional")["positions"][0]
        sell=self._sell_report(p["quantity"]+1)
        with self.assertRaisesRegex(ov.OvernightError,"STALE_POSITIONAL_HOLDING"):
            self._stage("positional",sell,now=SETTLE_TIME)

    def _sell_report(self,held):
        source=copy.deepcopy(self.preport)
        source["as_of"]=SETTLE_DAY.isoformat()
        source["generated_at"]=SETTLE_TIME.isoformat()
        source["status"]="RISK_OFF"
        source["regime"]["state"]="RISK-OFF"
        source["source_quality"][NAME]["latest_date"]=SETTLE_DAY.isoformat()
        source["proposals"]=[{
            "ticker":NAME, "action":"SELL","held_shares":held,
            "target_shares":0, "change_shares":-held,
            "reference_close":self.pentry,
            "next_session_validation_required":True,
            "orders_possible":False,"entry_ready":False,
        }]
        return source

    def test_37_positional_sale_uses_delivery_dp_charges_and_realized_pnl(self):
        self._roundtrip("positional")
        held=self._state("positional")["positions"][0]["quantity"]
        stage=ov.stage(self.root,"positional",self._sell_report(held),
                       now=SETTLE_TIME)
        self.assertEqual(stage["status"],"STAGED")
        feed=NextDayFeed({NAME:self.pentry},day=SECOND_DAY,volume=5_000_000)
        done=ov.settle(self.root,"positional",manager=feed,now=SECOND_TIME)
        self.assertEqual(done["status"],"SETTLED")
        self.assertEqual(done["fills"][0]["side"],"SELL")
        self.assertEqual(done["fills"][0]["charges"]["dp_inr"],15.93)
        state=self._state("positional")
        self.assertEqual(state["positions"],[])
        self.assertEqual(len(state["trades"]),1)
        self.assertEqual(paper_accounting.reconcile(state)["status"],"BALANCED")

    def test_38_no_second_sell_on_replay(self):
        self._roundtrip("positional")
        held=self._state("positional")["positions"][0]["quantity"]
        self._stage("positional",self._sell_report(held),now=SETTLE_TIME)
        feed=NextDayFeed({NAME:self.pentry},day=SECOND_DAY)
        ov.settle(self.root,"positional",manager=feed,now=SECOND_TIME)
        state_before=self._state("positional")
        doc=ov.settle(self.root,"positional",manager=feed,now=SECOND_TIME)
        self.assertEqual(doc["status"],"NO_STAGED_BATCH")
        self.assertEqual(state_before,self._state("positional"))

    def test_39_cli_routes_to_existing_overnight_command(self):
        from india_trader import __main__ as entry
        with patch.object(ov,"main",return_value=0) as command:
            self.assertEqual(entry.main(["overnight-paper","overview",
                                        "--strategy","swing"]),0)
        command.assert_called_once_with(["overview","--strategy","swing"])

    def test_40_cli_init_and_snapshot_are_paper_only(self):
        with patch("sys.stdout",new_callable=StringIO) as printer:
            code=ov.main(["init","--strategy","swing","--root",str(self.root),
                          "--capital","500000"])
            init=json.loads(printer.getvalue())
        self.assertEqual(code,0)
        self.assertIs(init["orders_possible"],False)
        with patch("sys.stdout",new_callable=StringIO) as printer:
            code=ov.main(["snapshot","--strategy","swing","--root",str(self.root)])
            snap=json.loads(printer.getvalue())
        self.assertEqual(code,0)
        self.assertEqual(snap["snapshot"]["cash"],500000.0)

    def test_41_no_ai_or_intraday_paper_broker_during_overnight_settlement(self):
        with patch("india_trader.paper_broker.simulate_fill",
                   side_effect=AssertionError("intraday broker called")), \
             patch("india_trader.ai_committee.AICommittee.review",
                   side_effect=AssertionError("AI called")):
            done=self._roundtrip()
        self.assertEqual(done["status"],"SETTLED")
        self.assertFalse(done["orders_possible"])

    def test_42_missing_or_modified_policy_blocks_ledger(self):
        self._init()
        path=ov._path(self.root,"swing")
        ledger=self._state()
        ledger["overnight_risk_policy"]["max_position_pct"]=90
        path.write_text(json.dumps(ledger))
        with self.assertRaisesRegex(ov.OvernightError,"OVERNIGHT_ASSUMPTIONS_CHANGED"):
            ov.overview(self.root,"swing")

    def test_43_low_volume_positional_exit_is_partial_and_remainder_cancelled(self):
        self._roundtrip("positional")
        held=self._state("positional")["positions"][0]["quantity"]
        self.assertGreater(held,1)
        self._stage("positional",self._sell_report(held),now=SETTLE_TIME)
        feed=NextDayFeed({NAME:self.pentry},day=SECOND_DAY,volume=20)
        doc=ov.settle(self.root,"positional",manager=feed,now=SECOND_TIME)
        self.assertEqual(doc["status"],"SETTLED")
        self.assertEqual(len(doc["fills"]),1)
        self.assertEqual(doc["fills"][0]["quantity"],1)
        state=self._state("positional")
        self.assertEqual(state["positions"][0]["quantity"],held-1)
        self.assertEqual(state["orders"][-1]["status"],"CANCELLED")
        self.assertEqual(paper_accounting.reconcile(state)["status"],"BALANCED")

    def test_44_malformed_source_shapes_fail_closed_without_creating_batch(self):
        self._init()
        for edit in ("sizing","signals","source_quality"):
            report=copy.deepcopy(self.sreport)
            if edit=="sizing":
                report["signals"][0]["sizing"]="malformed"
            elif edit=="signals":
                report["signals"]=None
            else:
                report["source_quality"]=42
            with self.subTest(edit=edit):
                with self.assertRaises(ov.OvernightError):
                    self._stage(report=report)
        self.assertEqual(self._state()["overnight_batches"],[])

    def test_45_staged_batch_can_be_cancelled_with_explicit_id_reason(self):
        self._init()
        batch=self._stage()
        receipt=ov.cancel_staged(self.root,"swing",batch["batch_id"],
                                 "MISSED_SETTLEMENT",now=SETTLE_TIME)
        self.assertEqual(receipt["status"],"CANCELLED")
        state=self._state()
        self.assertEqual(state["overnight_batches"][0]["status"],"CANCELLED")
        self.assertEqual(state["overnight_batches"][0]["cancel_reason"],
                         "MISSED_SETTLEMENT")
        self.assertEqual(state["orders"],[])
        self.assertEqual(state["positions"],[])
        self.assertEqual(ov.settle(self.root,"swing",manager=NextDayFeed(),
                                   now=SETTLE_TIME)["status"],"NO_STAGED_BATCH")
        self.assertEqual(paper_accounting.reconcile(state)["status"],"BALANCED")

    def test_46_cancel_is_idempotent_and_does_not_rewrite_ledger(self):
        self._init()
        batch=self._stage()
        ov.cancel_staged(self.root,"swing",batch["batch_id"],
                         "USER_WITHDREW",now=SETTLE_TIME)
        before=ov._path(self.root,"swing").read_bytes()
        again=ov.cancel_staged(self.root,"swing",batch["batch_id"],
                               "USER_WITHDREW",now=SETTLE_TIME)
        self.assertEqual(again["status"],"ALREADY_CANCELLED")
        self.assertEqual(before,ov._path(self.root,"swing").read_bytes())

    def test_47_cannot_cancel_a_settled_batch_or_invalid_identifier(self):
        self._roundtrip()
        token=self._state()["overnight_batches"][0]["id"]
        with self.assertRaisesRegex(ov.OvernightError,"CANNOT_BE_CANCELLED"):
            ov.cancel_staged(self.root,"swing",token,"SOURCE_REVOKED",
                             now=SECOND_TIME)
        for token,reason in (("../ledger","SOURCE_REVOKED"),
                              ("a"*32,"arbitrary-user-secret")):
            with self.subTest(token=token):
                with self.assertRaises(ov.OvernightError):
                    ov.cancel_staged(self.root,"swing",token,reason,now=SECOND_TIME)

    def test_48_cancel_cli_rejects_uninitialized_or_unknown_batch(self):
        with patch("sys.stdout",new_callable=StringIO) as printer:
            code=ov.main(["cancel","--strategy","swing",
                  "--root",str(self.root),"--batch-id","f"*32,
                  "--reason","USER_WITHDREW"])
            response=json.loads(printer.getvalue())
        self.assertEqual(code,2)
        self.assertEqual(response["status"],"REJECTED")
        self.assertFalse(response["orders_possible"])

    def test_49_swing_scanner_filters_held_ticker_without_ordering_it(self):
        self._roundtrip("swing")
        held=ov.snapshot(self.root,"swing")["positions"]
        report=swing_scan.screen_swing([NAME],manager=ScreenManager(),
                 history_fetcher=swing_source(),now=SIGNAL_TIME,
                 held_tickers=list(held))
        self.assertEqual(report["signals"],[])
        self.assertTrue(report["watchlist"][0]["blocked_by_existing_position"])
        self.assertFalse(report["orders_possible"])

    def test_50_swing_cli_reads_owned_cash_and_never_reinitializes_account(self):
        ov.initialize(self.root,"swing",420000,now=SIGNAL_TIME)
        original=ov._path(self.root,"swing").read_bytes()
        with patch.object(swing_scan,"screen_swing",
                return_value={"status":"SCANNED","orders_possible":False}) as scanner, \
             patch("sys.stdout",new_callable=StringIO):
            rc=swing_scan.main(["--symbols",NAME,"--overnight-root",str(self.root)])
        self.assertEqual(rc,0)
        self.assertEqual(scanner.call_args.kwargs["capital"],420000.0)
        self.assertEqual(scanner.call_args.kwargs["held_tickers"],[])
        self.assertEqual(original,ov._path(self.root,"swing").read_bytes())

    def test_51_swing_cli_passes_existing_position_list_to_original_scanner(self):
        self._roundtrip()
        with patch.object(swing_scan,"screen_swing",
                return_value={"status":"SCANNED","orders_possible":False}) as scanner, \
             patch("sys.stdout",new_callable=StringIO):
            rc=swing_scan.main(["--symbols",NAME,"--overnight-root",str(self.root)])
        self.assertEqual(rc,0)
        self.assertEqual(scanner.call_args.kwargs["held_tickers"],[NAME])
        self.assertEqual(scanner.call_args.kwargs["capital"],500000.0)

    def test_52_positional_cli_reuses_owned_state_instead_of_fake_empty_ledger(self):
        ov.initialize(self.root,"positional",380000,now=SIGNAL_TIME)
        with patch.object(positional_scan,"screen_positional",
             return_value={"status":"SCANNED","orders_possible":False}) as scanner, \
             patch("sys.stdout",new_callable=StringIO):
            rc=positional_scan.main(["--symbols",NAME,"--overnight-root",str(self.root)])
        self.assertEqual(rc,0)
        self.assertEqual(scanner.call_args.kwargs["capital"],380000.0)
        self.assertEqual(scanner.call_args.kwargs["paper_snapshot"]["positions"],{})
        self.assertEqual(scanner.call_args.kwargs["paper_snapshot"]["week_count"],0)

    def test_53_positional_cli_sees_real_holdings_and_review_count(self):
        self._roundtrip("positional")
        with patch.object(positional_scan,"screen_positional",
             return_value={"status":"SCANNED","orders_possible":False}) as scanner, \
             patch("sys.stdout",new_callable=StringIO):
            rc=positional_scan.main(["--symbols",NAME,"--overnight-root",str(self.root)])
        self.assertEqual(rc,0)
        snap=scanner.call_args.kwargs["paper_snapshot"]
        self.assertGreater(snap["positions"][NAME]["shares"],0)
        self.assertEqual(snap["week_count"],1)
        self.assertEqual(scanner.call_args.kwargs["capital"],500000.0)

    def test_54_manual_capital_cannot_override_existing_account(self):
        ov.initialize(self.root,"positional",500000,now=SIGNAL_TIME)
        with patch("sys.stdout",new_callable=StringIO) as printer:
            rc=positional_scan.main(["--symbols",NAME,
                 "--overnight-root",str(self.root),"--capital","800000"])
        self.assertEqual(rc,2)
        self.assertIn("CAPITAL_IS_OWNED_BY_OVERNIGHT_ACCOUNT",printer.getvalue())
        self.assertEqual(self._state("positional")["cash_inr"],500000.0)

    def test_55_malformed_held_tickers_rejected_instead_of_replaced(self):
        with self.assertRaises(swing_scan.SwingDataError):
            swing_scan.screen_swing([NAME],manager=ScreenManager(),
                                    history_fetcher=swing_source(),
                                    now=SIGNAL_TIME,held_tickers=["TEST.BO"])

    def test_56_no_action_positional_review_still_advances_weekly_counter(self):
        self._init("positional")
        report=copy.deepcopy(self.preport)
        report["status"]="RISK_OFF"
        report["regime"]["state"]="RISK-OFF"
        report["proposals"]=[{"action":"NOTE","reason":"no entries in regime off"}]
        review=self._stage("positional",report)
        self.assertEqual(review["status"],"REVIEWED_NO_ACTIONS")
        self.assertEqual(review["weekly_reviews"],1)
        self.assertEqual(ov.snapshot(self.root,"positional")["week_count"],1)
        self.assertEqual(self._state("positional")["positions"],[])
        self.assertEqual(ov.settle(self.root,"positional",
            manager=NextDayFeed(),now=SETTLE_TIME)["status"],"NO_STAGED_BATCH")
        self.assertEqual(paper_accounting.reconcile(self._state("positional"))["status"],"BALANCED")

    def test_57_replay_of_no_action_review_does_not_double_increment(self):
        self._init("positional")
        report=copy.deepcopy(self.preport)
        report["status"]="RISK_OFF"
        report["regime"]["state"]="RISK-OFF"
        report["proposals"]=[{"action":"NOTE","reason":"risk off"}]
        first=self._stage("positional",report)
        before=self._state("positional")
        replay=self._stage("positional",report)
        self.assertEqual(replay["status"],"ALREADY_REVIEWED")
        self.assertEqual(replay["batch_id"],first["batch_id"])
        self.assertEqual(self._state("positional"),before)

    def test_58_skipping_first_available_next_session_is_blocked(self):
        self._init()
        self._stage()
        feed=NextDayFeed({NAME:self.entry},day=SECOND_DAY)
        before=ov._path(self.root,"swing").read_bytes()
        report=ov.settle(self.root,"swing",manager=feed,now=SECOND_TIME)
        self.assertEqual(report["status"],"BLOCKED")
        self.assertEqual(report["reason"],"SKIPPED_AN_INTERVENING_TRADING_SESSION")
        self.assertEqual(ov._path(self.root,"swing").read_bytes(),before)

    def test_58_omitted_intervening_session_cannot_fake_next_session(self):
        self._init()
        self._stage()
        class MissingFirstDay(NextDayFeed):
            def fetch_daily(self,ticker,end_day=None):
                doc=super().fetch_daily(ticker,end_day=end_day)
                doc["bars"]=[row for row in doc["bars"]
                             if row["date"]!=SETTLE_DAY.isoformat()]
                return doc
        feed=MissingFirstDay({NAME:self.entry},day=SECOND_DAY)
        path=ov._path(self.root,"swing")
        before=path.read_bytes()
        result=ov.settle(self.root,"swing",manager=feed,now=SECOND_TIME)
        self.assertEqual(result["status"],"BLOCKED")
        self.assertEqual(result["reason"],"SKIPPED_AN_INTERVENING_TRADING_SESSION")
        self.assertEqual(path.read_bytes(),before)

    def test_59_report_created_after_next_session_open_cannot_be_backfilled(self):
        self._init()
        late=copy.deepcopy(self.sreport)
        late["generated_at"]="2026-11-04T10:00:00+05:30"
        self._stage(report=late,now=SETTLE_TIME)
        report=self._settle()
        self.assertEqual(report["status"],"BLOCKED")
        self.assertEqual(report["reason"],"SIGNAL_CREATED_AFTER_NEXT_SESSION_OPEN")
        self.assertEqual(len(self._state()["events"]),0)

    def test_60_settlement_old_completed_bar_cannot_claim_fresh_fill(self):
        self._init()
        self._stage()
        now=SETTLE_TIME+timedelta(days=5)
        report=self._settle(when=now)
        self.assertEqual(report["status"],"BLOCKED")
        self.assertEqual(report["reason"],"NOT_A_FRESH_NEXT_SESSION")
        self.assertEqual(len(self._state()["orders"]),0)

    def test_61_zero_swing_signals_create_no_staged_portfolio_order(self):
        self._init()
        no_signal=copy.deepcopy(self.sreport)
        no_signal["signals"]=[]
        report=self._stage(report=no_signal)
        self.assertEqual(report["status"],"NO_ACTIONS")
        self.assertEqual(self._state()["overnight_batches"],[])
        self.assertFalse(self._state()["orders"])

    def test_62_risk_off_swing_report_never_enters_paper_ledger(self):
        self._init()
        blocked=copy.deepcopy(self.sreport)
        blocked["status"]="RISK_OFF"
        blocked["regime"]["state"]="RISK-OFF"
        with self.assertRaises(ov.OvernightError):
            self._stage(report=blocked)
        self.assertFalse(self._state()["overnight_batches"])

    def test_63_oversized_signal_quantity_is_bounded_before_any_fill(self):
        self._init()
        oversized=copy.deepcopy(self.sreport)
        oversized["signals"][0]["sizing"]["qty"]=1_000_000
        self._stage(report=oversized)
        done=self._settle()
        self.assertEqual(done["status"],"SETTLED")
        self.assertEqual(len(done["sizing_reductions"]),1)
        self.assertEqual(done["sizing_reductions"][0]["requested_shares"],1_000_000)
        self.assertLess(done["sizing_reductions"][0]["approved_shares"],1_000_000)
        self.assertGreaterEqual(self._state()["cash_inr"],50000-10)
        self.assertEqual(paper_accounting.reconcile(self._state())["status"],"BALANCED")
