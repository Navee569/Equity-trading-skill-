"""Offline acceptance tests for dynamically verified NSE PAPER continuous sessions.

No live order routing, no real API request, and no exchange-open assumption.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from india_trader.core import IST
from india_trader import market_session_runtime as live
from india_trader import market_scanner
from india_trader import swing_protection, positional_protection
from india_trader.paper_accounting import reconcile
from india_trader import overnight_paper as ov
from tests.test_swing_market_hours import SwingProtectionTests, TapeFeed
from tests.test_positional_market_hours import PositionalProtectionTests

DAY = date(2026, 11, 8)
OPEN = datetime(2026, 11, 8, 14, 25, 20, tzinfo=IST)


def fake_schedule(at, *, start="14:20", end="15:30",
                  kind="SPECIAL", status="VERIFIED", conflict=False,
                  scope="NON_CAS_REFERENCE"):
    day = at.date()
    return {
        "status": status,
        "session": {
            "date": day.isoformat(), "kind": kind,
            "start_at": datetime.combine(day, datetime.strptime(
                start, "%H:%M").time(), IST).isoformat(),
            "end_at": datetime.combine(day, datetime.strptime(
                end, "%H:%M").time(), IST).isoformat(),
            "source": "SYNTHETIC_TEST_FIXTURE", "source_conflict": conflict,
            "security_timing_scope": scope,
        },
    }


def fake_status(at, *, exchange="NSE", state="NORMAL_OPEN",
                shifted=0, cas=None):
    stamp = at - timedelta(minutes=3) + timedelta(seconds=shifted)
    data = {"exchange": exchange, "status": state,
            "last_updated": int(stamp.timestamp() * 1000)}
    if cas is not None:
        data["cas_eligible_status"] = {
            "status": cas, "last_updated": int(stamp.timestamp() * 1000)}
    return json.dumps({"status": "success", "data": data}).encode()


class DynamicNseSessionProof(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def certify(self, at=OPEN, *, status=None, schedule=None):
        status = fake_status(at) if status is None else status
        schedule = fake_schedule(at) if schedule is None else schedule
        return live.once(self.root, now=at, token="fixture-not-a-credential",
                         status_fetcher=lambda _: status, schedule=schedule)

    def test_sunday_muhurat_requires_exchange_status_as_well_as_timing(self):
        self.assertFalse(market_scanner.trading_day(DAY, now=OPEN, root=self.root)[0])
        proof = self.certify()
        self.assertEqual(proof["status"], "OPEN_VERIFIED")
        self.assertEqual(proof["live_exchange_status"], "NORMAL_OPEN")
        self.assertEqual(proof["continuous_window"]["kind"], "SPECIAL")
        self.assertEqual(market_scanner.trading_day(DAY, now=OPEN, root=self.root)[0], True)
        self.assertEqual(market_scanner.session(DAY, now=OPEN, root=self.root),
                         (datetime.strptime("14:20", "%H:%M").time(),
                          datetime.strptime("15:15", "%H:%M").time()))
        self.assertFalse(proof["orders_possible"])
        self.assertTrue(proof["paper_only"])

    def test_proof_expires_and_recovers_only_after_fresh_market_status(self):
        self.certify()
        later = OPEN + timedelta(seconds=live.PROOF_TTL_SECONDS + 1)
        self.assertIsNone(live.current_window(DAY, root=self.root, now=later))
        self.assertFalse(market_scanner.trading_day(DAY, now=later, root=self.root)[0])
        refreshed = self.certify(later)
        self.assertEqual(refreshed["status"], "OPEN_VERIFIED")
        self.assertTrue(market_scanner.trading_day(DAY, now=later, root=self.root)[0])

    def test_live_window_reads_shared_proof_before_sampling_wall_clock(self):
        record = {
            "status": "OPEN_VERIFIED", "date": DAY.isoformat(),
            "at": OPEN.isoformat(), "paper_only": True,
            "orders_possible": False,
            "continuous_window": {
                "date": DAY.isoformat(), "kind": "SPECIAL",
                "start_at": OPEN.isoformat(),
                "end_at": (OPEN + timedelta(minutes=10)).isoformat(),
            },
        }
        calls = []
        with patch.object(live, "_read", side_effect=lambda _: calls.append("read") or record), \
                patch.object(live, "_clock", side_effect=lambda _: calls.append("clock") or OPEN):
            self.assertIsNotNone(live.current_window(DAY, now=None))
        self.assertEqual(calls, ["read", "clock"])

    def test_upstox_wrong_exchange_old_or_future_transition_rejected(self):
        for raw in (
            fake_status(OPEN, exchange="BSE"),
            fake_status(OPEN, shifted=3600),
            fake_status(OPEN - timedelta(days=1)),
            b"{}",
            b"[]",
            fake_status(OPEN, state="SPECIAL_OPEN"),
        ):
            with self.subTest(raw=raw[:45]):
                with self.assertRaises(ValueError):
                    live.parse_market_status(raw, OPEN)

    def test_preopen_closed_and_cas_proofs_cannot_execute(self):
        for market in ("PRE_OPEN_START", "NORMAL_CLOSE", "CLOSING_START"):
            with self.subTest(market=market):
                denied = self.certify(status=fake_status(OPEN, state=market))
                self.assertEqual(denied["status"], "NOT_AUTHORIZED")
                self.assertIsNone(live.current_window(DAY, root=self.root, now=OPEN))
        denied = self.certify(status=fake_status(OPEN, cas="CTS_CLOSE"))
        self.assertEqual(denied["status"], "NOT_AUTHORIZED")
        self.assertIn("CAS_AUCTION", denied["reason"])

    def test_unverified_or_conflicting_schedule_is_never_execution_authority(self):
        for schedule in (
            fake_schedule(OPEN, status="PROVISIONAL"),
            fake_schedule(OPEN, conflict=True),
            fake_schedule(OPEN, start="15:30", end="15:31"),
            fake_schedule(OPEN, kind="PRE_OPEN"),
        ):
            with self.subTest(schedule=schedule):
                denied = self.certify(schedule=schedule)
                self.assertEqual(denied["status"], "NOT_AUTHORIZED")
                self.assertFalse(market_scanner.trading_day(
                    DAY, now=OPEN, root=self.root)[0])

    def test_missing_credential_or_status_endpoint_fails_closed(self):
        with self.subTest("no token"):
            denied = live.once(self.root, now=OPEN, schedule=fake_schedule(OPEN),
                               status_fetcher=lambda token: fake_status(OPEN),
                               token="")
            self.assertEqual(denied["status"], "NOT_AUTHORIZED")
        # A supplied test status_fetcher bypasses token validation; real
        # HTTP code rejects missing tokens. Validate the direct boundary.
        with self.assertRaises(ValueError):
            live._fetch_status("")
        denied = live.once(self.root, now=OPEN, schedule=fake_schedule(OPEN),
                           token="fixture-not-a-credential",
                           status_fetcher=lambda token: (_ for _ in ()).throw(
                               OSError("network unavailable")))
        self.assertEqual(denied["status"], "NOT_AUTHORIZED")
        self.assertIsNone(live.current_window(DAY, root=self.root, now=OPEN))

    def test_regular_weekday_requires_fresh_status_in_live_window(self):
        weekday = datetime(2026, 11, 5, 11, 0, 20, tzinfo=IST)
        with patch("india_trader.market_scanner._system_clock", return_value=weekday):
            self.assertFalse(market_scanner.trading_day(
                weekday.date(), now=weekday, root=self.root)[0])
        fresh = self.certify(weekday, schedule=fake_schedule(
            weekday, start="09:15", end="15:30", kind="NORMAL",
            scope="GENERIC_NSE_CASH_REFERENCE"))
        self.assertEqual(fresh["status"], "OPEN_VERIFIED")
        self.assertTrue(market_scanner.trading_day(
            weekday.date(), now=weekday, root=self.root)[0])

    def test_future_year_special_session_uses_provider_evidence_not_pinned_date(self):
        when = datetime(2028, 11, 5, 12, 15, 20, tzinfo=IST)
        announced = fake_schedule(
            when, start="12:00", end="13:00", scope="GENERIC_NSE_CASH_REFERENCE")
        proof = self.certify(when, schedule=announced)
        self.assertEqual(proof["status"], "OPEN_VERIFIED")
        self.assertEqual(proof["continuous_window"]["end_at"],
                         "2028-11-05T12:45:00+05:30")
        self.assertTrue(market_scanner.trading_day(
            when.date(), now=when, root=self.root)[0])

    def test_after_special_close_eod_can_run_without_false_live_window(self):
        self.certify()
        closed = datetime(2026, 11, 8, 15, 16, 20, tzinfo=IST)
        self.assertEqual(self.certify(closed)["status"], "NOT_AUTHORIZED")
        self.assertIsNone(live.current_window(DAY, root=self.root, now=closed))
        eod = datetime(2026, 11, 8, 18, 15, tzinfo=IST)
        self.assertTrue(live.observed_session_day(DAY, root=self.root, now=eod))
        self.assertTrue(market_scanner.trading_day(DAY, now=eod, root=self.root)[0])
        self.assertEqual(market_scanner.session(DAY, now=eod, root=self.root)[1],
                         datetime.strptime("15:15", "%H:%M").time())

    def _stage_for_next_verified_special(self, ledger_path, strategy):
        from india_trader.paper_lifecycle import _save, _state_lock
        with _state_lock(ledger_path):
            state = ov._load(ledger_path, strategy)
            batch = state["overnight_batches"][0]
            # Pinned synthetic EOD research from Friday, November 6;
            # an announced Sunday session is the very next paper session.
            batch["source_date"] = "2026-11-06"
            batch["source_generated_at"] = "2026-11-06T18:10:00+05:30"
            batch["staged_at"] = "2026-11-06T18:12:00+05:30"
            _save(ledger_path, state)

    def test_swing_paper_buy_can_fill_on_verified_sunday_with_depth(self):
        from tests.test_swing_intraday_entry import SwingEntryModelTests
        fixture = SwingEntryModelTests(
            "test_opted_in_buy_uses_broker_quote_depth_and_delivery_costs")
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self._stage_for_next_verified_special(fixture.ledger, "swing")
        live.once(fixture.root, now=OPEN, schedule=fake_schedule(OPEN),
                  token="fixture", status_fetcher=lambda _: fake_status(OPEN))
        out = swing_protection.once(fixture.root, now=OPEN,
                                    manager=fixture.tape(OPEN))
        self.assertIn("BUY_FILLED", [row["status"] for row in out["entry_events"]], out)
        saved = fixture.state()
        self.assertEqual(len(saved["positions"]), 1)
        self.assertGreater(saved["orders"][0]["filled_quantity"], 0)
        self.assertEqual(reconcile(saved)["status"], "BALANCED")

    def test_positional_paper_buy_can_fill_on_verified_sunday(self):
        from tests.test_positional_intraday_entry import PositionalEntryTests
        fixture = PositionalEntryTests(
            "test_next_session_buy_uses_real_book_depth_and_delivery_fees")
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.stage()
        self._stage_for_next_verified_special(fixture.path, "positional")
        live.once(fixture.root, now=OPEN, schedule=fake_schedule(OPEN),
                  token="fixture", status_fetcher=lambda _: fake_status(OPEN))
        out = positional_protection.once(fixture.root, now=OPEN,
                                         manager=fixture.tape(OPEN))
        self.assertIn("PAPER_FILL_RECORDED",
                      [row["status"] for row in out["entry_events"]], out)
        saved = fixture.state()
        self.assertEqual(len(saved["positions"]), 1)
        self.assertEqual(reconcile(saved)["status"], "BALANCED")

    def test_stale_exchange_proof_blocks_even_valid_special_buy_tape(self):
        from tests.test_swing_intraday_entry import SwingEntryModelTests
        fixture = SwingEntryModelTests(
            "test_opted_in_buy_uses_broker_quote_depth_and_delivery_costs")
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self._stage_for_next_verified_special(fixture.ledger, "swing")
        live.once(fixture.root, now=OPEN, schedule=fake_schedule(OPEN),
                  token="fixture", status_fetcher=lambda _: fake_status(OPEN))
        later = OPEN + timedelta(seconds=live.PROOF_TTL_SECONDS + 1)
        feed = fixture.tape(later)
        out = swing_protection.once(fixture.root, now=later, manager=feed)
        self.assertEqual(out["status"], "MARKET_CLOSED")
        self.assertEqual(out["fills"], [])
        self.assertEqual(feed.calls, [])
        self.assertEqual(fixture.state()["positions"], [])
        self.assertEqual(fixture.state()["orders"], [])

    def test_authenticated_status_endpoint_does_not_place_orders(self):
        from fastapi.testclient import TestClient
        from india_trader.web_api import create_app
        token = "test-only-verified-market-status-key"
        live.once(self.root, now=OPEN, schedule=fake_schedule(OPEN),
                  token="fixture", status_fetcher=lambda _: fake_status(OPEN))
        app = create_app(root=self.root, token=token,
                         frontend_dist=self.root / "missing")
        with patch("india_trader.market_session_runtime._clock", return_value=OPEN):
            with TestClient(app) as client:
                self.assertEqual(client.get(
                    "/api/market/execution-status").status_code, 401)
                good = client.get("/api/market/execution-status",
                                  headers={"Authorization": "Bearer " + token})
                self.assertEqual(good.status_code, 200)
                doc = good.json()
                self.assertEqual(doc["status"],
                                 "VERIFIED_CONTINUOUS_CASH_WINDOW")
                self.assertFalse(doc["orders_possible"])
                self.assertFalse(doc["live_orders_enabled"])
                self.assertFalse(doc["instrument_specific_eligibility_verified"])

    def test_broker_proof_symlink_and_oversize_fail_closed(self):
        self.certify()
        target = self.root / live.STATE
        target.write_bytes(b"{" + b"0" * 70_000 + b"}")
        self.assertIsNone(live.current_window(DAY, root=self.root, now=OPEN))

    def test_swing_protective_paper_sell_uses_verified_sunday_session(self):
        fixture = SwingProtectionTests(
            "test_stop_breach_executes_without_ai_and_uses_bid_below_stop")
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        root = fixture.root
        live.once(root, now=OPEN, schedule=fake_schedule(OPEN),
                  token="fixture", status_fetcher=lambda _: fake_status(OPEN))
        stop = float(ov._load(fixture.path, "swing")["positions"][0]["stop_inr"])
        outcome = swing_protection.once(root, now=OPEN,
                                        manager=TapeFeed(OPEN, stop - 2))
        self.assertTrue(outcome["fills"], outcome)
        self.assertEqual(outcome["fills"][0]["side"], "SELL")
        self.assertEqual(ov._load(fixture.path, "swing")["positions"], [])
        self.assertEqual(reconcile(ov._load(fixture.path, "swing"))["status"], "BALANCED")

    def test_positional_protective_paper_sell_uses_verified_sunday_session(self):
        fixture = PositionalProtectionTests(
            "test_stop_breach_midweek_ignores_ai_and_weekly_review")
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        root = fixture.root
        live.once(root, now=OPEN, schedule=fake_schedule(OPEN),
                  token="fixture", status_fetcher=lambda _: fake_status(OPEN))
        stop = float(ov._load(fixture.path, "positional")["positions"][0]["stop_inr"])
        outcome = positional_protection.once(root, now=OPEN,
                                             manager=TapeFeed(OPEN, stop - 2))
        self.assertTrue(outcome["fills"], outcome)
        self.assertEqual(outcome["fills"][0]["side"], "SELL")
        self.assertEqual(ov._load(fixture.path, "positional")["positions"], [])
        self.assertEqual(reconcile(ov._load(fixture.path, "positional"))["status"], "BALANCED")


if __name__ == "__main__":
    from unittest import main
    main()
