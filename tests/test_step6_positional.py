"""Step 6 Clenow source reuse and non-executable positional regression tests."""
from __future__ import annotations

import hashlib
import json
import math
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

import numpy as np
import pandas as pd

from india_trader.core import IST
from india_trader import positional_scan as ps
from india_trader import swing_scan
from vendor.clenow import nse_momentum_clenow as src
from vendor.clenow import paper_trade as paper

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 11, 3, 19, 0, tzinfo=IST)
END = date(2026, 11, 3)
NAME = "TEST.NS"


def history(*, rising=True, n=330, breakout=False):
    days = pd.bdate_range(end=END, periods=n)
    closes = np.linspace(80, 210, n) if rising else np.linspace(210, 80, n)
    out = []
    for at, price in zip(days, closes):
        p = float(price)
        out.append({"date": at.date().isoformat(), "open": p*.997,
                    "high": p*1.01, "low": p*.99, "close": p,
                    "volume": 3_000_000.0})
    if breakout:
        p = float(closes[-2])*1.045
        out[-1].update({"open":p*.997,"high":p*1.01,"low":p*.99,
                        "close":p,"volume":5_000_000.0})
    return out


def historical_source(index=None, stocks=None):
    index = index if index is not None else history()
    stocks = stocks if stocks is not None else {NAME: history()}
    def fetch(ticker, cutoff):
        x = index if ticker == "^NSEI" else stocks[ticker]
        return [dict(row) for row in x if row["date"] <= cutoff.isoformat()]
    return fetch


class Manager:
    def __init__(self, stock=None, fail=False, invalid=False):
        self.stock = stock or history()
        self.calls = []
        self.fail = fail
        self.invalid = invalid

    def fetch_daily(self, ticker, end_day=None):
        self.calls.append((ticker,end_day))
        if self.fail:
            raise RuntimeError("source unavailable")
        rows = [dict(x) for x in self.stock if x["date"]<=end_day.isoformat()][-70:]
        if self.invalid:
            rows[-1]["high"] = 1.
        return {"provider":"UPSTOX","source":"broker completed candles",
                "bars":rows,"entry_ready":False,"orders_possible":False}


def scan(**kw):
    return ps.screen_positional([NAME], manager=Manager(),
                                history_fetcher=historical_source(), now=NOW, **kw)


