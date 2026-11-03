"""Step 7: immutable, fail-closed historical research and PIT provenance gates."""
from __future__ import annotations

from datetime import date, datetime, timedelta
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

from india_trader.core import IST
from india_trader import research_history as provenance
from india_trader import swing_scan, positional_scan


NOW = datetime(2026, 11, 3, 19, 0, tzinfo=IST)
DAY = date(2026, 11, 3)
TICKER = "TEST.NS"


def rows(*, breakout=True, periods=330):
    days = pd.bdate_range(end=DAY, periods=periods)
    close = np.linspace(80.0, 210.0, periods)
    bars = []
    for stamp, value in zip(days, close):
        price = float(value)
        bars.append({"date":stamp.date().isoformat(),
                     "open":price*.998, "high":price*1.008,
                     "low":price*.992, "close":price,
                     "volume":2_000_000.0})
    if breakout:
        close = float(bars[-2]["close"])*1.045
        bars[-1].update({"open":close*.998, "high":close*1.008,
                         "low":close*.990, "close":close, "volume":5_000_000.0})
    return bars


def frame(*, breakout=True):
    return swing_scan._validated_rows(rows(breakout=breakout), DAY)


def source(ticker, cutoff):
    selected = rows(breakout=False) if ticker == "^NSEI" else rows()
    return [dict(r) for r in selected if r["date"] <= cutoff.isoformat()]


