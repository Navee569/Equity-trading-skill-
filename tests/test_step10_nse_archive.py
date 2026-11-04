"""Step 10 NSE-format raw file ingestion; synthetic files are NOT evidence of NSE authenticity."""
from __future__ import annotations

from datetime import date, datetime, time
import io
import json
from pathlib import Path
import tempfile
import unittest
from zipfile import ZipFile, ZIP_DEFLATED

import pandas as pd

from india_trader.core import IST
from india_trader.nse_eod_archive import _index_row, build_tape, main
from india_trader.overnight_backtest import BacktestError, ReplayTape

BHAV_HEADER = ("TradDt,TckrSymb,SctySrs,OpnPric,HghPric,LwPric,"
               "ClsPric,TtlTradgVol\n")
INDEX_HEADER = ("Index Name,Index Date,Open Index Value,High Index Value,"
                "Low Index Value,Closing Index Value\n")


class NSEFormatImportTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="step10-nse-research-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.bhav = self.root / "bhav"
        self.index = self.root / "index"
        self.bhav.mkdir()
        self.index.mkdir()
        self.dates = [d.date() for d in pd.bdate_range(end="2025-12-30", periods=320)]
        self.now = datetime(2026, 11, 3, 19, tzinfo=IST)
        for n, day in enumerate(self.dates):
            self.write_day(n, day)

    def write_day(self, n, day, *, ticker="TCS", report_date=None,
                  malformed_zip=False, missing_index=False):
        report_date = report_date or day
        price = 100 + n * 0.14
        csv_text = BHAV_HEADER + (
            f"{report_date.isoformat()},{ticker},EQ,{price:.2f},"
            f"{price + 2:.2f},{price - 2:.2f},{price:.2f},1000000\n")
        archive_path = (self.bhav /
                        f"BhavCopy_NSE_CM_0_0_0_{day:%Y%m%d}_F_0000.csv.zip")
        if malformed_zip:
            archive_path.write_bytes(b"not a zip")
        else:
            with ZipFile(archive_path, "w", ZIP_DEFLATED) as archive:
                archive.writestr("cm.csv", csv_text)
        index_path = self.index / f"ind_close_all_{day:%d%m%Y}.csv"
        if missing_index:
            index_path.unlink(missing_ok=True)
        else:
            index_path.write_text(INDEX_HEADER + (
                f"NIFTY 50,{report_date:%d-%b-%Y},{200 + n:.2f},"
                f"{202 + n:.2f},{198 + n:.2f},{200 + n:.2f}\n"),
                encoding="utf-8")

    def build(self, **kwargs):
        return build_tape(self.bhav, self.index, ["TCS.NS"],
                          now=self.now, **kwargs)

    def test_complete_offline_raw_archive_respects_existing_replay_contract(self):
        record, receipts = self.build()
        validated = ReplayTape(record)
        self.assertEqual(len(validated.sessions), 320)
        self.assertEqual(len(receipts), 320)
        self.assertEqual(len(record["history"]["TCS.NS"]), 320)
        self.assertEqual(record["history"]["^NSEI"][0]["volume"], 0.0)
        self.assertEqual(record["price_policy"], "RAW_UNVERIFIED")
        self.assertEqual(record["membership_policy"], "RETROSPECTIVE_STATIC")
        self.assertIn("STATIC_MEMBERSHIP_SURVIVORSHIP_BIAS", validated.audit_failures)
        self.assertIn("INDEPENDENT_CORPORATE_ACTION_AUDIT_NOT_AVAILABLE",
                      validated.audit_failures)
        self.assertEqual(len(receipts[0]["bhavcopy_sha256"]), 64)

    def test_official_format_special_session_requires_paired_report_hashes(self):
        self.write_day(321, date(2025, 12, 28))
        record, _ = self.build()
        self.assertEqual(len(record["special_sessions"]), 1)
        self.assertEqual(record["special_sessions"][0]["session"], "2025-12-28")
        self.assertIn("SPECIAL_SESSION_SOURCE_NOT_INDEPENDENTLY_VERIFIED",
                      ReplayTape(record).audit_failures)
        without_evidence = {key: value for key, value in record.items()
                            if key != "special_sessions"}
        with self.assertRaisesRegex(BacktestError, "NON_NSE_TRADING_DAY"):
            ReplayTape(without_evidence)

    def test_local_csv_is_not_independent_price_pit_or_corporate_action_proof(self):
        tape, _ = self.build()
        self.assertEqual(tape["captured_at"], "2026-11-03T19:00:00+05:30")
        self.assertFalse("ACCEPTED" in tape)
        self.assertNotIn("historical_corporate_actions_verified", tape)

    def test_missing_exchange_report_fails_closed(self):
        self.write_day(13, self.dates[13], missing_index=True)
        with self.assertRaisesRegex(BacktestError, "SESSION_MISMATCH"):
            self.build()

    def test_missing_equity_fails_closed_no_survivor_backfill(self):
        self.write_day(25, self.dates[25], ticker="UNRELATED")
        with self.assertRaisesRegex(BacktestError, "EQUITY_MISSING"):
            self.build()

    def test_archive_filename_and_internal_dates_must_agree(self):
        self.write_day(20, self.dates[20], report_date=self.dates[21])
        with self.assertRaisesRegex(BacktestError, "DATE_MISMATCH"):
            self.build()

    def test_old_index_csv_american_numeric_date_matches_filename_session(self):
        day = next(d for d in self.dates if d.month != d.day and d.day <= 12)
        report = self.index / f"ind_close_all_{day:%d%m%Y}.csv"
        report.write_text(INDEX_HEADER + (
            f"Nifty 50,{day:%m-%d-%Y},200,202,198,200\n"), encoding="utf-8")
        bar, _ = _index_row(report, day)
        self.assertEqual(bar["date"], day.isoformat())
        with self.assertRaisesRegex(BacktestError, "DATE_OR_COUNT_MISMATCH"):
            _index_row(report, day.replace(day=day.day + 1))

    def test_corrupted_zip_is_rejected(self):
        self.write_day(30, self.dates[30], malformed_zip=True)
        with self.assertRaisesRegex(BacktestError, "INVALID_NSE_BHAVCOPY_ZIP"):
            self.build()

    def test_future_report_rejected_without_fake_timestamp(self):
        future = datetime(2027, 11, 3, tzinfo=IST).date()
        self.write_day(999, future)
        with self.assertRaisesRegex(BacktestError, "UNPUBLISHED_FUTURE"):
            self.build()

    def test_membership_observed_after_decision_cannot_be_used(self):
        timeline = [{"effective_date":"2025-12-30",
                     "observed_at":"2026-11-03T19:00:00+05:30",
                     "members":["TCS.NS"],
                     "source":"Retrospective local membership statement"}]
        record, _ = self.build(membership_events=timeline)
        self.assertEqual(record["membership_policy"], "OBSERVED_AS_OF")
        with self.assertRaisesRegex(BacktestError, "NO_MEMBERSHIP_KNOWN"):
            ReplayTape(record).members_at(self.dates[290])

    def test_original_nse_full_bhavcopy_csv_format_reuses_same_tape(self):
        for n, day in enumerate(self.dates):
            (self.bhav / f"BhavCopy_NSE_CM_0_0_0_{day:%Y%m%d}_F_0000.csv.zip").unlink()
            price = 100 + n * 0.14
            (self.bhav / f"sec_bhavdata_full_{day:%d%m%Y}.csv").write_text(
                ("SYMBOL, SERIES, DATE1, OPEN_PRICE, HIGH_PRICE, LOW_PRICE,"
                 "CLOSE_PRICE,TTL_TRD_QNTY\n") +
                (f"TCS,EQ,{day:%d-%b-%Y},{price:.2f},{price + 2:.2f},"
                 f"{price - 2:.2f},{price:.2f},1000000\n"), encoding="utf-8")
        tape, sources = self.build()
        self.assertEqual(len(sources), 320)
        self.assertEqual(len(ReplayTape(tape).sessions), 320)
        self.assertEqual(tape["history"]["TCS.NS"][0]["volume"], 1_000_000)

    def test_mixed_udiff_and_full_corpora_are_blocked(self):
        day = self.dates[0]
        (self.bhav / f"sec_bhavdata_full_{day:%d%m%Y}.csv").write_text("spoof")
        with self.assertRaisesRegex(BacktestError, "AMBIGUOUS_NSE_REPORT_FORMAT"):
            self.build()

    def test_offline_import_feeds_both_existing_strategies_without_acceptance_spoofing(self):
        from india_trader.overnight_backtest import evaluate
        tape, _ = self.build()
        for strategy in ("swing", "positional"):
            with self.subTest(strategy=strategy):
                report = evaluate(tape, strategy, folds=3, holdout_sessions=20)
                self.assertEqual(report["source_sha256"], ReplayTape(tape).digest)
                self.assertEqual(report["acceptance"], "NOT_ACCEPTED")
                self.assertFalse(report["backtest_ready"])
                self.assertFalse(report["orders_possible"])
                self.assertFalse(report["historical_corporate_actions_verified"])
                self.assertEqual(len(report["walk_forward"]), 3)

    def test_cli_cannot_overwrite_existing_or_write_trading_ledger(self):
        args = ["--bhavcopy-dir", str(self.bhav),
                "--index-dir", str(self.index), "--symbols", "TCS.NS",
                "--out", str(self.root / "raw.tape.json")]
        self.assertEqual(main(args), 0)
        original = (self.root / "raw.tape.json").read_bytes()
        self.assertEqual(main(args), 2)
        self.assertEqual((self.root / "raw.tape.json").read_bytes(), original)
        args[-1] = str(self.root / "overnight" / "swing.tape.json")
        self.assertEqual(main(args), 2)


if __name__ == "__main__":
    unittest.main()
