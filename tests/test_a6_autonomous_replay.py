"""Saved synthetic sessions replayed through the real paper engine, without future bars."""
from datetime import date, datetime, time, timedelta
import json
from pathlib import Path
import tempfile
import unittest

from tests.nifty500_fixture import allow_synthetic_nifty500
from india_trader.ai_committee import AICommittee, load_config as ai_config
from india_trader.core import IST
from india_trader.market_engine import ContinuousMarketEngine
from india_trader.paper_accounting import report as account_report, reconcile
from india_trader.paper_lifecycle import PaperLifecycle, load_config as paper_config
from india_trader.time_machine import normalize_plan, run_machine
from tests.test_ai_committee import FakeAdapter
from tests.test_paper_lifecycle import FakeSectors


DATA = Path(__file__).parent / "fixtures/a6_saved_sessions.json"
HISTORY = Path(__file__).parent / "fixtures/a6_time_machine_history.json"


class SavedFeed:
    def __init__(self, session):
        self.session = session
        self.now = None
        self.returned_bar_ends = []
        self.returned_quote_times = []

    def bars(self, interval, now):
        rows = self.session["bars_5m" if interval == 5 else "bars_1m"]
        visible = [row for row in rows if datetime.fromisoformat(row["timestamp"]) +
                   timedelta(minutes=interval) <= now]
        if visible:
            self.returned_bar_ends.append(
                datetime.fromisoformat(visible[-1]["timestamp"]) + timedelta(minutes=interval))
        return visible

    def broad(self, batch, now):
        bars = self.bars(5, now)
        return ({batch[0]: {"t": [int(datetime.fromisoformat(b["timestamp"]).timestamp())
                                 for b in bars],
                            "o": [b["open"] for b in bars],
                            "h": [b["high"] for b in bars],
                            "l": [b["low"] for b in bars],
                            "c": [b["close"] for b in bars],
                            "v": [b["volume"] for b in bars],
                            "meta": {"data_provider": "saved synthetic candles"}}}, {})

    def fetch_candles(self, ticker, range_, interval, require_entry_ready, allow_yahoo):
        assert ticker == self.session["ticker"] and require_entry_ready and not allow_yahoo
        rows = self.bars(interval, self.now)
        assert rows and self.returned_bar_ends[-1] <= self.now
        return {"source": "saved synthetic broker fixture", "provider": "UPSTOX",
                "entry_ready": True, "bars": rows}

    def fetch_quote(self, ticker, require_fresh, max_age_seconds=30):
        assert ticker == self.session["ticker"] and require_fresh
        rows = [row for row in self.session["quotes"]
                if datetime.fromisoformat(row["time"]) <= self.now]
        assert rows
        row = rows[-1]
        self.returned_quote_times.append(datetime.fromisoformat(row["time"]))
        assert self.returned_quote_times[-1] <= self.now
        return {**row, "ticker": ticker, "provider": "UPSTOX", "entry_ready": True,
                "bid_quantity": 100000, "ask_quantity": 100000,
                "currency": "INR"}


def saved_history(session):
    chart = json.loads(HISTORY.read_text(encoding="utf-8"))
    part = chart["chart"]["result"][0]
    if session["date"] != "2026-10-28":
        for bar in session["bars_5m"]:
            part["timestamp"].append(int(datetime.fromisoformat(bar["timestamp"]).timestamp()))
            for key in ("open", "high", "low", "close", "volume"):
                part["indicators"]["quote"][0][key].append(bar[key])
        part["meta"]["regularMarketTime"] = int(
            (datetime.fromisoformat(session["bars_5m"][-1]["timestamp"]) +
             timedelta(minutes=5)).timestamp())
    return json.dumps(chart).encode()