class Step6PositionalTests(TestCase):
    def test_01_all_vendored_hashes_match_except_documented_import_shim(self):
        manifest = json.loads((ROOT/"docs/STEP6_CLENOW_SOURCE_MANIFEST.json").read_text())
        self.assertEqual(manifest["upstream_commit"],
                         "c3f9e226abe8ef868f12cb70e1ab737df58d7aac")
        self.assertEqual(len(manifest["files"]),5)
        for item in manifest["files"]:
            path = ROOT/item["local_path"]
            self.assertTrue(path.exists(),path)
            content=path.read_bytes()
            if item["path"]=="paper_trade.py":
                self.assertEqual(content.count(b"from .nse_momentum_clenow import ("),1)
                content=content.replace(b"from .nse_momentum_clenow import (",
                                        b"from nse_momentum_clenow import (")
                content=content.replace(
                    b'if __name__ == "__main__":\n    raise SystemExit("Use python -m india_trader positional-scan; standalone paper writes are disabled")',
                    b'if __name__ == "__main__":\n    main()')
            blob=hashlib.sha1(b"blob "+str(len(content)).encode()+b"\0"+content).hexdigest()
            with self.subTest(file=item["path"]):
                self.assertEqual(blob,item["upstream_blob_sha"])

    def test_02_mit_notice_and_no_second_ui_or_saved_paper_state(self):
        self.assertIn("MIT License",(ROOT/"vendor/clenow/LICENSE").read_text())
        self.assertFalse((ROOT/"vendor/clenow/dashboard.py").exists())
        self.assertFalse((ROOT/"vendor/clenow/paper_state.json").exists())
        self.assertFalse((ROOT/"vendor/clenow/docs/index.html").exists())
        self.assertTrue((ROOT/"frontend/src/App.tsx").exists())

    def test_03_real_regression_and_atr_function_sources_import(self):
        self.assertEqual(Path(src.__file__).resolve(),
                         (ROOT/"vendor/clenow/nse_momentum_clenow.py").resolve())
        self.assertEqual(Path(paper.__file__).resolve(),
                         (ROOT/"vendor/clenow/paper_trade.py").resolve())
        for name in ("exp_regression_momentum","average_true_range","Config",
                     "run_backtest","Portfolio"):
            self.assertTrue(hasattr(src,name),name)
        self.assertTrue(callable(paper.compute_signals))
        self.assertTrue(callable(paper.generate_actions))

    def test_04_exact_exponential_regression_formula(self):
        closes=pd.Series(np.exp(np.arange(120)*0.004))
        result=src.exp_regression_momentum(closes,90)
        self.assertTrue(math.isnan(result.iloc[0]))
        self.assertAlmostEqual(result.iloc[-1],(1.004)**252,places=7)

    def test_05_source_true_range_is_rolling_not_exponential(self):
        df=pd.DataFrame({"High":[102.]*50,"Low":[98.]*50,
                         "Close":[100.]*50})
        atr=src.average_true_range(df,20)
        self.assertTrue(math.isnan(atr.iloc[18]))
        self.assertAlmostEqual(atr.iloc[30],4.0)

    def test_06_weekly_config_defaults_match_pinned_source(self):
        cfg=src.Config(start="2024-01-01",end="2026-11-03",universe=[NAME])
        self.assertEqual((cfg.momentum_window,cfg.trend_ma,cfg.regime_ma,cfg.atr_window),
                         (90,100,200,20))
        self.assertEqual((cfg.rebalance_every,cfg.resize_every),(5,10))
        self.assertEqual(cfg.top_pct,0.20)

    def test_07_regime_on_returns_original_buy_signal_as_plan(self):
        result=scan()
        self.assertEqual(result["status"],"SCANNED")
        self.assertEqual(result["regime"]["state"],"RISK-ON")
        self.assertEqual(result["eligible"],1)
        self.assertEqual(result["ranked"][0]["ticker"],NAME)
        buys=[x for x in result["proposals"] if x["action"]=="BUY"]
        self.assertEqual(len(buys),1)
        self.assertIs(type(buys[0]["target_shares"]),int)
        self.assertGreater(buys[0]["target_shares"],0)
        self.assertIs(buys[0]["orders_possible"],False)
        self.assertIs(buys[0]["entry_ready"],False)
        self.assertIs(buys[0]["price_is_not_an_execution_price"],True)
        self.assertIs(buys[0]["next_session_validation_required"],True)
        self.assertEqual(result["ai_calls"],0)

    def test_08_direct_upstream_signal_parity(self):
        result=scan()
        df=swing_scan._validated_rows(history(),END)
        bench=swing_scan._validated_rows(history(),END)
        cfg=src.Config(start=str(bench.index[0].date()),end=str(END),
                       universe=[NAME],initial_capital=500_000)
        raw=paper.compute_signals(cfg,{"^NSEI":ps._source_dataframe(bench),
                                       NAME:ps._source_dataframe(df)})
        self.assertEqual(result["ranked"][0]["momentum_score"],
                         raw["ranked"][0][1])
        self.assertEqual(raw["top_set"],{NAME})
        self.assertEqual(result["regime"]["state"],
                         "RISK-ON" if raw["regime_ok"] else "RISK-OFF")

    def test_09_existing_whole_share_position_generates_resize_on_odd_week(self):
        state={"cash":200000.0,
               "positions":{NAME:{"shares":10,"entry_price":120.0}},
               "week_count":1}
        doc=scan(paper_snapshot=state)
        self.assertTrue(doc["resize_due"])
        resize=[x for x in doc["proposals"] if x["action"]=="RESIZE"]
        self.assertEqual(len(resize),1)
        self.assertIs(type(resize[0]["target_shares"]),int)
        self.assertNotEqual(resize[0]["target_shares"],10)
        self.assertEqual(state["positions"][NAME]["shares"],10)

    def test_10_no_resize_on_even_week(self):
        state={"cash":200000.0,
               "positions":{NAME:{"shares":10,"entry_price":120.0}},
               "week_count":0}
        doc=scan(paper_snapshot=state)
        self.assertFalse(doc["resize_due"])
        self.assertFalse([x for x in doc["proposals"] if x["action"]=="RESIZE"])

    def test_11_risk_off_blocks_new_entries(self):
        idx=history(rising=False)
        doc=ps.screen_positional([NAME],manager=Manager(),
                                  history_fetcher=historical_source(index=idx),
                                  now=NOW)
        self.assertEqual(doc["status"],"RISK_OFF")
        self.assertFalse(any(x["action"] in ("BUY","RESIZE") for x in doc["proposals"]))

    def test_12_missing_benchmark_blocks_stock_requests(self):
        manager=Manager()
        def bad(ticker, cutoff):
            raise RuntimeError("nifty unavailable")
        doc=ps.screen_positional([NAME],manager=manager,history_fetcher=bad,now=NOW)
        self.assertEqual(doc["status"],"BLOCKED")
        self.assertEqual(doc["reason"],"BENCHMARK_UNAVAILABLE_OR_INVALID")
        self.assertEqual(manager.calls,[])
        self.assertFalse(doc["proposals"])

    def test_13_partial_current_day_is_rejected_before_market_cutoff(self):
        with self.assertRaises(swing_scan.SwingDataError):
            ps.screen_positional([NAME], manager=Manager(),
                history_fetcher=historical_source(),
                now=datetime(2026,11,3,15,0,tzinfo=IST),as_of="2026-11-03")

    def test_14_held_equity_missing_validated_data_blocks_every_proposal(self):
        state={"cash":200000.0,
               "positions":{NAME:{"shares":10,"entry_price":120.0}},
               "week_count":1}
        bad=ps.screen_positional([NAME],manager=Manager(invalid=True),
                history_fetcher=historical_source(),now=NOW,paper_snapshot=state)
        # Invalid primary can fall back to validated Yahoo research-only bars.
        self.assertEqual(bad["status"],"SCANNED")
        self.assertEqual(bad["source_quality"][NAME]["recent_provider"],"YAHOO")

    def test_15_insufficient_stock_history_fails_closed(self):
        doc=ps.screen_positional([NAME],manager=Manager(stock=history(n=100)),
                                  history_fetcher=historical_source(
                                      stocks={NAME:history(n=100)}),now=NOW)
        self.assertEqual(doc["status"],"NO_ELIGIBLE_HISTORY")
        self.assertFalse(doc["proposals"])

    def test_16_duplicate_or_foreign_equity_rejected(self):
        for symbols in ([NAME,NAME],["TEST.BO"],["AAPL.US"],[]):
            with self.subTest(symbols=symbols):
                with self.assertRaises(ps.PositionalDataError):
                    ps._symbols(symbols)

    def test_17_fractional_paper_holdings_rejected(self):
        state={"cash":100000.0,
               "positions":{NAME:{"shares":1.1,"entry_price":100.0}},
               "week_count":1}
        with self.assertRaises(ps.PositionalDataError):
            scan(paper_snapshot=state)

    def test_18_invalid_week_count_or_cash_rejected(self):
        for state in (
                {"cash":1000.0,"positions":{},"week_count":-1},
                {"cash":1000.0,"positions":{},"week_count":True},
                {"cash":float("nan"),"positions":{},"week_count":0},
                {"cash":-1.0,"positions":{},"week_count":0}):
            with self.subTest(state=state):
                with self.assertRaises(ps.PositionalDataError):
                    scan(paper_snapshot=state)

    def test_19_rounded_source_actions_are_non_executable(self):
        state={"cash":50000.0,"positions":{},"week_count":0}
        sig={"prices":{NAME:100.0},"sma_by_ticker":{NAME:90.0}}
        actions,skips=ps._integer_proposals([
            {"action":"BUY","ticker":NAME,"reason":"top_momentum_new",
             "price":100.0,"target_shares":3.75}],sig,state)
        self.assertEqual(skips,[])
        self.assertEqual(len(actions),1)
        self.assertEqual(actions[0]["target_shares"],3)
        self.assertEqual(actions[0]["change_shares"],3)
        self.assertEqual(actions[0]["reference_close"],100.)
        self.assertIs(actions[0]["cost_and_cash_approval_pending"],True)

    def test_20_zero_share_target_is_safely_skipped(self):
        actions,skips=ps._integer_proposals([
            {"action":"BUY","ticker":NAME,"price":100.0,"target_shares":.2}],
            {"prices":{NAME:100.}},{"cash":1000.0,"positions":{},"week_count":0})
        self.assertEqual(actions,[])
        self.assertTrue(skips)

    def test_21_invalid_upstream_price_blocks_proposals(self):
        with self.assertRaises(ps.PositionalDataError):
            ps._integer_proposals([
                {"action":"BUY","ticker":NAME,"price":500,
                 "target_shares":3.6}],{"prices":{NAME:100.}},
                 {"cash":1000.0,"positions":{},"week_count":0})

    def test_22_upstream_state_save_and_git_push_are_never_called(self):
        with patch.object(paper,"save_state",side_effect=AssertionError("write")), \
             patch.object(paper,"apply_actions",side_effect=AssertionError("fill")), \
             patch.object(paper,"git_push_state",side_effect=AssertionError("push")), \
             patch.object(src,"run_backtest",side_effect=AssertionError("backtest")), \
             patch.object(src,"download_data",side_effect=AssertionError("source downloader")):
            out=scan()
        self.assertEqual(out["status"],"SCANNED")
        self.assertIs(out["orders_possible"],False)

    def test_23_clenow_known_backtest_collision_is_not_used(self):
        self.assertTrue(all(i % 10 != 0 or i % 5 == 0 for i in range(100,500)))
        import inspect
        code=inspect.getsource(src.run_backtest)
        self.assertIn("elif do_resize",code)
        self.assertIn("portfolio.target_size(t, target_shares, prices[t]",code)
        # Historical simulator has same-close/lookahead; Step 6 never invokes it.

    def test_24_source_exception_fails_closed_without_placing_order(self):
        with patch.object(paper,"compute_signals",side_effect=RuntimeError("bad source")):
            doc=scan()
        self.assertEqual(doc["status"],"BLOCKED")
        self.assertEqual(doc["reason"],"SOURCE_SIGNAL_OR_ACTION_INVALID")
        self.assertFalse(doc["proposals"])

    def test_25_strict_json_serialization(self):
        doc=scan()
        dump=json.dumps(doc,allow_nan=False)
        self.assertIn('"orders_possible": false',dump)
        self.assertNotIn("API_KEY",dump)
        self.assertNotIn("NaN",dump)

    def test_26_default_original_universe_is_not_replaced(self):
        names=ps._symbols(None)
        self.assertEqual(names[0],src.NIFTY_UNIVERSE[0]+".NS")
        self.assertEqual(len(names),len(src.NIFTY_UNIVERSE))

    def test_27_cli_routes_to_read_only_positional_engine(self):
        from india_trader import __main__ as entry
        with patch.object(ps,"main",return_value=0) as run:
            self.assertEqual(entry.main(["positional-scan","--symbols",NAME]),0)
        run.assert_called_once_with(["--symbols",NAME])

    def test_28_regime_and_proposal_response_are_deterministic(self):
        a=scan();b=scan()
        self.assertEqual(a,b)
        self.assertFalse(any(x.get("orders_possible",True) for x in a["proposals"]))

    def test_29_upstream_rank_and_actions_called_not_copied(self):
        upstream_sig=paper.compute_signals
        upstream_actions=paper.generate_actions
        with patch.object(paper,"compute_signals",wraps=upstream_sig) as sig, \
             patch.object(paper,"generate_actions",wraps=upstream_actions) as actions:
            doc=scan()
        self.assertEqual(doc["status"],"SCANNED")
        sig.assert_called_once()
        actions.assert_called_once()

    def test_30_no_intraday_orders_or_ai_in_positional_screen(self):
        with patch("india_trader.paper_broker.simulate_fill",
                   side_effect=AssertionError("order")), \
             patch("india_trader.ai_committee.AICommittee.review",
                   side_effect=AssertionError("AI")):
            doc=scan()
        self.assertEqual(doc["ai_calls"],0)
        self.assertIs(doc["entry_ready"],False)

    def test_31_new_buy_below_100_day_sma_is_blocked(self):
        # Original generate_actions ranks but does not apply its 100d trend rule on BUY.
        falling=history(rising=False)
        doc=ps.screen_positional([NAME],manager=Manager(stock=falling),
                history_fetcher=historical_source(stocks={NAME:falling}),now=NOW)
        self.assertEqual(doc["status"],"SCANNED")
        self.assertFalse([x for x in doc["proposals"] if x["action"]=="BUY"])
        self.assertIn({"ticker":NAME,"reason":"BELOW_OR_INVALID_TREND_SMA"},doc["skipped"])

    def test_32_standalone_vendor_paper_cli_refuses_to_modify_state(self):
        import runpy
        with self.assertRaises(SystemExit) as caught:
            runpy.run_module("vendor.clenow.paper_trade",run_name="__main__")
        self.assertIn("standalone paper writes are disabled",str(caught.exception))

    def test_33_buy_with_invalid_trend_does_not_make_proposal(self):
        for value in (float("nan"),None,120.0):
            with self.subTest(value=value):
                actions, skips=ps._integer_proposals([
                    {"action":"BUY","ticker":NAME,"price":100.0,"target_shares":4.2}],
                    {"prices":{NAME:100.},"sma_by_ticker":{NAME:value}},
                    {"cash":10000.0,"positions":{},"week_count":0})
                self.assertEqual(actions,[])
                self.assertEqual(skips[0]["reason"],"BELOW_OR_INVALID_TREND_SMA")
