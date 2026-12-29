"""Stage4 complete-500, next-session top25 and strict missing-data replay.

No external NSE/Upstox connection is necessary for deterministic fixtures.
The real providers and full VM suite remain Codex acceptance tasks.
"""
from datetime import date, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from india_trader.core import IST
from india_trader.intraday_orb_universe import (
    research, load, ORBGeminiError)
from india_trader.orb_gemini import PROFILE


TODAY = date(2026, 11, 16)
MORNING = datetime(2026, 11, 17, 9, 35, tzinfo=IST)
EOD = datetime(2026, 11, 16, 19, 15, tzinfo=IST)
SYMBOLS = {
    f"TEST{i:03}.NS": f"INE{i:07}A"
    for i in range(500)
}


def daily(ticker, as_of):
    is_vix = ticker == "^INDIAVIX"
    begin = 18.0 if is_vix else 510.0
    slope = 0.0 if is_vix else 2.0
    number = int(ticker[4:7]) if ticker.startswith("TEST") else 0
    return {
        "provider": "UPSTOX",
        "bars": [
            {
                "date": (as_of-timedelta(days=54-j)).isoformat(),
                "open": begin+slope*j-0.5,
                "high": begin+slope*j+1.5,
                "low": begin+slope*j-1.5,
                "close": begin+slope*j,
                "volume": (
                    1_000_000+number*1000 if
                    ticker.startswith("TEST") and j == 54 else
                    0 if is_vix else 1_000_000),
            } for j in range(55)
        ],
    }


def audit():
    return {
        t: {
            "as_of": TODAY.isoformat(),
            "sector": "INDUSTRIALS" if i % 2 else "FINANCIALS",
            "adjusted_prices_verified": True,
            "surveillance_verified": True,
            "circuit_history_verified": True,
            "asm_stage": 0, "gsm_stage": 0, "t2t": False,
            "circuit_hits_120": 0, "circuit_hits_5": 0,
        } for i, t in enumerate(SYMBOLS)
    }


def official_events():
    return {
        "stocks": {t: {"clear": True, "blackout": []} for t in SYMBOLS},
        "sources": {
            "board": {"source_url": "https://www.nseindia.com/a",
                      "sha256": "a"*64},
            "calendar": {"source_url": "https://www.nseindia.com/b",
                         "sha256": "b"*64},
            "nse_actions": {"source_url": "https://www.nseindia.com/c",
                            "sha256": "c"*64},
        },
    }


class Nifty500NightlyORBFixtures(TestCase):
    @staticmethod
    def run_report(root, *, fetcher=daily):
        with patch(
                "india_trader.intraday_orb_universe.trading_day",
                return_value=(True, "")), patch(
                "india_trader.intraday_orb_universe.first_session",
                return_value=MORNING.date()):
            return research(
                root, TODAY, now=EOD,
                memberships=SYMBOLS, eligibility=audit(),
                events=official_events(), fetcher=fetcher)

    def test_default_provider_preserves_short_verified_histories_for_orb_rules(self):
        class Manager:
            def fetch_daily_history(self, ticker, as_of, *, allow_short_history=False, recover_nse=False):
                if not recover_nse:
                    raise ValueError('verified NSE recovery must be enabled')
                if not allow_short_history:
                    raise ValueError('generic 260-session requirement must not override ORB 51')
                return daily(ticker, as_of)
        with TemporaryDirectory() as folder, patch('india_trader.intraday_orb_universe.trading_day', return_value=(True, 'fixture')), patch('india_trader.intraday_orb_universe.first_session', return_value=MORNING.date()):
            report = research(folder, TODAY, now=EOD, manager=Manager(), memberships=SYMBOLS, eligibility=audit(), events=official_events())
            self.assertEqual(report['status'], 'READY')
            self.assertEqual(report['coverage']['checked'], 500)
            self.assertEqual(report['coverage']['source_failures'], 0)

    def test_full_500_rank_by_previous_day_relative_volume_and_load(self):
        with TemporaryDirectory() as folder:
            report = self.run_report(folder)
            self.assertEqual(report["status"], "READY")
            self.assertEqual(report["coverage"]["universe"], 500)
            self.assertEqual(report["coverage"]["checked"], 500)
            self.assertEqual(report["coverage"]["source_failures"], 0)
            self.assertEqual(len(report["watchlist"]), 25)
            self.assertEqual(report["watchlist"][0]["ticker"], "TEST499.NS")
            self.assertEqual(report["watchlist"][-1]["ticker"], "TEST475.NS")
            self.assertEqual(report["profile"], PROFILE)
            verified = load(folder, MORNING, SYMBOLS)
            self.assertEqual(verified["index_sha256"], report["index_sha256"])
            self.assertEqual(
                [r["ticker"] for r in verified["watchlist"]],
                [r["ticker"] for r in report["watchlist"]])

    def test_one_unverified_member_blocks_whole_new_buy_watchlist(self):
        def missing(ticker, as_of):
            if ticker == "TEST499.NS":
                raise ValueError("simulated provider outage")
            return daily(ticker, as_of)
        with TemporaryDirectory() as folder:
            report = self.run_report(folder, fetcher=missing)
            self.assertEqual(report["status"], "DATA_INCOMPLETE")
            self.assertEqual(report["coverage"]["source_failures"], 1)
            self.assertEqual(report["watchlist"], [])
            with self.assertRaisesRegex(
                    ORBGeminiError, "STALE_OR_CORRUPT_PRESELECTION"):
                load(folder, MORNING, SYMBOLS)

    def test_missing_single_completed_stock_session_blocks_entire_rank(self):
        def missing_bar(ticker, as_of):
            doc = daily(ticker, as_of)
            if ticker == "TEST303.NS":
                doc["bars"].pop(-4)
            return doc
        with TemporaryDirectory() as folder:
            report = self.run_report(folder, fetcher=missing_bar)
            self.assertEqual(report["status"], "DATA_INCOMPLETE")
            self.assertEqual(report["coverage"]["source_failures"], 1)
            self.assertEqual(report["watchlist"], [])
            self.assertEqual(
                report["source_failures"]["TEST303.NS"],
                "ORB_DAILY_STOCK_BENCHMARK_SESSION_MISMATCH")

    def test_old_session_research_never_reused_on_next_trading_day(self):
        with TemporaryDirectory() as folder:
            self.run_report(folder)
            with self.assertRaisesRegex(
                    ORBGeminiError, "STALE_OR_CORRUPT_PRESELECTION"):
                load(
                    folder, datetime(
                        2026, 11, 18, 9, 35, tzinfo=IST), SYMBOLS)

    def test_changed_nifty500_membership_invalidates_snapshot(self):
        with TemporaryDirectory() as folder:
            self.run_report(folder)
            changed = dict(SYMBOLS)
            changed.pop("TEST000.NS")
            changed["REPLACEMENT.NS"] = "INE99999"
            with self.assertRaisesRegex(
                    ORBGeminiError, "STALE_OR_CORRUPT_PRESELECTION"):
                load(folder, MORNING, changed)

