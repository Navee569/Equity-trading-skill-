"""Step 9 offline protective EOD monitoring remains independent of AI/entry automation."""
from __future__ import annotations
from datetime import datetime, date
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch
import tempfile

from tests.nifty500_fixture import allow_synthetic_nifty500
from india_trader.core import IST
from india_trader import overnight_paper as paper
from india_trader.paper_accounting import reconcile
from tests.test_step8_overnight import (
    swing_report, NAME, SIGNAL_TIME, SETTLE_TIME, SECOND_TIME,
    NextDayFeed, broker_rows,
)

class Step9MonitorTests(TestCase):
    def setUp(self):
        allow_synthetic_nifty500(self)
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        paper.initialize(self.root,"swing",500000,now=SIGNAL_TIME)
        self.report=swing_report()
        self.entry=float(self.report["signals"][0]["entry"])
        self.batch=paper.stage(self.root,"swing",self.report,now=SIGNAL_TIME)
        filled=paper.settle(self.root,"swing",manager=NextDayFeed({NAME:self.entry}),
                            now=SETTLE_TIME)
        self.assertEqual(filled["status"],"SETTLED",filled)
        self.assertTrue(paper.snapshot(self.root,"swing")["positions"])

    def _feed(self,price):
        return NextDayFeed({NAME:price},day=SECOND_TIME.date())

    def test_01_completed_next_eod_has_persisted_mark_and_high_water(self):
        before=paper._load(paper._path(self.root,"swing"),"swing")["positions"][0]["high_water_inr"]
        doc=paper.monitor_eod(self.root,"swing",manager=self._feed(self.entry*1.05),
                              now=SECOND_TIME)
        self.assertEqual(doc["status"],"EOD_MONITORED")
        state=paper._load(paper._path(self.root,"swing"),"swing")
        self.assertGreater(state["positions"][0]["high_water_inr"],before)
        self.assertGreaterEqual(state["positions"][0]["trailing_stop_inr"],
                                state["positions"][0]["stop_inr"])
        self.assertEqual(state["last_monitor_session"],SECOND_TIME.date().isoformat())
        self.assertEqual(reconcile(state)["status"],"BALANCED")

    def test_02_stop_breach_stages_paper_sell_without_simulated_fill(self):
        before=paper._load(paper._path(self.root,"swing"),"swing")
        doc=paper.monitor_eod(self.root,"swing",manager=self._feed(self.entry*.70),
                              now=SECOND_TIME)
        self.assertEqual(doc["status"],"STOP_EXITS_STAGED")
        self.assertEqual(doc["triggers"],1)
        state=paper._load(paper._path(self.root,"swing"),"swing")
        self.assertEqual(state["overnight_batches"][-1]["status"],"STAGED")
        self.assertEqual(state["overnight_batches"][-1]["actions"][0]["side"],"SELL")
        self.assertEqual(len(state["orders"]),len(before["orders"]))
        self.assertEqual(state["cash_inr"],before["cash_inr"])
        self.assertEqual(reconcile(state)["status"],"BALANCED")

    def test_03_monitor_stop_is_independent_of_ai_availability(self):
        with patch("india_trader.ai_committee.AICommittee.review",
                   side_effect=AssertionError("AI should not be called")), \
             patch("india_trader.overnight_ai.veto_buys",
                   side_effect=AssertionError("AI should not be called")):
            doc=paper.monitor_eod(self.root,"swing",manager=self._feed(self.entry*.65),
                                  now=SECOND_TIME)
        self.assertEqual(doc["status"],"STOP_EXITS_STAGED")

    def test_04_partial_intraday_quote_cannot_trigger_eod_exit(self):
        early=SECOND_TIME.replace(hour=15)
        ledger=paper._path(self.root,"swing")
        before=ledger.read_bytes()
        doc=paper.monitor_eod(self.root,"swing",manager=self._feed(self.entry*.5),
                              now=early)
        self.assertEqual(doc["status"],"NOT_FINAL_EOD")
        self.assertEqual(ledger.read_bytes(),before)

    def test_05_missing_broker_data_preserves_state_without_trail_changes(self):
        ledger=paper._path(self.root,"swing")
        before=ledger.read_bytes()
        doc=paper.monitor_eod(self.root,"swing",
                              manager=NextDayFeed({NAME:self.entry},fail=True),
                              now=SECOND_TIME)
        self.assertEqual(doc["status"],"BLOCKED_MISSING_VERIFIED_EOD")
        self.assertEqual(ledger.read_bytes(),before)

    def test_06_yahoo_cannot_be_used_as_stop_reference(self):
        ledger=paper._path(self.root,"swing")
        before=ledger.read_bytes()
        doc=paper.monitor_eod(self.root,"swing",
            manager=NextDayFeed({NAME:self.entry*.7},provider="YAHOO",
                                day=SECOND_TIME.date()),now=SECOND_TIME)
        self.assertEqual(doc["status"],"BLOCKED_MISSING_VERIFIED_EOD")
        self.assertEqual(ledger.read_bytes(),before)

    def test_07_monitor_is_replay_idempotent_per_final_session(self):
        paper.monitor_eod(self.root,"swing",manager=self._feed(self.entry*1.05),
                          now=SECOND_TIME)
        ledger=paper._path(self.root,"swing")
        initial=ledger.read_bytes()
        doc=paper.monitor_eod(self.root,"swing",manager=self._feed(self.entry*1.05),
                              now=SECOND_TIME)
        self.assertEqual(doc["status"],"ALREADY_MONITORED_EOD")
        self.assertEqual(ledger.read_bytes(),initial)

    def test_08_protective_batch_takes_priority_over_new_buy_screen(self):
        paper.monitor_eod(self.root,"swing",manager=self._feed(self.entry*.6),
                          now=SECOND_TIME)
        doc=paper.monitor_eod(self.root,"swing",manager=self._feed(self.entry*1.05),
                              now=SECOND_TIME)
        self.assertEqual(doc["status"],"STAGED_BATCH_PRIORITY")
        self.assertFalse(doc["orders_possible"])

    def test_09_stop_monitor_keeps_existing_position_even_if_price_unchanged(self):
        doc=paper.monitor_eod(self.root,"swing",manager=self._feed(self.entry),
                              now=SECOND_TIME)
        self.assertIn(doc["status"],("EOD_MONITORED","STOP_EXITS_STAGED"))
        state=paper._load(paper._path(self.root,"swing"),"swing")
        self.assertEqual(len(state["positions"]),1)
        self.assertEqual(reconcile(state)["status"],"BALANCED")

    def test_10_missing_stop_date_blocks_future_session_status(self):
        early=SECOND_TIME.replace(hour=16)
        doc=paper.monitor_eod(self.root,"swing",manager=self._feed(self.entry*.55),
                              now=early)
        self.assertEqual(doc["status"],"NOT_FINAL_EOD")

    def test_11_untrusted_trailing_pct_rejected(self):
        for pct in (-1,21,float("nan"),"8",True):
            with self.subTest(pct=pct):
                with self.assertRaises(ValueError):
                    paper.monitor_eod(self.root,"swing",manager=self._feed(self.entry),
                                      now=SECOND_TIME,trailing_pct=pct)

    def test_12_eod_mark_is_labeled_not_realtime_portfolio_valuation(self):
        paper.monitor_eod(self.root,"swing",manager=self._feed(self.entry*1.05),
                          now=SECOND_TIME)
        report=paper.overview(self.root,"swing")
        self.assertEqual(report["valuation_status"],"LAST_VERIFIED_EOD")
        self.assertEqual(report["last_monitor_session"],"2026-11-05")
        self.assertIsNotNone(report["eod_marked_equity_inr"])
        self.assertIs(report["orders_possible"],False)

    def test_13_gap_through_stop_stages_exit_even_if_close_recovers(self):
        held=paper.snapshot(self.root,"swing")["positions"][NAME]
        stop=paper._load(paper._path(self.root,"swing"),"swing")["positions"][0]["stop_inr"]
        source=NextDayFeed({NAME:self.entry},day=SECOND_TIME.date())
        class GapFeed:
            def fetch_daily(self,ticker,end_day=None):
                doc=source.fetch_daily(ticker,end_day=end_day)
                final=doc["bars"][-1]
                final.update({"open":stop*.90,"low":stop*.88,
                              "high":self_entry*1.04,"close":self_entry*1.01})
                return doc
        self_entry=self.entry
        result=paper.monitor_eod(self.root,"swing",manager=GapFeed(),now=SECOND_TIME)
        self.assertEqual(result["status"],"STOP_EXITS_STAGED")
        self.assertEqual(paper.snapshot(self.root,"swing")["positions"][NAME]["shares"],
                         held["shares"])

    def test_14_explicit_replay_special_session_can_monitor_completed_bar(self):
        special=date(2026,11,8)
        clock=datetime(2026,11,8,19,0,tzinfo=IST)
        class SpecialFeed:
            def fetch_daily(self,ticker,end_day=None):
                rows=broker_rows(210,last=SECOND_TIME.date())
                rows.append({"date":special.isoformat(),"open":205,"high":212,
                             "low":200,"close":207,"volume":5_000_000})
                return {"provider":"NSE","bars":rows,
                        "orders_possible":False,"entry_ready":False}
        result=paper.monitor_eod(self.root,"swing",manager=SpecialFeed(),
                                  now=clock,replay_sessions=frozenset({special}))
        self.assertNotEqual(result["status"],"NOT_FINAL_EOD")

    def test_15_partial_protective_exit_keeps_remainder_queued(self):
        triggered=paper.monitor_eod(self.root,"swing",
            manager=self._feed(self.entry*.65),now=SECOND_TIME)
        self.assertEqual(triggered["status"],"STOP_EXITS_STAGED")
        held=paper.snapshot(self.root,"swing")["positions"][NAME]["shares"]
        self.assertGreater(held,1)
        next_day=date(2026,11,6)
        clock=datetime(2026,11,6,19,0,tzinfo=IST)
        class ThinFeed:
            def fetch_daily(self,ticker,end_day=None):
                rows=broker_rows(self_entry*.65,last=SECOND_TIME.date(),volume=20)
                p=self_entry*.65
                rows.append({"date":next_day.isoformat(),"open":p*.998,
                             "high":p*1.01,"low":p*.99,"close":p,"volume":20})
                return {"provider":"NSE","bars":rows,
                        "orders_possible":False,"entry_ready":False}
        self_entry=self.entry
        settled=paper.settle(self.root,"swing",manager=ThinFeed(),now=clock)
        self.assertEqual(settled["status"],"SETTLED",settled)
        state=paper._load(paper._path(self.root,"swing"),"swing")
        remaining=state["positions"][0]["quantity"]
        self.assertEqual(remaining,held-1)
        staged=[b for b in state["overnight_batches"] if b["status"]=="STAGED"]
        self.assertEqual(len(staged),1)
        self.assertEqual(staged[0]["actions"][0]["quantity"],remaining)
        follow_day=date(2026,11,9)
        class LiquidFeed:
            def fetch_daily(self,ticker,end_day=None):
                rows=broker_rows(self_entry*.65,last=SECOND_TIME.date())
                for day in (next_day,follow_day):
                    p=self_entry*.65
                    rows.append({"date":day.isoformat(),"open":p*.998,
                                 "high":p*1.01,"low":p*.99,"close":p,
                                 "volume":5_000_000})
                return {"provider":"NSE","bars":rows,
                        "orders_possible":False,"entry_ready":False}
        completed=paper.settle(self.root,"swing",manager=LiquidFeed(),
            now=datetime(2026,11,9,19,0,tzinfo=IST))
        self.assertEqual(completed["status"],"SETTLED",completed)
        final=paper._load(paper._path(self.root,"swing"),"swing")
        self.assertEqual(final["positions"],[])
        self.assertFalse(any(b["status"]=="STAGED" for b in final["overnight_batches"]))
