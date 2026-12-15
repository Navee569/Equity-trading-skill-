"""Offline contract checks for the local paper dashboard."""
from __future__ import annotations

from datetime import datetime, timedelta
import importlib.util
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from india_trader.core import IST
from india_trader.web_dashboard import snapshot
from india_trader.market_engine import _empty
from india_trader.web_settings import SettingsError, load_settings, save_settings
from india_trader.provider_credentials import save_credential
from india_trader.intraday_decisions import append as append_decision, path_for as decision_path


class DashboardFixture(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory(prefix="stage6-ui-", dir=Path.cwd())
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        (self.root / "examples").mkdir()
        source = Path(__file__).resolve().parent.parent / "examples"
        for name in ("ai_committee_config.json", "paper_lifecycle_config.json"):
            shutil.copyfile(source / name, self.root / "examples" / name)


class DashboardTests(DashboardFixture):
    def test_data_only_root_uses_packaged_ai_defaults_without_creating_settings(self):
        shutil.rmtree(self.root / 'examples')
        config = load_settings(self.root, 'ai')
        self.assertTrue(config['analysts'])
        self.assertFalse((self.root / 'trader/settings/ai_committee.json').exists())

    def test_legacy_attempt_and_malformed_diagnostics_do_not_hide_swing_account(self):
        from india_trader.overnight_paper import initialize, _path
        now = datetime(2026, 11, 18, 12, 0, tzinfo=IST)
        initialize(self.root, 'swing', 35000, now=now)
        ledger = _path(self.root, 'swing')
        before = ledger.read_bytes()
        path = self.root / 'trader/state/overnight/research/swing-latest-attempt.json'
        path.parent.mkdir(parents=True, exist_ok=True)
        diagnostic = {'requested_session': '2026-11-17', 'attempted_at': now.isoformat(), 'status': 'BLOCKED', 'as_of': None, 'reason': 'BENCHMARK_UNAVAILABLE', 'benchmark_error_category': 'FeedUnavailable', 'benchmark_provider_attempts': [], 'universe_coverage': None}
        path.write_text(json.dumps(diagnostic))
        view = snapshot(self.root, now)
        self.assertEqual(view['overnight']['swing']['status'], 'ACTIVE')
        self.assertEqual(view['overnight']['swing']['last_research_attempt']['reason'], 'BENCHMARK_UNAVAILABLE')
        diagnostic['orders_possible'] = True
        path.write_text(json.dumps(diagnostic))
        view = snapshot(self.root, now)
        self.assertEqual(view['overnight']['swing']['status'], 'ACTIVE')
        self.assertEqual(view['overnight']['swing']['last_research_attempt']['status'], 'SOURCE_UNAVAILABLE')
        self.assertTrue(any('latest research attempt' in x for x in view['health']['errors']))
        (path.parent / 'swing.json').write_text('{invalid')
        self.assertEqual(snapshot(self.root, now)['overnight']['swing']['status'], 'ACTIVE')
        self.assertEqual(ledger.read_bytes(), before)

    def test_current_swing_attempt_writer_diagnostics_are_read_without_truncation(self):
        from india_trader.web_dashboard import _research_attempt

        now = datetime(2026, 11, 18, 12, 0, tzinfo=IST)
        path = self.root / "trader/state/overnight/research/swing-latest-attempt.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        diagnostic = {
            "mode": "PAPER_ONLY", "paper_only": True, "orders_possible": False,
            "requested_session": "2026-11-18", "attempted_at": now.isoformat(),
            "status": "BLOCKED", "as_of": None, "reason": "SOURCE_REVIEW_REQUIRED",
            "benchmark_error_category": None, "benchmark_provider_attempts": [],
            "error_category": "SOURCE_QUALITY", "universe_coverage": None,
            "skipped": [{"ticker": f"STOCK{i:03}.NS",
                         "reason": "CORPORATE_ACTION_ADJUSTMENT_REVIEW"} for i in range(495)],
            "rank_universe_exclusions": {f"STOCK{i:03}.NS": "REVIEW" for i in range(495)},
            "source_quality_count": 0,
        }
        path.write_text(json.dumps(diagnostic), encoding="utf-8")
        self.assertGreater(path.stat().st_size, 16_000)

        loaded = _research_attempt(path)
        self.assertEqual(loaded["status"], "BLOCKED")
        self.assertEqual(loaded["error_category"], "SOURCE_QUALITY")
        self.assertEqual(len(loaded["skipped"]), 495)
        self.assertEqual(len(loaded["rank_universe_exclusions"]), 495)
        self.assertEqual(loaded["source_quality_count"], 0)

    def test_swing_diagnostics_accept_current_membership_and_remain_bounded(self):
        from india_trader.overnight_paper import initialize, _path
        from india_trader.web_dashboard import _research_attempt, MAX_RESEARCH_DIAGNOSTIC_SYMBOLS

        now = datetime(2026, 12, 15, 8, 0, tzinfo=IST)
        initialize(self.root, "swing", 200000, now=now)
        ledger = _path(self.root, "swing")
        before = ledger.read_bytes()
        path = self.root / "trader/state/overnight/research/swing-latest-attempt.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        diagnostic = {
            "requested_session": "2026-12-14", "attempted_at": now.isoformat(),
            "status": "SCANNED", "as_of": "2026-12-14", "reason": None,
            "benchmark_error_category": None, "benchmark_provider_attempts": [],
            "universe_coverage": None, "paper_only": True, "orders_possible": False,
        }
        for count in (496, 500, MAX_RESEARCH_DIAGNOSTIC_SYMBOLS):
            with self.subTest(count=count):
                diagnostic.update(source_quality_count=count,
                    skipped=[{"ticker": str(i)} for i in range(count)],
                    rank_universe_exclusions={str(i): "REVIEW" for i in range(count)})
                path.write_text(json.dumps(diagnostic), encoding="utf-8")
                self.assertEqual(_research_attempt(path), diagnostic)
                view = snapshot(self.root, now)
                self.assertEqual(view["overnight"]["swing"]["last_research_attempt"]["status"], "SCANNED")
                self.assertEqual(ledger.read_bytes(), before)
        for field, invalid in (
                ("source_quality_count", MAX_RESEARCH_DIAGNOSTIC_SYMBOLS + 1),
                ("source_quality_count", -1), ("source_quality_count", True),
                ("skipped", [{}] * (MAX_RESEARCH_DIAGNOSTIC_SYMBOLS + 1)),
                ("rank_universe_exclusions", {str(i): "R" for i in range(MAX_RESEARCH_DIAGNOSTIC_SYMBOLS + 1)}),
                ("orders_possible", True), ("paper_only", False)):
            with self.subTest(field=field, invalid_type=type(invalid).__name__):
                path.write_text(json.dumps({**diagnostic, field: invalid}), encoding="utf-8")
                with self.assertRaises(ValueError):
                    _research_attempt(path)
        path.write_text(" " * 128001, encoding="utf-8")
        with self.assertRaises(ValueError):
            _research_attempt(path)
        self.assertEqual(ledger.read_bytes(), before)

    def test_missing_live_session_proof_is_not_labeled_market_closed(self):
        now = datetime(2026, 11, 11, 12, 25, tzinfo=IST)
        with patch("india_trader.web_dashboard.trading_day", return_value=(
                False, "live NSE cash-session status not verified")), \
             patch("india_trader.web_dashboard.verified_nse_session", return_value=None):
            market = snapshot(self.root, now)["market"]
        self.assertEqual(market["status"], "UNVERIFIED")

    def test_saved_paper_rejection_remains_visible_after_signal_expiry(self):
        day = "2026-11-04"
        state = _empty(day)
        state["signals"] = [{"id": "test-signal", "ticker": "TCS.NS",
                             "status": "AWAITING_AI_REVIEW",
                             "trigger_at": day + "T09:50:00+05:30",
                             "recorded_at": day + "T09:51:00+05:30"}]
        path = self.root / "trader/state/market-engine.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(state), encoding="utf-8")
        append_decision(decision_path(self.root / "trader/state/paper-lifecycle.json"), {
            "signal_id": "test-signal", "ticker": "TCS.NS",
            "processed_at": day + "T09:52:00+05:30", "stage": "SECTOR",
            "status": "SECTOR_BLOCKED", "reason": "SECTOR_NOT_MAPPED"})
        view = snapshot(self.root, datetime(2026, 11, 4, 10, tzinfo=IST))
        shown = view["scanner"]["signals"][0]
        self.assertEqual(shown["display_status"], "SECTOR_BLOCKED")
        self.assertEqual(shown["paper_reason"], "SECTOR_NOT_MAPPED")
        self.assertEqual(view["trading"]["decision_history"][0]["reason"],
                         "SECTOR_NOT_MAPPED")

    def test_ai_off_handoff_display_is_paper_check_then_expired(self):
        day = "2026-11-04"
        state = _empty(day)
        state["signals"] = [{"id": "one", "ticker": "TCS.NS",
                             "status": "AWAITING_AI_REVIEW",
                             "trigger_at": day + "T09:50:00+05:30",
                             "recorded_at": day + "T09:51:00+05:30"}]
        path = self.root / "trader/state/market-engine.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(state), encoding="utf-8")
        paper = load_settings(self.root, "paper")
        paper["ai_debate_enabled"] = False
        save_settings(self.root, "paper", paper)
        fresh = snapshot(self.root, datetime(2026, 11, 4, 9, 52, tzinfo=IST))
        self.assertEqual(fresh["scanner"]["signals"][0]["display_status"],
                         "PAPER_CHECK_PENDING")
        expired = snapshot(self.root, datetime(2026, 11, 4, 10, 0, tzinfo=IST))
        self.assertEqual(expired["scanner"]["signals"][0]["display_status"],
                         "EXPIRED_HANDOFF")
        self.assertEqual(expired["scanner"]["signals"][0]["status"],
                         "AWAITING_AI_REVIEW")

    def test_dashboard_uses_verified_special_nse_session_window(self):
        now = datetime(2026, 11, 8, 14, 50, tzinfo=IST)
        from datetime import time
        from india_trader.market_session_runtime import once
        from tests.test_dynamic_nse_execution_sessions import fake_schedule, fake_status
        evidence = once(
            self.root, now=now, token="fixture-token",
            schedule=fake_schedule(now, start="14:20", end="15:30"),
            status_fetcher=lambda _: fake_status(now))
        self.assertEqual(evidence["status"], "OPEN_VERIFIED")
        current = snapshot(self.root, now)
        self.assertEqual(current["market"]["status"], "OPEN")
        self.assertEqual(current["market"]["session"], "14:20–15:15 IST")
        # Previously the dashboard used hard-coded 09:15-15:15 on every day.
        closed = snapshot(self.root, now.replace(hour=14, minute=16))
        self.assertEqual(closed["market"]["status"], "CLOSED")

    def test_expired_token_status_blocks_entry_and_does_not_expose_secret(self):
        now = datetime(2026, 11, 2, 10, tzinfo=IST)
        secret = "dummy-read-only-analytics-token"
        with patch.dict(os.environ, {}, clear=True):
            save_credential(self.root, "upstox", {"analytics_token": secret,
                "expires_at": (now - timedelta(minutes=1)).isoformat()})
            providers = snapshot(self.root, now)["providers"]
        self.assertEqual(providers["upstox_status"], "EXPIRED")
        self.assertFalse(providers["entry_data_available"])
        self.assertNotIn(secret, json.dumps(providers))

    def test_scanner_snapshot_exposes_coverage_and_premarket_watchlist(self):
        state = _empty("2026-10-28")
        state["premarket"] = {"status": "READY", "latest_report": "2026-10-27",
                              "watchlist": [{"ticker": "TCS.NS", "setups": ["bull_flag"],
                                             "report_date": "2026-10-27"}]}
        state["last_cycle"] = {"at": "2026-10-28T09:41:00+05:30",
                               "coverage": {"universe": 3, "securities_scanned": 2,
                                            "securities_reliable_live": 1,
                                            "securities_not_covered": 1},
                               "orders_possible": False}
        path = self.root / "trader/state/market-engine.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(state), encoding="utf-8")
        scanner = snapshot(self.root, datetime(2026, 10, 28, 9, 41, tzinfo=IST))["scanner"]
        self.assertEqual(scanner["coverage"]["securities_scanned"], 2)
        self.assertEqual(scanner["coverage"]["securities_reliable_live"], 1)
        self.assertEqual(scanner["coverage"]["securities_not_covered"], 1)
        self.assertEqual(scanner["premarket"]["watchlist"][0]["ticker"], "TCS.NS")

    def test_empty_snapshot_is_paper_only_and_does_not_invent_a_portfolio(self):
        value = snapshot(self.root, datetime(2026, 11, 1, 12, tzinfo=IST))
        self.assertIs(value["paper_only"], True)
        self.assertEqual(value["market"]["status"], "CLOSED")
        self.assertIsNone(value["summary"]["portfolio_value_inr"])
        self.assertFalse(value["summary"]["ledger_started"])
        self.assertEqual(value["trading"]["orders"], [])
        self.assertEqual(value["health"]["errors"], [])
        self.assertNotIn("access_token", json.dumps(value).lower())

    def test_socket_status_counts_only_fresh_valid_depth_quotes(self):
        from india_trader.stream_cache import StreamQuoteCache
        now = datetime(2026, 10, 28, 9, 40, tzinfo=IST)
        cache = StreamQuoteCache(self.root / "trader/state/market-stream-quotes.json",
                                 now=lambda: now)
        cache.reset(["RELIANCE.NS"], status="CONNECTING")
        cache.on_status({"provider": "UPSTOX", "status": "CONNECTED"})
        cache.on_quote({"ticker": "RELIANCE.NS", "provider": "UPSTOX", "price": 103,
                        "bid": 102.9, "ask": 103.1, "time": now.isoformat()})
        value = snapshot(self.root, now)
        self.assertEqual(value["providers"]["stream_status"], "CONNECTED")
        self.assertEqual(value["providers"]["stream_quotes"], 1)
        later = snapshot(self.root, now.replace(minute=42))
        self.assertEqual(later["providers"]["stream_status"], "STALE")
        self.assertEqual(later["providers"]["stream_quotes"], 0)

    def test_untrusted_non_paper_state_is_rejected(self):
        state = self.root / "trader/state/ai-committee.json"
        state.parent.mkdir(parents=True)
        state.write_text('{"orders_possible":true,"decisions":[{"outcome":"SELECT"}]}', encoding="utf-8")
        value = snapshot(self.root, datetime(2026, 11, 1, 12, tzinfo=IST))
        self.assertEqual(value["committee"]["decisions"], [])
        self.assertTrue(any("AI state" in error for error in value["health"]["errors"]))

    def test_settings_persist_and_reject_credentials(self):
        market = load_settings(self.root, "market")
        market["min_price"] = 25.0
        result = save_settings(self.root, "market", market)
        self.assertTrue(result["restart_workers"])
        self.assertEqual(load_settings(self.root, "market")["min_price"], 25.0)
        market["upstox_access_token"] = "should-not-persist"
        with self.assertRaises(ValueError):
            save_settings(self.root, "market", market)
        self.assertNotIn("should-not-persist", (self.root / "trader/settings/market_engine.json").read_text())

    def test_initial_capital_locks_when_ledger_exists(self):
        ledger = self.root / "trader/state/paper-lifecycle.json"
        ledger.parent.mkdir(parents=True)
        ledger.write_text('{"initial_capital_inr":100000}', encoding="utf-8")
        paper = load_settings(self.root, "paper")
        paper["initial_capital_inr"] = 200000
        with self.assertRaisesRegex(SettingsError, "locked"):
            save_settings(self.root, "paper", paper)

    def test_reward_risk_settings_save_and_reach_paper_entry_gate(self):
        from india_trader.paper_lifecycle import load_config
        paper = load_settings(self.root, "paper")
        paper["reward_risk"] = 2.5
        paper["risk_limits"]["min_reward_risk"] = 1.2
        saved = save_settings(self.root, "paper", paper)
        self.assertTrue(saved["restart_workers"])
        effective = load_config(self.root / "trader/settings/paper_lifecycle.json")
        self.assertEqual(effective["reward_risk"], 2.5)
        self.assertEqual(float(effective["_risk"]["min_reward_risk"]), 1.2)
        paper["risk_limits"]["min_reward_risk"] = 0.5
        with self.assertRaisesRegex(ValueError, "min_reward_risk"):
            save_settings(self.root, "paper", paper)
        paper["risk_limits"]["min_reward_risk"] = 3
        with self.assertRaisesRegex(ValueError, "cannot exceed target"):
            save_settings(self.root, "paper", paper)

    def test_older_paper_settings_receive_a_sector_limit_without_resetting_capital(self):
        paper = load_settings(self.root, "paper")
        paper.pop("max_sector_exposure_pct")
        target = self.root / "trader/settings/paper_lifecycle.json"
        target.parent.mkdir(parents=True)
        target.write_text(json.dumps(paper), encoding="utf-8")
        loaded = load_settings(self.root, "paper")
        self.assertEqual(loaded["max_sector_exposure_pct"], 30)
        self.assertEqual(loaded["initial_capital_inr"], paper["initial_capital_inr"])

    def test_ai_debate_purchase_requirement_saves_and_loads(self):
        paper = load_settings(self.root, "paper")
        self.assertFalse(paper["ai_debate_enabled"])
        paper["ai_debate_enabled"] = True
        self.assertFalse(save_settings(self.root, "paper", paper)["restart_workers"])
        self.assertTrue(load_settings(self.root, "paper")["ai_debate_enabled"])
        paper["ai_debate_enabled"] = False
        result = save_settings(self.root, "paper", paper)
        self.assertFalse(result["restart_workers"])
        self.assertFalse(load_settings(self.root, "paper")["ai_debate_enabled"])
        paper["max_open_positions"] += 1
        self.assertTrue(save_settings(self.root, "paper", paper)["restart_workers"])
        paper["ai_debate_enabled"] = "false"
        with self.assertRaises(ValueError):
            save_settings(self.root, "paper", paper)
        self.assertFalse(load_settings(self.root, "paper")["ai_debate_enabled"])

    def test_disabled_debate_hides_old_decisions_and_reports_paused_health(self):
        paper = load_settings(self.root, "paper")
        paper["ai_debate_enabled"] = False
        save_settings(self.root, "paper", paper)
        at = datetime(2026, 10, 28, 9, 41, tzinfo=IST)
        state = self.root / "trader/state/ai-committee.json"
        state.parent.mkdir(parents=True, exist_ok=True)
        state.write_text(json.dumps({"day": at.date().isoformat(),
                                     "orders_possible": False,
                                     "last_run": {"status": "DECISIONS_RECORDED",
                                                  "at": at.isoformat()},
                                     "decisions": [{"ticker": "RELIANCE.NS",
                                                    "outcome": "SELECT"}]}), encoding="utf-8")
        value = snapshot(self.root, at)
        self.assertEqual(value["committee"]["status"], "DISABLED")
        self.assertEqual(value["committee"]["decisions"], [])
        self.assertEqual(value["health"]["committee"], "DISABLED")