class ORBCredentialRefreshTests(TestCase):
    def test_default_manager_refreshes_mounted_dashboard_keys_first(self):
        from india_trader import intraday_orb_universe as orb
        with TemporaryDirectory() as root, patch.object(
                orb, 'current_nifty500_master', return_value=SYMBOLS), patch.object(
                orb, 'first_session', return_value=MORNING.date()), patch(
                'india_trader.overnight_universe._refresh_credentials') as refresh:
            def construct(**kwargs):
                refresh.assert_called_once_with(root, MORNING)
                raise RuntimeError('STOP_BEFORE_NETWORK')
            with patch.object(orb, 'MarketDataManager', side_effect=construct):
                with self.assertRaisesRegex(RuntimeError, 'STOP_BEFORE_NETWORK'):
                    orb.research(root, TODAY, now=MORNING)


class ORBEventClockTests(TestCase):
    class Manager:
        def fetch_daily_history(self, ticker, as_of, *, allow_short_history=False,
                                recover_nse=False):
            return daily(ticker, as_of)

    def _capture_event_clock(self, *, clock_marker):
        from india_trader import intraday_orb_universe as orb

        with TemporaryDirectory() as root, patch.object(
                orb, "trading_day", return_value=(True, "")), patch.object(
                orb, "first_session", return_value=MORNING.date()), patch.object(
                orb, "collect_events", side_effect=RuntimeError("STOP_AFTER_EVENT_CLOCK")) as collect:
            with self.assertRaisesRegex(RuntimeError, "STOP_AFTER_EVENT_CLOCK"):
                orb.research(
                    root, TODAY, now=clock_marker, manager=self.Manager(),
                    memberships=SYMBOLS, eligibility=audit())
            return collect.call_args.kwargs["now"]

    def test_live_research_refreshes_clock_before_event_proof_check(self):
        self.assertIsNone(self._capture_event_clock(clock_marker=None))

    def test_explicit_replay_clock_is_preserved_for_event_proof_check(self):
        self.assertIs(self._capture_event_clock(clock_marker=EOD), EOD)


class ORBReportPublicationTests(TestCase):
    def test_immutable_report_uses_short_temporary_name(self):
        from india_trader import intraday_orb_universe as orb

        with TemporaryDirectory() as folder:
            # The Codex Windows sandbox contributes a long temp root. Keep
            # the final file path usable while making the former
            # destination-plus-UUID temp name exceed the Win32 path budget.
            destination = Path(folder) / ("report-" + "x" * 50 + ".json")
            raw = b'{"status":"READY"}'
            opened_names = []
            original_open = Path.open

            def record_temporary_name(path, *args, **kwargs):
                if path != destination:
                    opened_names.append(path.name)
                return original_open(path, *args, **kwargs)

            with patch.object(Path, "open", record_temporary_name):
                orb._write_report(destination, raw, immutable=True)

            self.assertEqual(destination.read_bytes(), raw)
            self.assertEqual(len(opened_names), 1)
            self.assertLessEqual(len(opened_names[0]), 20)
            self.assertEqual(list(Path(folder).iterdir()), [destination])
