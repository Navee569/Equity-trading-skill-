"""Offline Stage 5 integration: synthetic broker bars and quotes, no live account."""
from datetime import datetime, timedelta
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tests.nifty500_fixture import allow_synthetic_nifty500
from india_trader.core import IST
from india_trader.paper_lifecycle import PaperLifecycle, load_config, main, _blank
from india_trader.budget_manager import size_trade
from india_trader import exit_planner
from india_trader.entry_control import control_path, set_control


DAY = datetime(2026, 10, 28, 9, 41, 50, tzinfo=IST)
SIGNAL_ID = "2026-10-28|RELIANCE.NS|orb|2026-10-28T09:35:00+05:30"


def bars(now, interval, volume=5000):
    first = now.replace(hour=9, minute=15, second=0, microsecond=0)
    last_start = now.replace(second=0, microsecond=0) - timedelta(minutes=interval)
    count = int((last_start - first).total_seconds() // (interval * 60)) + 1
    result = []
    for i in range(count):
        at = first + timedelta(minutes=i * interval)
        px = 103 if i == count - 1 else 100
        result.append({"timestamp": at.isoformat(), "open": px, "high": px + .4,
                       "low": px - .5, "close": px, "volume": volume})
    return result


class FakeManager:
    def __init__(self, price=103, volume=5000, ready=True):
        self.price, self.volume, self.ready = price, volume, ready
        self.now = DAY
        self.calls = []

    def fetch_candles(self, ticker, range_, interval, require_entry_ready, allow_yahoo):
        self.calls.append((ticker, interval))
        return {"provider": "UPSTOX", "entry_ready": self.ready,
                "bars": bars(self.now, interval, self.volume)}

    def fetch_quote(self, ticker, require_fresh, max_age_seconds):
        self.calls.append((ticker, "quote"))
        return {"ticker": ticker, "provider": "UPSTOX", "entry_ready": self.ready,
                "price": self.price, "bid": self.price - .05,
                "ask": self.price + .05,
                "bid_quantity": 100000, "ask_quantity": 100000,
                "time": (self.now - timedelta(seconds=2)).isoformat()}


class FakeSectors:
    def __init__(self, mapping=None):
        self.mapping = mapping or {"RELIANCE.NS": "Oil Gas & Consumable Fuels",
                                   "TCS.NS": "Information Technology"}

    def resolve(self, ticker, now):
        return self.mapping[ticker]


def signal():
    return {"id": SIGNAL_ID, "ticker": "RELIANCE.NS", "setup": "orb",
            "trigger_at": "2026-10-28T09:40:00+05:30",
            "recorded_at": "2026-10-28T09:40:30+05:30",
            "one_minute_last_bar": "2026-10-28T09:39:00+05:30",
            "one_minute_last_close": 103.0, "five_minute_last_close": 103.0,
            "opening_range_high": 100.4,
            "opening_range_low": 99.5,
            "quote_at": "2026-10-28T09:40:28+05:30", "quote_price": 103.0,
            "market_status_verified": True, "exchange": "NSE",
            "instrument_id": "NSE:RELIANCE-EQ", "instrument_id_type": "NSE_EQ_SYMBOL",
            "five_minute_bar_complete": True, "data_gaps": 0,
            "volume_quality": "POSITIVE", "source_5m": "UPSTOX",
            "source_1m": "FYERS", "quote_source": "UPSTOX",
            "metrics": {"day_volume": 15000, "turnover_inr": 1500000,
                        "range_pct": 2.0, "vwap": 102.0, "spread_pct": .2,
                        "ma20": None, "rsi14": None, "atr14": None},
            "status": "AWAITING_AI_REVIEW", "orders_possible": False}


def decision(ticker="RELIANCE.NS", rank=1):
    cfg = load_config(Path("examples/paper_lifecycle_config.json"))
    from decimal import Decimal
    from datetime import time
    plan = exit_planner.calculate(
        {"ticker": ticker, "entry": Decimal("103"), "setup": "orb",
         "interval": "5m", "date": DAY.date(), "entry_time": time(9, 40),
         "trigger_at": DAY.replace(minute=40, second=0), "confirmed": True,
         "or_high": Decimal("100.4"), "or_low": Decimal("99.5"),
         "or_minutes": 15, "source": "fixture", "data_origin": "UPSTOX",
         "entry_bar": None, "volume_quality": "OK"}, "or-mid",
        f'{cfg["reward_risk"]}R', cfg["tick_size_assumed_inr"],
        time.fromisoformat(cfg["flat_by_ist"]), Decimal(str(cfg["_risk"]["min_reward_risk"])))
    key = json.dumps([plan["ticker"], plan["date"], plan["entry_time_ist"],
                      plan["entry_reference"],
                      plan["stop"], plan["target"], plan["flat_by_ist"]])
    return {"signal_id": SIGNAL_ID.replace("RELIANCE.NS", ticker), "ticker": ticker,
            "instrument_id": "NSE:" + ticker[:-3] + "-EQ", "rank": rank, "outcome": "SELECT",
            "decided_at": "2026-10-28T09:40:40+05:30",
            "valid_until": "2026-10-28T09:44:00+05:30",
            "evidence_at": "2026-10-28T09:40:00+05:30",
            "final_judge": "AI4", "orders_possible": False,
            "exit_plan": plan, "time_machine": {"status": "PASS", "plan_key": key}}


class LifecycleTests(unittest.TestCase):
    def test_running_worker_picks_up_ai_switch_on_next_cycle(self):
        settings_on = load_config(Path("examples/paper_lifecycle_config.json"))
        settings_on["ai_debate_enabled"] = True
        settings_off = {**settings_on, "ai_debate_enabled": False}
        observed = []

        def record(controller, **_kwargs):
            observed.append(controller.cfg["ai_debate_enabled"])
            return {"status": "OFFLINE_TEST"}

        with tempfile.TemporaryDirectory(dir=Path.cwd()) as folder, \
                patch("india_trader.paper_lifecycle.load_config",
                      side_effect=[settings_on, settings_on, settings_off]), \
                patch("india_trader.paper_lifecycle.PaperLifecycle.cycle", record), \
                patch("india_trader.paper_lifecycle.clock_time.sleep"), \
                redirect_stdout(io.StringIO()):
            code = main(["run", "--max-cycles", "2", "--state",
                         str(Path(folder) / "paper.json")])
        self.assertEqual(code, 0)
        self.assertEqual(observed, [True, False])

    def setUp(self):
        allow_synthetic_nifty500(self)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.state = root / "paper.json"
        self.engine = root / "engine.json"
        self.committee = root / "committee.json"
        self.engine.write_text(json.dumps({"day": DAY.date().isoformat(),
                                           "signals": [signal()],
                                           "orders_possible": False}), encoding="utf-8")
        self.committee.write_text(json.dumps({"day": DAY.date().isoformat(),
                                              "decisions": [decision()],
                                              "last_run": {"status": "DECISIONS_RECORDED"},
                                              "orders_possible": False}), encoding="utf-8")
        self.cfg = load_config(Path("examples/paper_lifecycle_config.json"))
        # This legacy suite explicitly tests the enabled AI4 selection and
        # protective paths; separate tests assert new AI-OFF defaults.
        self.cfg["ai_debate_enabled"] = True
        self.sectors = FakeSectors()

    def cycle(self, manager, now=DAY):
        return PaperLifecycle(self.cfg, self.state, manager,
                              sector_resolver=self.sectors).cycle(
            now, self.engine, self.committee)

    def read(self):
        return json.loads(self.state.read_text(encoding="utf-8"))

    def test_lifecycle_risk_gate_refuses_quote_below_stop(self):
        plan = {"mode": "PAPER_PLAN_ONLY", "status": "PLANNED", "ticker": "RELIANCE.NS",
                "side": "BUY_LONG_CASH", "date": DAY.date().isoformat(),
                "entry_reference": 103, "stop": 100.5, "target": 110,
                "flat_by_ist": "15:10", "trigger_at": DAY.isoformat()}
        _, order = size_trade(plan, self.cfg["_risk"], DAY)
        quote = {"ticker": "RELIANCE.NS", "price": 100.2,
                 "time": (DAY - timedelta(seconds=2)).isoformat()}
        verdict = PaperLifecycle(self.cfg, self.state, sector_resolver=self.sectors)._gate(
            order, quote, DAY, _blank(self.cfg))
        self.assertEqual(verdict["status"], "BLOCK")
        self.assertIn("QUOTE_AT_OR_BELOW_STOP", verdict["reasons"])

    def test_missing_blocked_or_mismatched_replay_never_enters(self):
        for change in ({"time_machine": None},
                       {"time_machine": {"status": "BLOCK"}},
                       {"time_machine": {"status": "PASS", "plan_key": "wrong"}}):
            with self.subTest(change=change):
                self.state.unlink(missing_ok=True)
                self.committee.write_text(json.dumps({"day": DAY.date().isoformat(),
                    "decisions": [{**decision(), **change}],
                    "last_run": {"status": "DECISIONS_RECORDED"},
                    "orders_possible": False}), encoding="utf-8")
                result = self.cycle(FakeManager())
                self.assertEqual(result["fills"], [])
                self.assertEqual(self.read()["positions"], [])

    def test_selected_signal_risk_checks_and_confirmed_fill_once(self):
        manager = FakeManager()
        first = self.cycle(manager)
        self.assertEqual(first["selected"], 1)
        self.assertEqual(len(first["fills"]), 1)
        self.assertTrue(first["fills"][0]["confirmed"])
        self.assertEqual(first["fills"][0]["side"], "BUY")
        saved = self.read()
        self.assertEqual(len(saved["positions"]), 1)
        self.assertLess(saved["cash_inr"], 100000)
        self.assertFalse(saved["orders_possible"])
        self.assertEqual(saved["orders"][0]["status"], "FILLED")
        second = self.cycle(manager)
        self.assertEqual(second["selected"], 0)
        self.assertEqual(len(self.read()["positions"]), 1)

    def test_ai_debate_off_buys_from_verified_signal_without_committee(self):
        self.cfg["ai_debate_enabled"] = False
        self.committee.unlink()
        with patch("india_trader.paper_lifecycle.fetch_chart", return_value=([], "offline")) as chart, \
                patch("india_trader.paper_lifecycle.run_machine", return_value={
                    "mc": {"pool_sessions": 30, "p_stop": 0.2}, "source": "offline"}) as replay:
            first = self.cycle(FakeManager())
            second = self.cycle(FakeManager())
        self.assertFalse(first["ai_debate_enabled"])
        self.assertEqual(first["selected"], 0)
        self.assertEqual(first["direct_candidates"], 1)
        self.assertEqual(len(first["fills"]), 1)
        self.assertEqual(len(self.read()["positions"]), 1)
        self.assertEqual(second["fills"], [])
        chart.assert_called_once()
        replay.assert_called_once()

    def test_ai_off_expired_handoff_explains_no_paper_order(self):
        self.cfg["ai_debate_enabled"] = False
        later = DAY + timedelta(minutes=6)
        result = self.cycle(FakeManager(), later)
        self.assertEqual(result["fills"], [])
        self.assertEqual(result["entry_wait"][0]["reason"], "SIGNAL_EXPIRED")
        self.assertEqual(self.read()["orders"], [])

    def test_ai_debate_on_requires_committee_selection(self):
        self.committee.unlink()
        result = self.cycle(FakeManager())
        self.assertTrue(result["ai_debate_enabled"])
        self.assertEqual(result["fills"], [])
        self.assertEqual(self.read()["positions"], [])

    def test_ai_debate_off_keeps_replay_and_signal_gates(self):
        self.cfg["ai_debate_enabled"] = False
        self.committee.unlink()
        with patch("india_trader.paper_lifecycle.fetch_chart", return_value=([], "offline")), \
                patch("india_trader.paper_lifecycle.run_machine", return_value={
                    "mc": {"pool_sessions": 30, "p_stop": 0.8}, "source": "offline"}):
            result = self.cycle(FakeManager())
        self.assertEqual(result["fills"], [])
        self.assertEqual(self.read()["positions"], [])
        self.state.unlink()
        bad = {**signal(), "exchange": "BSE"}
        self.engine.write_text(json.dumps({"day": DAY.date().isoformat(),
                                           "signals": [bad], "orders_possible": False}),
                               encoding="utf-8")
        with patch("india_trader.paper_lifecycle.fetch_chart") as chart:
            result = self.cycle(FakeManager())
        self.assertEqual(result["fills"], [])
        chart.assert_not_called()

    def test_ai_debate_setting_defaults_off_and_rejects_non_boolean(self):
        path = Path(self.temp.name) / "config.json"
        base = json.loads(Path("examples/paper_lifecycle_config.json").read_text(encoding="utf-8"))
        base.pop("ai_debate_enabled")
        path.write_text(json.dumps(base), encoding="utf-8")
        self.assertFalse(load_config(path)["ai_debate_enabled"])
        base["ai_debate_enabled"] = "false"
        path.write_text(json.dumps(base), encoding="utf-8")
        with self.assertRaises(ValueError):
            load_config(path)

    def test_autonomous_quantity_comes_from_budget_manager(self):
        results = []
        def capture(*args, **kwargs):
            result = size_trade(*args, **kwargs)
            results.append(result)
            return result
        with patch("india_trader.paper_lifecycle.size_trade", side_effect=capture) as sizing:
            result = self.cycle(FakeManager())
        self.assertEqual(len(result["fills"]), 1)
        self.assertEqual(sizing.call_count, 1)
        self.assertEqual(self.read()["orders"][0]["quantity"],
                         results[0][1]["quantity"])

    def test_autonomous_stop_target_are_exact_exit_planner_output(self):
        class FractionalOpeningManager(FakeManager):
            def fetch_candles(self, ticker, range_, interval, require_entry_ready, allow_yahoo):
                fetched = super().fetch_candles(ticker, range_, interval,
                                                require_entry_ready, allow_yahoo)
                if interval == 5:
                    for bar in fetched["bars"][:3]:
                        bar["high"], bar["low"] = 100.43, 99.51
                return fetched
        lifecycle = PaperLifecycle(self.cfg, self.state, FractionalOpeningManager(),
                                   sector_resolver=self.sectors)
        with patch("india_trader.paper_lifecycle.calculate_exit_plan",
                   wraps=exit_planner.calculate) as planner, \
                patch.object(lifecycle, "_gate", wraps=lifecycle._gate) as risk_gate:
            result = lifecycle.cycle(DAY, self.engine, self.committee)
        self.assertEqual(planner.call_count, 1)
        self.assertEqual(len(result["fills"]), 1)
        saved = self.read()
        order, position = saved["orders"][0], saved["positions"][0]
        plan = order["exit_plan"]
        proposal = risk_gate.call_args.args[0]
        self.assertEqual(plan["created_by"], "india-trader-exit")
        self.assertEqual(plan["tick_size_assumed"], 0.05)
        self.assertEqual(plan["stop"], 99.95)
        self.assertEqual(plan["stop"], order["stop_inr"])
        self.assertEqual(plan["target"], order["target_inr"])
        self.assertEqual(plan["stop"], proposal["stop"])
        self.assertEqual(plan["target"], proposal["target"])
        self.assertEqual(plan["stop"], position["stop_inr"])
        self.assertEqual(plan["target"], position["target_inr"])

    def test_bse_signal_cannot_enter_autonomous_paper_lifecycle(self):
        bse_signal = {**signal(), "id": SIGNAL_ID.replace("RELIANCE.NS", "500325.BO"),
                      "ticker": "500325.BO", "exchange": "BSE",
                      "instrument_id": "BSE:500325-EQ", "instrument_id_type": "BSE_EQ_SYMBOL"}
        bse_decision = {**decision(), "signal_id": bse_signal["id"],
                        "ticker": "500325.BO", "instrument_id": "BSE:500325-EQ"}
        self.engine.write_text(json.dumps({"day": DAY.date().isoformat(),
                                           "signals": [bse_signal],
                                           "orders_possible": False}), encoding="utf-8")
        self.committee.write_text(json.dumps({"day": DAY.date().isoformat(),
                                              "decisions": [bse_decision],
                                              "last_run": {"status": "DECISIONS_RECORDED"},
                                              "orders_possible": False}), encoding="utf-8")
        manager = FakeManager()
        result = self.cycle(manager)
        self.assertEqual(result["selected"], 0)
        self.assertEqual(result["fills"], [])
        self.assertEqual(manager.calls, [])

    def test_exit_runs_without_ai_and_records_net_pnl(self):
        manager = FakeManager()
        self.cycle(manager)
        self.committee.unlink()
        manager.price = 99
        exit_result = self.cycle(manager, DAY + timedelta(minutes=1))
        self.assertTrue(any(x["side"] == "SELL" for x in exit_result["fills"]))
        saved = self.read()
        self.assertEqual(saved["positions"], [])
        self.assertEqual(saved["trades"][0]["reason"], "STOP_OR_TRAIL")
        self.assertLess(saved["trades"][0]["net_pnl_inr"], 0)
        self.assertLess(saved["realized_pnl_inr"], 0)

    def test_intraday_ai_modes_strategy_hit_and_reject_through_close(self):
        for ai_enabled, accepted in ((True, True), (True, False),
                                     (False, True), (False, False)):
            with self.subTest(ai_enabled=ai_enabled, accepted=accepted):
                self.state.unlink(missing_ok=True)
                self.cfg["ai_debate_enabled"] = ai_enabled
                self.engine.write_text(json.dumps({
                    "day": DAY.date().isoformat(),
                    "signals": [signal()] if accepted else [],
                    "orders_possible": False}), encoding="utf-8")
                if not ai_enabled:
                    self.committee.unlink(missing_ok=True)
                manager = FakeManager()
                with patch("india_trader.paper_lifecycle.fetch_chart",
                           return_value=([], "offline")), \
                     patch("india_trader.paper_lifecycle.run_machine",
                           return_value={"mc": {"pool_sessions": 30,
                                                   "p_stop": 0.2},
                                         "source": "offline"}):
                    first = self.cycle(manager)
                self.assertEqual(any(f["side"] == "BUY" for f in first["fills"]), accepted)
                if accepted:
                    manager.price = 99
                    sold = self.cycle(manager, DAY + timedelta(minutes=1))
                    self.assertTrue(any(f["side"] == "SELL" for f in sold["fills"]))
                    self.assertEqual(self.read()["positions"], [])
                    self.assertEqual(len(self.read()["trades"]), 1)
                else:
                    self.assertEqual(self.read()["positions"], [])
                    self.assertEqual(self.read()["trades"], [])

    def test_target_and_time_cutoff_are_independent_exit_reasons(self):
        for price, when, reason in ((110, DAY + timedelta(minutes=1), "TARGET"),
                                    (103, DAY.replace(hour=15, minute=10), "TIME_FLAT")):
            with self.subTest(reason=reason):
                self.state.unlink(missing_ok=True)
                manager = FakeManager()
                self.cycle(manager)
                manager.price = price
                self.committee.unlink()
                result = self.cycle(manager, when)
                self.assertTrue(any(x["side"] == "SELL" for x in result["fills"]))
                self.assertEqual(self.read()["trades"][0]["reason"], reason)
                self.committee.write_text(json.dumps({"day": DAY.date().isoformat(),
                                                      "decisions": [decision()],
                                                      "last_run": {"status": "DECISIONS_RECORDED"},
                                                      "orders_possible": False}), encoding="utf-8")

    def test_multiple_selected_stocks_continue_through_risk_and_paper_broker(self):
        second_signal = {**signal(), "id": SIGNAL_ID.replace("RELIANCE", "TCS"),
                         "ticker": "TCS.NS", "instrument_id": "NSE:TCS-EQ"}
        second_decision = decision("TCS.NS", rank=2)
        self.engine.write_text(json.dumps({"day": DAY.date().isoformat(),
                                           "signals": [signal(), second_signal],
                                           "orders_possible": False}), encoding="utf-8")
        self.committee.write_text(json.dumps({"day": DAY.date().isoformat(),
                                              "decisions": [decision(), second_decision],
                                              "last_run": {"status": "DECISIONS_RECORDED"},
                                              "orders_possible": False}), encoding="utf-8")
        result = self.cycle(FakeManager())
        self.assertEqual(result["selected"], 2)
        self.assertEqual(len(result["fills"]), 2)
        self.assertEqual({x["ticker"] for x in self.read()["positions"]},
                         {"RELIANCE.NS", "TCS.NS"})

    def test_sector_cap_counts_open_holdings_and_pending_buy_reservations(self):
        second_signal = {**signal(), "id": SIGNAL_ID.replace("RELIANCE", "ONGC"),
                         "ticker": "ONGC.NS", "instrument_id": "NSE:ONGC-EQ"}
        second_decision = decision("ONGC.NS", rank=2)
        self.sectors.mapping["ONGC.NS"] = "Oil Gas & Consumable Fuels"
        self.cfg["max_sector_exposure_pct"] = 5
        self.engine.write_text(json.dumps({"day": DAY.date().isoformat(),
                                           "signals": [signal(), second_signal],
                                           "orders_possible": False}), encoding="utf-8")
        self.committee.write_text(json.dumps({"day": DAY.date().isoformat(),
                                              "decisions": [decision(), second_decision],
                                              "last_run": {"status": "DECISIONS_RECORDED"},
                                              "orders_possible": False}), encoding="utf-8")
        result = self.cycle(FakeManager(volume=20))
        self.assertEqual(result["selected"], 2)
        self.assertIn("SECTOR_EXPOSURE_LIMIT", result["entry_blocked"][0]["reasons"])
        saved = self.read()
        self.assertEqual(len([o for o in saved["orders"] if o["side"] == "BUY"]), 1)
        self.assertEqual(saved["orders"][0]["status"], "PARTIAL")
        exposure = (sum(p["average_cost_inr"] * p["quantity"] for p in saved["positions"]) +
                    sum(o["max_fill_price_inr"] * (o["quantity"] - o["filled_quantity"])
                        for o in saved["orders"] if o["status"] in ("PENDING", "PARTIAL")))
        self.assertLessEqual(exposure, 5000)
        self.assertEqual(saved["positions"][0]["sector"], "Oil Gas & Consumable Fuels")

    def test_emergency_stop_cancels_pending_buys_and_keeps_protective_exits(self):
        target = control_path(self.state)
        set_control(target, True, "test stop", DAY)
        manager = FakeManager(volume=20)
        stopped = self.cycle(manager)
        self.assertTrue(stopped["entry_control"]["halted"])
        self.assertEqual(stopped["fills"], [])
        self.assertEqual(manager.calls, [])
        set_control(target, False, "test resume", DAY)
        self.cycle(manager)
        self.assertEqual(self.read()["orders"][0]["status"], "PARTIAL")
        set_control(target, True, "test stop again", DAY)
        self.committee.unlink()
        manager.price = 99
        result = self.cycle(manager, DAY + timedelta(minutes=1))
        self.assertTrue(result["entry_control"]["halted"])
        self.assertTrue(any(fill["side"] == "SELL" for fill in result["fills"]))
        self.assertFalse(any(fill["side"] == "BUY" for fill in result["fills"]))
        self.assertEqual(self.read()["orders"][0]["status"], "CANCELLED")

    def test_lost_provider_cancels_pending_buy_and_blocks_new_entry(self):
        manager = FakeManager(volume=20)
        self.cycle(manager)
        self.assertEqual(self.read()["orders"][0]["status"], "PARTIAL")

        class NoProvider(FakeManager):
            def entry_provider_status(self, now):
                return {"can_probe": False, "eligible": [],
                        "status": {"UPSTOX": "EXPIRED", "FYERS": "NOT_CONFIGURED"}}

        blocked = NoProvider(volume=20)
        result = self.cycle(blocked, DAY + timedelta(minutes=1))
        self.assertEqual(result["entry_blocked"][0]["reason"], "NO_VALID_DATA_PROVIDER")
        self.assertEqual(self.read()["orders"][0]["status"], "CANCELLED")
        self.assertFalse(any(fill["side"] == "BUY" for fill in result["fills"]))

    def test_invalid_emergency_control_fails_closed_for_new_entries(self):
        control_path(self.state).write_text("{bad", encoding="utf-8")
        result = self.cycle(FakeManager())
        self.assertEqual(result["entry_control"]["reason"], "ENTRY_CONTROL_INVALID")
        self.assertEqual(result["fills"], [])

    def test_independent_risk_manager_blocks_configured_ticker(self):
        self.cfg["_risk"]["blocked"].add("RELIANCE.NS")
        result = self.cycle(FakeManager())
        self.assertEqual(result["fills"], [])
        self.assertIn("BLOCKED_TICKER", result["entry_blocked"][0]["reasons"])
        self.assertEqual(result["fills"], [])
        self.assertEqual(self.read()["positions"], [])

    def test_tampered_paper_proposal_is_refused_after_ai_select(self):
        lifecycle = PaperLifecycle(self.cfg, self.state, FakeManager(),
                                   sector_resolver=self.sectors)
        original = lifecycle._gate
        def tampered_gate(proposal, quote, now, state):
            proposal["quantity"] += 1
            return original(proposal, quote, now, state)
        with patch.object(lifecycle, "_gate", side_effect=tampered_gate):
            result = lifecycle.cycle(DAY, self.engine, self.committee)
        self.assertEqual(result["fills"], [])
        self.assertIn("ORDER_CHANGED", result["entry_blocked"][0]["reasons"])
        self.assertEqual(self.read()["positions"], [])

    def test_ai_unavailable_blocks_new_entry_and_trailing_stop_works_after_fill(self):
        self.committee.write_text(json.dumps({"day": DAY.date().isoformat(),
                                              "decisions": [decision()],
                                              "last_run": {"status": "AI_UNAVAILABLE_NO_SELECTION"},
                                              "orders_possible": False}), encoding="utf-8")
        blocked = self.cycle(FakeManager())
        self.assertEqual(blocked["fills"], [])
        self.assertEqual(self.read()["positions"], [])
        self.committee.write_text(json.dumps({"day": DAY.date().isoformat(),
                                              "decisions": [decision()],
                                              "last_run": {"status": "DECISIONS_RECORDED"},
                                              "orders_possible": False}), encoding="utf-8")
        manager = FakeManager()
        self.cycle(manager)
        self.committee.unlink()
        manager.price = 102.5
        result = self.cycle(manager, DAY + timedelta(minutes=1))
        self.assertEqual(result["fills"][0]["side"], "SELL")
        self.assertEqual(self.read()["trades"][0]["reason"], "STOP_OR_TRAIL")

    def test_partial_fill_respects_one_bar_volume_cap_and_restart(self):
        manager = FakeManager(volume=20)
        first = self.cycle(manager)
        self.assertEqual(first["fills"][0]["quantity"], 2)
        self.assertEqual(self.read()["orders"][0]["status"], "PARTIAL")
        same_bar = self.cycle(manager)
        self.assertEqual(same_bar["fills"], [])
        next_bar = self.cycle(manager, DAY + timedelta(minutes=1))
        self.assertEqual(next_bar["fills"][0]["quantity"], 2)
        self.assertEqual(len(self.read()["orders"]), 1)

    def test_partial_exit_remains_pending_until_later_completed_bar(self):
        manager = FakeManager()
        self.cycle(manager)
        self.committee.unlink()
        manager.price = 99
        manager.volume = 20
        first = self.cycle(manager, DAY + timedelta(minutes=1))
        self.assertEqual(first["fills"][0]["quantity"], 2)
        self.assertEqual(first["fills"][0]["status"], "PARTIAL")
        same = self.cycle(manager, DAY + timedelta(minutes=1))
        self.assertEqual(same["fills"], [])
        later = self.cycle(manager, DAY + timedelta(minutes=2))
        self.assertEqual(later["fills"][0]["quantity"], 2)
        self.assertEqual(self.read()["trades"][0]["reason"], "STOP_OR_TRAIL")

    def test_unverified_feed_and_expired_decision_never_fill(self):
        manager = FakeManager(ready=False)
        result = self.cycle(manager)
        self.assertEqual(result["fills"], [])
        self.assertEqual(self.read()["positions"], [])
        self.committee.write_text(json.dumps({"day": DAY.date().isoformat(),
                                              "decisions": [{**decision(),
                                                             "valid_until":
                                                             "2026-10-28T09:41:00+05:30"}],
                                              "last_run": {"status": "DECISIONS_RECORDED"},
                                              "orders_possible": False}), encoding="utf-8")
        result = self.cycle(FakeManager())
        self.assertEqual(result["selected"], 0)
        self.assertEqual(result["fills"], [])

    def test_exit_feed_outage_keeps_position_open_and_marks_value_unknown(self):
        manager = FakeManager()
        self.cycle(manager)
        self.committee.unlink()
        manager.ready = False
        result = self.cycle(manager, DAY + timedelta(minutes=1))
        self.assertEqual(result["fills"], [])
        self.assertEqual(result["exit_data_unavailable"][0]["ticker"], "RELIANCE.NS")
        self.assertIsNone(result["unrealized_pnl_inr"])
        self.assertEqual(len(self.read()["positions"]), 1)

    def test_new_gemini_cycle_summary_uses_active_contract_without_relabeling_legacy(self):
        from india_trader.strategy_contracts import CANDIDATES, LEGACY
        self.cfg['ai_debate_enabled'] = False
        self.cfg['intraday_strategy_version'] = CANDIDATES['intraday']
        manager = FakeManager()
        result = self.cycle(manager, datetime(2026, 11, 1, 10, tzinfo=IST))
        saved = self.read()
        self.assertEqual(result['strategy_version'], CANDIDATES['intraday'])
        self.assertEqual(saved['last_cycle']['strategy_version'], saved['active_strategy_version'])
        self.assertEqual(saved['orders'], [])
        self.assertEqual(saved['cash_inr'], self.cfg['initial_capital_inr'])
        self.assertEqual(manager.calls, [])
        self.cfg['intraday_strategy_version'] = LEGACY['intraday']
        result = self.cycle(manager, datetime(2026, 11, 1, 10, tzinfo=IST))
        self.assertEqual(result['strategy_version'], LEGACY['intraday'])

    def test_closed_market_does_not_fetch_or_fill(self):
        manager = FakeManager()
        result = self.cycle(manager, datetime(2026, 11, 1, 10, tzinfo=IST))
        self.assertEqual(result["fills"], [])
        self.assertEqual(manager.calls, [])


if __name__ == "__main__":
    unittest.main()