class AutonomousReplayTests(unittest.TestCase):
    def setUp(self):
        allow_synthetic_nifty500(self)

    def test_three_saved_sessions_apply_as_of_gate_and_reconcile_net_pnl(self):
        archive = json.loads(DATA.read_text(encoding="utf-8"))
        self.assertEqual(archive["source"], "SYNTHETIC_OFFLINE_FIXTURE")
        self.assertEqual([s["condition"] for s in archive["sessions"]],
                         ["target", "stop", "flat"])
        with tempfile.TemporaryDirectory(prefix="a6-replay-", dir=Path.cwd()) as folder:
            root = Path(folder)
            state = root / "trader/state"
            state.mkdir(parents=True)
            engine_path = state / "market-engine.json"
            committee_path = state / "ai-committee.json"
            paper_path = state / "paper-lifecycle.json"
            # Replay evidence is produced by the committee in this scenario.
            cfg = paper_config(Path("examples/paper_lifecycle_config.json"))
            cfg["ai_debate_enabled"] = True
            outcomes = []
            for session in archive["sessions"]:
                day = date.fromisoformat(session["date"])
                at = datetime.combine(day, time(9, 41), IST)
                feed = SavedFeed(session)
                feed.now = at
                engine = ContinuousMarketEngine([session["ticker"]], engine_path, feed,
                                                feed.broad)
                scanned = engine.cycle(at)
                signals = scanned["detailed"]["new_signals"] if scanned["detailed"] else []
                if session["condition"] == "flat":
                    self.assertEqual(signals, [])
                    paper = PaperLifecycle(dict(cfg), paper_path, feed,
                                           sector_resolver=FakeSectors())
                    self.assertEqual(paper.cycle(at, engine_path, committee_path)["fills"], [])
                    outcomes.append("NO_ENTRY")
                    continue
                self.assertEqual(len(signals), 1)
                history = saved_history(session)
                replays = []

                def replay(plan, now):
                    result = run_machine(history, normalize_plan(plan), now, replays=100,
                                         source="saved synthetic history")
                    replays.append(result)
                    return result

                committee = AICommittee(ai_config(), committee_path, FakeAdapter(),
                                        sleep=lambda _: None, time_machine_runner=replay)
                selected = committee.review(engine_path, now=at)
                self.assertEqual(selected["decisions"][0]["time_machine"]["status"], "PASS")
                self.assertLess(replays[0]["mc"]["pool_to"], session["date"])
                self.assertLessEqual(datetime.fromisoformat(replays[0]["data"]["as_of"]), at)
                entry = at.replace(minute=42, second=0)
                feed.now = entry
                paper = PaperLifecycle(dict(cfg), paper_path, feed,
                                       sector_resolver=FakeSectors())
                bought = paper.cycle(entry, engine_path, committee_path)
                self.assertEqual([f["side"] for f in bought["fills"]], ["BUY"], bought)
                exit_at = entry + timedelta(minutes=1)
                feed.now = exit_at
                sold = paper.cycle(exit_at, engine_path, committee_path)
                self.assertEqual([f["side"] for f in sold["fills"]], ["SELL"])
                self.assertTrue(all(stamp <= exit_at for stamp in feed.returned_bar_ends))
                self.assertTrue(all(stamp <= exit_at for stamp in feed.returned_quote_times))
                outcomes.append("EXITED")

            ledger = json.loads(paper_path.read_text(encoding="utf-8"))
            account = account_report(ledger)
            self.assertEqual(outcomes, ["EXITED", "EXITED", "NO_ENTRY"])
            self.assertEqual(len(account["trade_history"]), 2)
            self.assertEqual(account["open_positions"], [])
            self.assertEqual(reconcile(ledger)["status"], "BALANCED")
            trades = account["trade_history"]
            self.assertGreater(trades[0]["net_pnl_inr"], 0)
            self.assertLess(trades[1]["net_pnl_inr"], 0)
            for trade in trades:
                self.assertGreater(trade["entry_fee_inr"], 0)
                self.assertGreater(trade["exit_fee_inr"], 0)
                gross = (trade["exit_price_inr"] - trade["entry_price_inr"]) * trade["quantity"]
                self.assertAlmostEqual(trade["net_pnl_inr"],
                                       gross - trade["entry_fee_inr"] - trade["exit_fee_inr"],
                                       places=2)
            fills = [e for e in ledger["events"] if e["kind"] == "SIMULATED_FILL"]
            self.assertEqual(len(fills), 4)
            self.assertTrue(all(e["slippage_inr"] > 0 for e in fills))
            self.assertAlmostEqual(account["realized_pnl_inr"],
                                   sum(t["net_pnl_inr"] for t in trades), places=2)


if __name__ == "__main__":
    unittest.main()
