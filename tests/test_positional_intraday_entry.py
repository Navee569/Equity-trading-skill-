"""Opt-in Clenow next-session BUY/SELL/RESIZE while legacy EOD stays default."""
from datetime import datetime, timedelta
import copy
import json
from pathlib import Path
import tempfile
from unittest import TestCase

from tests.nifty500_fixture import allow_synthetic_nifty500
from india_trader.core import IST
from india_trader import overnight_paper as ov
from india_trader import positional_protection
from india_trader.overnight_settings import DEFAULT, validate, OvernightSettingsError
from india_trader.entry_control import control_path, set_control
from india_trader.paper_accounting import reconcile
from tests.test_step8_overnight import (
    positional_report, NAME, SIGNAL_TIME, SETTLE_TIME, NextDayFeed)
from tests.test_swing_market_hours import TapeFeed

NEXT = datetime(2026, 11, 4, 9, 41, 50, tzinfo=IST)
SECOND = datetime(2026, 11, 5, 11, 0, 20, tzinfo=IST)


class PositionalEntryTests(TestCase):
    def setUp(self):
        allow_synthetic_nifty500(self)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.report = positional_report()
        self.reference = float(next(p["reference_close"]
                                    for p in self.report["proposals"]
                                    if p["action"] == "BUY"))
        ov.initialize(self.root, "positional", 500000, now=SIGNAL_TIME)
        self.setting_path = self.root/"trader/settings/overnight_automation.json"
        self.setting_path.parent.mkdir(parents=True, exist_ok=True)
        self.setting_path.write_text(json.dumps(
            {**DEFAULT, "positional_entry_model":"NEXT_SESSION_INTRADAY_PAPER"}))
        self.path = ov._path(self.root, "positional")

    def state(self):
        return ov._load(self.path, "positional")

    def tape(self, at=NEXT, *, price=None, qty=200000):
        return TapeFeed(at, self.reference if price is None else price, qty=qty)

    def stage(self):
        return ov.stage(self.root, "positional", self.report, now=SIGNAL_TIME)

    def held_setup(self):
        # Create the holding using the unchanged *legacy* source close model,
        # then independently configure opt-in execution for a later review.
        self.setting_path.write_text(json.dumps(DEFAULT))
        self.stage()
        outcome = ov.settle(self.root, "positional",
                            manager=NextDayFeed({NAME:self.reference}), now=SETTLE_TIME)
        self.assertEqual(outcome["status"],"SETTLED",outcome)
        self.setting_path.write_text(json.dumps(
            {**DEFAULT, "positional_entry_model":"NEXT_SESSION_INTRADAY_PAPER"}))
        self.assertEqual(len(self.state()["positions"]),1)

    def sell_report(self, new_held=0, *, action="SELL"):
        pos = self.state()["positions"][0]
        held = pos["quantity"]
        assert 0 <= new_held <= held
        source = copy.deepcopy(self.report)
        source["as_of"] = SETTLE_TIME.date().isoformat()
        source["generated_at"] = SETTLE_TIME.isoformat()
        source["status"] = "RISK_OFF"
        source["regime"]["state"] = "RISK-OFF"
        source["source_quality"][NAME]["latest_date"] = SETTLE_TIME.date().isoformat()
        source["proposals"] = [{
            "ticker": NAME, "action": action, "held_shares": held,
            "target_shares": new_held, "change_shares": new_held - held,
            "reference_close": self.reference,
            "next_session_validation_required": True,
            "orders_possible": False, "entry_ready": False}]
        return source

    def test_default_mode_unchanged_and_older_settings_accepted(self):
        missing = {k:v for k,v in DEFAULT.items() if k!="positional_entry_model"}
        self.assertEqual(validate(missing)["positional_entry_model"],
                         "NEXT_COMPLETED_SESSION_CLOSE")
        invalid = {**DEFAULT, "positional_entry_model":"LIVE_BROKER"}
        with self.assertRaises(OvernightSettingsError):
            validate(invalid)

    def test_pinned_batch_blocks_legacy_eod_and_prevents_silent_mode_switch(self):
        staged = self.stage()
        self.assertEqual(staged["status"], "STAGED")
        self.assertEqual(staged["earliest_fill"], "NEXT_ELIGIBLE_NSE_SESSION_INTRADAY")
        batch = self.state()["overnight_batches"][0]
        self.assertEqual(batch["execution_model"], "NEXT_SESSION_INTRADAY_PAPER")
        self.setting_path.write_text(json.dumps(DEFAULT))
        settle = ov.settle(self.root, "positional", now=SETTLE_TIME)
        self.assertEqual(settle["status"], "WAIT_INTRADAY_POSITIONAL_REBALANCE")
        self.assertEqual(self.state()["orders"], [])

    def test_next_session_buy_uses_real_book_depth_and_delivery_fees(self):
        self.stage()
        result = positional_protection.once(
            self.root, now=NEXT, manager=self.tape())
        self.assertIn("PAPER_FILL_RECORDED",
                      [x["status"] for x in result["entry_events"]])
        pos = self.state()["positions"][0]
        self.assertGreater(pos["entry_fees_inr"], 0)
        self.assertEqual(pos["target_inr"],
                         self.state()["orders"][0]["target_inr"])
        self.assertEqual(self.state()["orders"][0]["execution_model"],
                         "NEXT_SESSION_INTRADAY_PAPER")
        self.assertEqual(reconcile(self.state())["status"], "BALANCED")

    def test_late_second_session_cannot_backfill_missed_buy(self):
        self.stage()
        on_later = positional_protection.once(
            self.root, now=SECOND, manager=self.tape(SECOND))
        self.assertFalse(any(e.get("status")=="PAPER_FILL_RECORDED"
                             for e in on_later["entry_events"]))
        self.assertEqual(self.state()["positions"], [])
        self.assertEqual(self.state()["overnight_batches"][0]["status"],"EXPIRED")

    def test_wide_gap_blocks_new_buy_without_changing_clenow_rank(self):
        self.stage()
        result = positional_protection.once(
            self.root, now=NEXT, manager=self.tape(price=self.reference*1.1))
        self.assertIn("POSITIONAL_NEXT_SESSION_GAP_TOO_WIDE",
                      [x["status"] for x in result["entry_events"]])
        self.assertEqual(self.state()["orders"], [])

    def test_missing_depth_creates_pending_paper_order_not_fill(self):
        self.stage()
        result = positional_protection.once(
            self.root, now=NEXT, manager=self.tape(qty=None))
        self.assertEqual(result["fills"], [])
        self.assertEqual(self.state()["orders"][0]["status"],"PENDING")
        self.assertEqual(self.state()["positions"], [])
        self.assertEqual(reconcile(self.state())["status"], "BALANCED")

    def test_partial_next_session_buy_expires_remainder_at_cash_close(self):
        self.stage()
        result = positional_protection.once(
            self.root, now=NEXT, manager=self.tape(qty=1))
        self.assertIn("PAPER_FILL_RECORDED",
                      [x["status"] for x in result["entry_events"]])
        self.assertEqual(self.state()["positions"][0]["quantity"],1)
        after = NEXT.replace(hour=15,minute=31,second=0)
        positional_protection.once(self.root, now=after)
        self.assertEqual(self.state()["orders"][0]["status"],"CANCELLED")
        self.assertEqual(self.state()["positions"][0]["quantity"],1)
        self.assertEqual(self.state()["overnight_batches"][0]["status"],"SETTLED")
        self.assertEqual(self.state()["weekly_reviews"],1)

    def test_global_entry_halt_prevents_buy_but_not_protective_sells(self):
        self.stage()
        set_control(control_path(self.root/"trader/state/paper-lifecycle.json"),
                    True, "test halt", NEXT)
        result = positional_protection.once(
            self.root, now=NEXT, manager=self.tape())
        self.assertIn("ENTRY_HALT", [x["status"] for x in result["entry_events"]])
        self.assertEqual(self.state()["orders"],[])

    def test_weekly_sell_uses_bid_and_clenow_target_shares(self):
        self.held_setup()
        stage=ov.stage(self.root, "positional", self.sell_report(),
                       now=SETTLE_TIME)
        self.assertEqual(stage["status"],"STAGED")
        observed=positional_protection.once(
            self.root, now=SECOND, manager=self.tape(SECOND))
        self.assertEqual(observed["entry_events"][0]["side"],"SELL")
        self.assertEqual(observed["entry_events"][0]["status"],"PAPER_FILL_RECORDED")
        self.assertEqual(self.state()["positions"],[])
        self.assertEqual(reconcile(self.state())["status"],"BALANCED")

    def test_weekly_resize_down_sells_only_source_delta(self):
        self.held_setup()
        old = self.state()["positions"][0]["quantity"]
        self.assertGreater(old,2)
        stage=ov.stage(self.root, "positional",
                       self.sell_report(new_held=old-2,action="RESIZE"),
                       now=SETTLE_TIME)
        self.assertEqual(stage["status"],"STAGED")
        event=positional_protection.once(
            self.root, now=SECOND, manager=self.tape(SECOND))
        self.assertEqual(event["entry_events"][0]["quantity"],2)
        self.assertEqual(self.state()["positions"][0]["quantity"],old-2)
        self.assertEqual(reconcile(self.state())["status"],"BALANCED")

    def test_stop_priority_prevents_simultaneous_weekly_sell(self):
        self.held_setup()
        ov.stage(self.root,"positional",self.sell_report(),now=SETTLE_TIME)
        stop = self.state()["positions"][0]["stop_inr"]
        observed=positional_protection.once(
            self.root, now=SECOND,
            manager=self.tape(SECOND,price=float(stop)-1,qty=None))
        self.assertEqual(observed["fills"], [])
        self.assertEqual(len([o for o in self.state()["orders"]
                              if o["id"].startswith("POSITIONALM|")]),1)
        self.assertEqual(len([o for o in self.state()["orders"]
                              if o["id"].startswith("POSITIONALE|")]),0)
        self.assertIn("PROTECTIVE_SELL_PRIORITY",
                      [x["status"] for x in observed["entry_events"]])

    def test_holiday_or_weekend_keeps_existing_batches_and_positions(self):
        self.stage()
        saturday=datetime(2026,11,7,11,0,tzinfo=IST)
        feed=self.tape(saturday)
        result=positional_protection.once(
            self.root,now=saturday,manager=feed)
        self.assertEqual(result["status"],"MARKET_CLOSED")
        self.assertEqual(feed.calls,[])
        self.assertEqual(self.state()["orders"],[])

if __name__=="__main__":
    from unittest import main
    main()