class Provider:
    def __init__(self, bad=False):
        self.calls = []
        self.bad = bad

    def fetch_daily(self, ticker, end_day=None):
        self.calls.append((ticker, end_day))
        candles = [dict(row) for row in rows() if row["date"] <= end_day.isoformat()][-70:]
        if self.bad:
            candles[-1]["high"] = 1.0
        return {"provider":"UPSTOX","source":"Completed broker daily",
                "bars":candles, "entry_ready":False,"orders_possible":False}


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "immutable"
        self.store = provenance.ResearchArchive(self.root)

    def capture(self, **kw):
        return self.store.capture_daily(TICKER, frame(), DAY, {
            "recent_provider":"UPSTOX","history_provider":"YAHOO",
            "recent_bars":70,"verified_overlap":20,
            "latest_date":DAY.isoformat(), "bars":330,
            "corporate_actions_verified":False},
            observed_at=NOW, **kw)

    def test_01_daily_archive_roundtrip_has_complete_eod_history(self):
        result = self.capture()
        document = self.store.read(result["snapshot_id"])
        self.assertEqual(document["schema"],1)
        self.assertEqual(document["type"],"DAILY_BARS")
        self.assertEqual(document["symbol"],TICKER)
        self.assertEqual(document["as_of"],DAY.isoformat())
        self.assertEqual(len(document["bars"]),330)
        self.assertEqual(document["bars"][-1]["date"],DAY.isoformat())
        self.assertEqual(result["bars"],330)
        self.assertIs(document["orders_possible"],False)

    def test_02_sha256_matches_exact_canonical_content(self):
        result = self.capture()
        path=self.root/(result["snapshot_id"]+".json")
        content=path.read_bytes()
        self.assertEqual(hashlib.sha256(content).hexdigest(),result["snapshot_id"])
        self.assertEqual(provenance._canonical(json.loads(content)),content)

    def test_03_identical_capture_is_idempotent(self):
        first=self.capture()
        second=self.capture()
        self.assertEqual(first["snapshot_id"],second["snapshot_id"])
        self.assertEqual(len(list(self.root.glob("*.json"))),1)

    def test_04_observation_time_changes_provenance_hash(self):
        first=self.capture()
        second=self.store.capture_daily(TICKER,frame(),DAY,
            {"recent_provider":"UPSTOX"},observed_at=NOW+timedelta(minutes=1))
        self.assertNotEqual(first["snapshot_id"],second["snapshot_id"])
        self.assertEqual(len(list(self.root.glob("*.json"))),2)

    def test_05_tampered_file_fails_digest_verification(self):
        result=self.capture()
        file=self.root/(result["snapshot_id"]+".json")
        file.write_bytes(file.read_bytes()+b"corruption")
        with self.assertRaisesRegex(provenance.ProvenanceError,"DIGEST_MISMATCH"):
            self.store.read(result["snapshot_id"])
        with self.assertRaises(provenance.ProvenanceError):
            self.capture()

    def test_06_path_traversal_and_identifier_garbage_rejected(self):
        for value in ("../etc/passwd","AA","a"*64+"/../", "g"*64, "", None):
            with self.subTest(value=value):
                with self.assertRaises(provenance.ProvenanceError):
                    self.store.read(value)

    def test_07_symlink_rejected_before_read(self):
        result=self.capture()
        path=self.root/(result["snapshot_id"]+".json")
        original=self.root/"original.json"
        path.rename(original)
        try:
            path.symlink_to(original)
        except (OSError, NotImplementedError):
            self.skipTest("symlink unavailable on this platform")
        with self.assertRaisesRegex(provenance.ProvenanceError,"SYMLINK"):
            self.store.read(result["snapshot_id"])

    def test_08_noncanonical_json_rejected_even_if_hash_matches(self):
        record={"schema":1,"type":"OBSERVED_UNIVERSE","members":["TEST.NS"]}
        raw=json.dumps(record,indent=4).encode()
        identity=hashlib.sha256(raw).hexdigest()
        self.root.mkdir()
        (self.root/(identity+".json")).write_bytes(raw)
        with self.assertRaisesRegex(provenance.ProvenanceError,"NONCANONICAL"):
            self.store.read(identity)

    def test_09_injected_credential_fields_are_not_archived(self):
        item=self.store.capture_daily(TICKER,frame(),DAY,{
            "recent_provider":"UPSTOX","api_key":"VERY_SECRET_TOKEN",
            "authorization":"Bearer VERY_SECRET_TOKEN",
            "cookie":"VERY_SECRET_TOKEN"},
            observed_at=NOW)
        raw=(self.root/(item["snapshot_id"]+".json")).read_text()
        self.assertIn("UPSTOX",raw)
        self.assertNotIn("VERY_SECRET_TOKEN",raw)
        self.assertNotIn("authorization",raw)

    def test_10_daily_nonfinite_price_and_duplicate_dates_rejected(self):
        original=frame()
        corrupt=original.copy()
        corrupt.loc[corrupt.index[-1],"close"]=float("nan")
        with self.assertRaises(provenance.ProvenanceError):
            self.store.capture_daily(TICKER,corrupt,DAY,{},observed_at=NOW)
        duplicated=pd.concat([original,original.iloc[-1:]])
        with self.assertRaises(provenance.ProvenanceError):
            self.store.capture_daily(TICKER,duplicated,DAY,{},observed_at=NOW)

    def test_11_mismatched_last_date_is_rejected(self):
        with self.assertRaisesRegex(provenance.ProvenanceError,
                                    "HISTORY_MUST_END_AT_DECISION_DATE"):
            self.store.capture_daily(TICKER,frame(),DAY+timedelta(days=1),{},
                                     observed_at=NOW+timedelta(days=1))

    def test_12_current_session_capture_before_18_ist_rejected(self):
        early=datetime(2026,11,3,15,45,tzinfo=IST)
        with self.assertRaisesRegex(provenance.ProvenanceError,
                                    "CURRENT_SESSION_EOD_NOT_FINAL"):
            self.store.capture_daily(TICKER,frame(),DAY,{},observed_at=early)

    def test_13_naive_observation_clock_rejected(self):
        with self.assertRaises(provenance.ProvenanceError):
            self.store.capture_daily(TICKER,frame(),DAY,{},observed_at=datetime(2026,11,3,19))

    def test_14_capture_cannot_predate_history(self):
        with self.assertRaisesRegex(provenance.ProvenanceError,
                                    "CAPTURE_CANNOT_PREDATE_HISTORY"):
            self.store.capture_daily(TICKER,frame(),DAY,{},
                      observed_at=datetime(2026,11,2,19,tzinfo=IST))

    def test_15_bse_or_invalid_symbols_rejected(self):
        for ticker in ("AAPL.US","TCS.BO","",None):
            with self.subTest(ticker=ticker):
                with self.assertRaises(provenance.ProvenanceError):
                    self.store.capture_daily(ticker,frame(),DAY,{},observed_at=NOW)

    def test_16_universe_snapshot_is_sorted_canonical_and_unverified(self):
        result=self.store.capture_universe(["TCS.NS","RELIANCE.NS"],
                universe_kind="NIFTY_200",effective_date=DAY,
                source="https://example.invalid/observed_constituents",
                observed_at=NOW)
        record=self.store.read(result["snapshot_id"])
        self.assertEqual(record["members"],["RELIANCE.NS","TCS.NS"])
        self.assertFalse(record["membership_independently_verified"])
        self.assertFalse(record["backtest_ready"])

    def test_17_membership_cannot_be_used_before_observation(self):
        record=self.store.capture_universe(["TCS.NS"],universe_kind="CUSTOM_NSE_EQ",
                    effective_date=DAY,source="User supplied current static list",
                    observed_at=NOW)
        with self.assertRaisesRegex(provenance.ProvenanceError,"LOOKAHEAD_MEMBERSHIP"):
            self.store.members_known_at(
                record["snapshot_id"],NOW-timedelta(hours=1))
        self.assertEqual(self.store.members_known_at(
            record["snapshot_id"],NOW+timedelta(hours=1)),("TCS.NS",))

    def test_18_historical_backdating_is_not_allowed(self):
        observed=self.store.capture_universe(["TCS.NS"],
                  universe_kind="NSE_EQ",effective_date=date(2024,1,5),
                  source="Current download of a static list",observed_at=NOW)
        with self.assertRaises(provenance.ProvenanceError):
            self.store.members_known_at(
                observed["snapshot_id"],datetime(2024,1,5,19,tzinfo=IST))

    def test_19_future_universe_effective_date_rejected(self):
        with self.assertRaises(provenance.ProvenanceError):
            self.store.capture_universe(["TCS.NS"],universe_kind="NSE_EQ",
                  effective_date=DAY+timedelta(days=1),
                  source="A future index preview",observed_at=NOW)

    def test_20_duplicate_and_foreign_universe_members_rejected(self):
        for members in (["TCS.NS","TCS.NS"],["AAPL.US"],["TCS.BO"],[]):
            with self.subTest(members=members):
                with self.assertRaises(provenance.ProvenanceError):
                    self.store.capture_universe(members,
                      universe_kind="NSE_EQ",effective_date=DAY,
                      source="Public sample list",observed_at=NOW)

    def test_21_split_bonus_and_dividend_are_evidence_records_only(self):
        for event,fields in (
               ("SPLIT",{"ratio":(2,1)}),
               ("BONUS",{"ratio":(1,2)}),
               ("CASH_DIVIDEND",{"dividend_cash":3.5})):
            with self.subTest(event=event):
                receipt=self.store.capture_corporate_action(TICKER,action=event,
                         ex_date=DAY,source="NSE filed action stub",
                         observed_at=NOW,**fields)
                raw=self.store.read(receipt["snapshot_id"])
                self.assertEqual(raw["action"],event)
                self.assertFalse(raw["independently_verified"])
                self.assertFalse(raw["applied_to_ohlcv"])
                self.assertFalse(raw["backtest_ready"])

    def test_22_unknown_action_bad_ratio_or_dividend_rejected(self):
        cases=(("MERGER",{"ratio":(1,1)}),
               ("SPLIT",{"ratio":(1,0)}),
               ("BONUS",{"ratio":(0,2)}),
               ("SPLIT",{"ratio":(1,1),"dividend_cash":3}),
               ("CASH_DIVIDEND",{"ratio":(2,1),"dividend_cash":5}),
               ("CASH_DIVIDEND",{}))
        for event,kwargs in cases:
            with self.subTest(event=event,kwargs=kwargs):
                with self.assertRaises(provenance.ProvenanceError):
                    self.store.capture_corporate_action(TICKER,action=event,
                          ex_date=DAY,source="NSE public notice",
                          observed_at=NOW,**kwargs)

    def test_23_future_corporate_action_not_backdated(self):
        with self.assertRaises(provenance.ProvenanceError):
            self.store.capture_corporate_action(TICKER,action="SPLIT",
                ex_date=DAY+timedelta(days=10),ratio=(2,1),
                source="Future scheduled event",observed_at=NOW)

    def test_24_all_research_snapshots_are_backtest_not_ready(self):
        daily=self.capture()["snapshot_id"]
        universe=self.store.capture_universe([TICKER],universe_kind="NSE_EQ",
                effective_date=DAY,source="Current EQ list",observed_at=NOW)["snapshot_id"]
        action=self.store.capture_corporate_action(TICKER,action="SPLIT",
                ex_date=DAY,ratio=(2,1),
                source="NSE action",observed_at=NOW)["snapshot_id"]
        for identity in (daily,universe,action):
            with self.subTest(identity=identity):
                with self.assertRaisesRegex(provenance.ProvenanceError,
                                            "POINT_IN_TIME_BACKTEST_NOT_VERIFIED"):
                    self.store.require_backtest_ready(identity)

    def test_25_archive_screen_context_includes_benchmark_and_universe(self):
        context=self.store.capture_screen_context([TICKER],frame(breakout=False),
              DAY,observed_at=NOW,universe_source="Static NSE EQ research universe")
        self.assertEqual(set(context),{
            "universe","benchmark","stocks","membership_point_in_time_verified",
            "corporate_actions_verified","backtest_ready"})
        self.assertEqual(self.store.read(context["benchmark"])["symbol"],"^NSEI")
        self.assertEqual(self.store.read(context["universe"])["members"],[TICKER])
        self.assertFalse(context["backtest_ready"])

    def test_26_no_implicit_write_when_no_archive_requested(self):
        result=swing_scan.screen_swing([TICKER],manager=Provider(),
                                       history_fetcher=source,now=NOW)
        self.assertIsNone(result["research_archive"])
        self.assertFalse(self.root.exists())
        self.assertFalse(result["backtest_ready"])

    def test_27_swing_scan_archive_uses_verified_history_not_second_feed(self):
        manager=Provider()
        result=swing_scan.screen_swing([TICKER],manager=manager,
                         history_fetcher=source,now=NOW,archive=self.store)
        self.assertEqual(result["status"],"SCANNED")
        archive=result["research_archive"]
        self.assertEqual(len(archive["stocks"]),1)
        ident=archive["stocks"][TICKER]
        doc=self.store.read(ident)
        self.assertEqual(doc["source_quality"]["recent_provider"],"UPSTOX")
        self.assertEqual(doc["as_of"],DAY.isoformat())
        self.assertEqual(doc["symbol"],TICKER)
        self.assertEqual(manager.calls,[(TICKER,DAY)])
        self.assertIs(result["orders_possible"],False)
        self.assertFalse(result["backtest_ready"])

    def test_28_positional_scan_archive_reuses_same_provenance_contract(self):
        result=positional_scan.screen_positional([TICKER],manager=Provider(),
                         history_fetcher=source,now=NOW,archive=self.store)
        self.assertEqual(result["status"],"SCANNED")
        self.assertEqual(len(result["research_archive"]["stocks"]),1)
        self.assertEqual(self.store.read(
            result["research_archive"]["stocks"][TICKER])["type"],"DAILY_BARS")
        self.assertFalse(result["backtest_ready"])
        self.assertIs(result["orders_possible"],False)

    def test_29_unavailable_archive_blocks_benchmark_safely(self):
        class Failed:
            def capture_screen_context(self,*args,**kwargs):
                raise OSError("read-only archive path")
        for strategy in (swing_scan.screen_swing,positional_scan.screen_positional):
            with self.subTest(strategy=strategy):
                result=strategy([TICKER],manager=Provider(),
                           history_fetcher=source,now=NOW,archive=Failed())
                self.assertEqual(result["status"],"BLOCKED")
                self.assertEqual(result["reason"],"BENCHMARK_UNAVAILABLE_OR_INVALID")
                self.assertFalse(result.get("signals",result.get("proposals",[])))

    def test_30_missing_stock_archive_skips_candidate_fails_closed(self):
        class PartlyFailed:
            def capture_screen_context(self,*args,**kwargs):
                return {"benchmark":"test","universe":"test","stocks":{}}
            def capture_daily(self,*args,**kwargs):
                raise OSError("archive failed")
        for strategy in (swing_scan.screen_swing,positional_scan.screen_positional):
            with self.subTest(strategy=strategy):
                result=strategy([TICKER],manager=Provider(),
                         history_fetcher=source,now=NOW,archive=PartlyFailed())
                self.assertEqual(result["status"],"NO_ELIGIBLE_HISTORY")
                self.assertFalse(result.get("signals",result.get("proposals",[])))

    def test_31_snapshot_id_is_not_a_backtest_approval(self):
        doc=swing_scan.screen_swing([TICKER],manager=Provider(),
                         history_fetcher=source,now=NOW,archive=self.store)
        identity=doc["research_archive"]["stocks"][TICKER]
        self.assertRegex(identity,r"^[a-f0-9]{64}$")
        self.assertFalse(self.store.read(identity)["backtest_ready"])
        with self.assertRaises(provenance.ProvenanceError):
            self.store.require_backtest_ready(identity)

    def test_32_swing_cli_passes_archive_dir_by_opt_in_only(self):
        with patch.object(swing_scan,"screen_swing",
                return_value={"status":"SCANNED","orders_possible":False}) as scan:
            with patch("builtins.print"):
                rc=swing_scan.main(["--symbols",TICKER,
                                    "--archive-dir",str(self.root)])
        self.assertEqual(rc,0)
        self.assertIsInstance(scan.call_args.kwargs["archive"],provenance.ResearchArchive)
        self.assertEqual(scan.call_args.kwargs["archive"].root,self.root)

    def test_33_positional_cli_passes_archive_dir_by_opt_in_only(self):
        with patch.object(positional_scan,"screen_positional",
                return_value={"status":"SCANNED","orders_possible":False}) as scan:
            with patch("builtins.print"):
                rc=positional_scan.main(["--symbols",TICKER,
                                         "--archive-dir",str(self.root)])
        self.assertEqual(rc,0)
        self.assertIsInstance(scan.call_args.kwargs["archive"],provenance.ResearchArchive)

    def test_34_malformed_json_is_rejected_without_deserialization(self):
        body=b"this is not JSON"
        digest=hashlib.sha256(body).hexdigest()
        self.root.mkdir()
        (self.root/(digest+".json")).write_bytes(body)
        with self.assertRaisesRegex(provenance.ProvenanceError,
                                    "ARCHIVE_INVALID_JSON"):
            self.store.read(digest)

    def test_35_altered_ohlc_is_not_artificially_split_adjusted(self):
        events=self.store.capture_corporate_action(TICKER,action="SPLIT",
                ex_date=DAY,ratio=(2,1),source="NSE event",observed_at=NOW)
        before=frame().iloc[0]["close"]
        captured=self.capture()
        after=self.store.read(captured["snapshot_id"])["bars"][0]["close"]
        self.assertEqual(before,after)
        self.assertFalse(self.store.read(events["snapshot_id"])["applied_to_ohlcv"])

    def test_36_source_strategy_formulas_and_cadence_remain_unchanged(self):
        from vendor.momentum_swing_india.backend import strategy
        from vendor.clenow import nse_momentum_clenow
        expected={
            strategy.__file__:"2de610141ba044fa969bfdd963babdf66f5b2a20",
            nse_momentum_clenow.__file__:"2a85eacb1cc3599e5d242f8065969b598b750221"}
        for path,ref in expected.items():
            with self.subTest(path=path):
                data=Path(path).read_bytes()
                sha=hashlib.sha1(b"blob "+str(len(data)).encode()+b"\0"+data).hexdigest()
                self.assertEqual(sha,ref)

    def test_37_no_order_execution_or_ai_calls_on_archive_capture(self):
        with patch("india_trader.paper_broker.simulate_fill",
                   side_effect=AssertionError("order")), \
             patch("india_trader.ai_committee.AICommittee.review",
                   side_effect=AssertionError("AI")):
            sw=swing_scan.screen_swing([TICKER],manager=Provider(),
                          history_fetcher=source,now=NOW,archive=self.store)
            po=positional_scan.screen_positional([TICKER],manager=Provider(),
                          history_fetcher=source,now=NOW,archive=self.store)
        self.assertEqual(sw["ai_calls"],0)
        self.assertEqual(po["ai_calls"],0)
        self.assertIs(sw["orders_possible"],False)
        self.assertIs(po["orders_possible"],False)

    def test_38_read_only_archive_receipt_has_no_raw_bars_or_secrets(self):
        identity=self.capture()["snapshot_id"]
        report=self.store.describe(identity)
        self.assertEqual(report["snapshot_id"],identity)
        self.assertEqual(report["bars"],330)
        self.assertTrue(report["hash_verified"])
        self.assertFalse(report["backtest_ready"])
        self.assertFalse(report["orders_possible"])
        self.assertNotIn("source_quality",report)
        self.assertNotIn("bars_data",report)

    def test_39_archive_cli_receipt_verifies_hash_and_has_nonzero_failure(self):
        identity=self.capture()["snapshot_id"]
        from io import StringIO
        with patch("sys.stdout",new_callable=StringIO) as printer:
            rc=provenance.main(["--archive-dir",str(self.root),
                                "--snapshot-id",identity])
            report=json.loads(printer.getvalue())
        self.assertEqual(rc,0)
        self.assertEqual(report["status"],"VERIFIED")
        self.assertFalse(report["backtest_ready"])
        with patch("sys.stdout",new_callable=StringIO) as printer:
            rc=provenance.main(["--archive-dir",str(self.root),
                                "--snapshot-id","a"*64])
            bad=json.loads(printer.getvalue())
        self.assertEqual(rc,2)
        self.assertEqual(bad["status"],"REJECTED")
        self.assertFalse(bad["hash_verified"])

    def test_40_primary_cli_routes_archive_without_changing_other_modes(self):
        from india_trader import __main__ as cli
        with patch.object(provenance,"main",return_value=0) as runner:
            rc=cli.main(["research-archive","--archive-dir",str(self.root),
                         "--snapshot-id","a"*64])
        self.assertEqual(rc,0)
        runner.assert_called_once()

    def test_41_forged_approved_snapshot_cannot_bypass_backtest_gate(self):
        # Anyone can recompute a SHA256; a hash alone is not trusted approval.
        honest=self.capture()
        forged=self.store.read(honest["snapshot_id"])
        forged["backtest_ready"]=True
        forged["corporate_actions_verified"]=True
        body=provenance._canonical(forged)
        digest=hashlib.sha256(body).hexdigest()
        (self.root/(digest+".json")).write_bytes(body)
        with self.assertRaisesRegex(provenance.ProvenanceError,
                                    "UNTRUSTED_SNAPSHOT_CLAIMS"):
            self.store.read(digest)
        with self.assertRaises(provenance.ProvenanceError):
            self.store.require_backtest_ready(digest)
        with self.assertRaises(provenance.ProvenanceError):
            self.store.describe(digest)