@unittest.skipUnless(importlib.util.find_spec("fastapi") and
                     importlib.util.find_spec("httpx"), "optional web packages not installed")
class ApiTests(DashboardFixture):
    def test_dashboard_key_change_revokes_old_key_and_persists(self):
        from fastapi.testclient import TestClient
        from india_trader.web_api import create_app, ensure_ui_token

        with patch.dict(os.environ, {}, clear=True):
            old, _ = ensure_ui_token(self.root)
            app = create_app(root=self.root, token=old, frontend_dist=self.root / "missing")
            new = "new-local-dashboard-access-key-123456"
            with TestClient(app) as client:
                url = "/api/dashboard/access-key"
                old_auth = {"Authorization": "Bearer " + old}
                self.assertEqual(client.get(url, headers=old_auth).json()["editable"], True)
                self.assertEqual(client.put(url, json={"new_key": new}).status_code, 401)
                self.assertEqual(client.put(url, headers=old_auth,
                                            json={"new_key": "short"}).status_code, 400)
                self.assertEqual(client.put(url, headers=old_auth,
                                            json={"new_key": new}).status_code, 200)
                self.assertEqual(client.get("/api/overview", headers=old_auth).status_code, 401)
                self.assertEqual(client.get("/api/overview", headers={
                    "Authorization": "Bearer " + new}).status_code, 200)
            self.assertEqual(ensure_ui_token(self.root)[0], new)

    def test_server_managed_dashboard_key_cannot_be_changed_in_ui(self):
        from fastapi.testclient import TestClient
        from india_trader.web_api import create_app

        token = "environment-owned-dashboard-key-123456"
        with patch.dict(os.environ, {"DAY_TRADER_UI_TOKEN": token}):
            app = create_app(root=self.root, token=token, frontend_dist=self.root / "missing")
            auth = {"Authorization": "Bearer " + token}
            with TestClient(app) as client:
                self.assertEqual(client.get("/api/dashboard/access-key", headers=auth).json()["editable"], False)
                self.assertEqual(client.put("/api/dashboard/access-key", headers=auth,
                                            json={"new_key": "other-long-dashboard-access-key-123456"}).status_code, 409)

    def test_authentication_and_paper_only_overview(self):
        from fastapi.testclient import TestClient
        from india_trader.web_api import create_app

        token = "stage-six-local-test-access-key-12345"
        app = create_app(root=self.root, token=token, frontend_dist=self.root / "missing")
        with TestClient(app) as client:
            self.assertEqual(client.get("/healthz").json(),
                             {"status": "ok", "paper_only": True})
            self.assertEqual(client.get("/api/overview").status_code, 401)
            response = client.get("/api/overview", headers={"Authorization": "Bearer " + token})
            self.assertEqual(response.status_code, 200)
            self.assertIs(response.json()["paper_only"], True)
            self.assertEqual(response.headers["cache-control"], "no-store")
            self.assertNotIn(token, response.text)

    def test_settings_endpoint_rejects_bad_sections_and_payloads(self):
        from fastapi.testclient import TestClient
        from india_trader.web_api import create_app

        token = "stage-six-local-test-access-key-12345"
        app = create_app(root=self.root, token=token, frontend_dist=self.root / "missing")
        headers = {"Authorization": "Bearer " + token}
        with TestClient(app) as client:
            self.assertEqual(client.put("/api/settings/broker", headers=headers, json={}).status_code, 404)
            self.assertEqual(client.put("/api/settings/notifications", headers=headers,
                                        json={"browser_events": "yes", "show_feed_warnings": True}).status_code, 400)
            response = client.put("/api/settings/notifications", headers=headers,
                                  json={"browser_events": True, "show_feed_warnings": True})
            self.assertEqual(response.status_code, 200)
            self.assertFalse(response.json()["restart_workers"])

    def test_emergency_entry_control_requires_auth_and_appears_in_snapshot(self):
        from fastapi.testclient import TestClient
        from india_trader.web_api import create_app

        token = "stage-six-local-test-access-key-12345"
        app = create_app(root=self.root, token=token, frontend_dist=self.root / "missing")
        headers = {"Authorization": "Bearer " + token}
        with TestClient(app) as client:
            self.assertEqual(client.put("/api/controls/entry-halt",
                                        json={"halted": True, "reason": "test"}).status_code, 401)
            self.assertEqual(client.put("/api/controls/entry-halt", headers=headers,
                                        json={"halted": "yes", "reason": "test"}).status_code, 400)
            response = client.put("/api/controls/entry-halt", headers=headers,
                                  json={"halted": True, "reason": "test"})
            self.assertEqual(response.status_code, 200)
            self.assertTrue(client.get("/api/overview", headers=headers).json()
                            ["entry_control"]["halted"])
            response = client.put("/api/controls/entry-halt", headers=headers,
                                  json={"halted": False, "reason": "resume"})
            self.assertEqual(response.status_code, 200)
            self.assertFalse(response.json()["entry_control"]["halted"])

    def test_push_subscription_routes_require_auth_and_reject_unsafe_endpoint(self):
        from fastapi.testclient import TestClient
        from india_trader.web_api import create_app
        from tests.test_push_notifications import subscription

        token = "stage-six-local-test-access-key-12345"
        app = create_app(root=self.root, token=token, frontend_dist=self.root / "missing")
        headers = {"Authorization": "Bearer " + token}
        with TestClient(app) as client:
            self.assertEqual(client.get("/api/push/status").status_code, 401)
            self.assertEqual(client.post("/api/push/subscriptions",
                                         json=subscription()).status_code, 401)
            self.assertEqual(client.get("/api/push/status", headers=headers).json()["devices"], 0)
            self.assertEqual(client.post("/api/push/subscriptions", headers=headers,
                                         json=subscription("https://127.0.0.1/private")).status_code, 400)
            response = client.post("/api/push/subscriptions", headers=headers,
                                   json=subscription())
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.json()["paper_only"])
            self.assertEqual(client.get("/api/push/status", headers=headers).json()["devices"], 1)
            self.assertEqual(client.request("DELETE", "/api/push/subscriptions", headers=headers,
                                            json={"endpoint": subscription()["endpoint"]}).status_code, 200)
            self.assertEqual(client.get("/api/push/status", headers=headers).json()["devices"], 0)

    def test_market_data_credentials_are_write_only_and_paper_only(self):
        from fastapi.testclient import TestClient
        from india_trader.web_api import create_app

        token = "stage-six-local-test-access-key-12345"
        secret = "dummy-read-only-analytics-token"
        app = create_app(root=self.root, token=token, frontend_dist=self.root / "missing")
        headers = {"Authorization": "Bearer " + token}
        with TestClient(app) as client:
            self.assertEqual(client.get("/api/credentials").status_code, 401)
            self.assertEqual(client.put("/api/credentials/upstox",
                                        json={"analytics_token": secret}).status_code, 401)
            self.assertEqual(client.put("/api/credentials/upstox", headers=headers,
                                        json={"analytics_token": "short"}).status_code, 400)
            saved = client.put("/api/credentials/upstox", headers=headers,
                               json={"analytics_token": secret})
            self.assertEqual(saved.status_code, 200)
            self.assertIs(saved.json()["paper_only"], True)
            self.assertNotIn(secret, saved.text)
            status = client.get("/api/credentials", headers=headers)
            self.assertTrue(status.json()["providers"]["upstox"]["configured"])
            self.assertNotIn(secret, status.text)
            overview = client.get("/api/overview", headers=headers)
            self.assertTrue(overview.json()["providers"]["upstox_configured"])
            self.assertNotIn(secret, overview.text)
            self.assertEqual(client.delete("/api/credentials/upstox", headers=headers).status_code, 200)
            self.assertFalse(client.get("/api/credentials", headers=headers).json()
                             ["providers"]["upstox"]["configured"])


if __name__ == "__main__":
    unittest.main()
