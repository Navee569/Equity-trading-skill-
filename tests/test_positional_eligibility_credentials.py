"""Credential wiring for dated audits; all external evidence here is synthetic."""
from contextlib import ExitStack
from datetime import date, datetime, timedelta
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from india_trader import positional_eligibility_auto as auto
from india_trader.core import IST
from india_trader.provider_credentials import resolve_credentials

DAY = date(2026, 11, 18)
NOW = datetime(2026, 11, 19, 18, tzinfo=IST)
TOKEN = "synthetic-readonly-test-token"
NAMES = {f"S{n:04}.NS": f"INE{n:09}" for n in range(500)}


class EligibilityCredentialTests(TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(TemporaryDirectory()))
        self.mount = self.root / "mounted"
        self.mount.mkdir()
        self.stack.enter_context(patch.dict(os.environ, {}, clear=True))
        self.stack.enter_context(patch.object(auto, "_BASE_CREDENTIAL_ENV", {}))
        def resolve(root, *, environ, compose_dir, now):
            self.assertEqual(compose_dir, "/run/secrets")
            return resolve_credentials(root, environ=environ,
                                       compose_dir=self.mount, now=now)
        self.stack.enter_context(patch.object(auto, "resolve_credentials", side_effect=resolve))
        self.stack.enter_context(patch.object(auto, "current_nifty500_master", return_value=NAMES))
        self.stack.enter_context(patch.object(auto, "verified_industries", return_value={t: "Industry" for t in NAMES}))

    def mounted(self, value=TOKEN):
        (self.mount / "upstox_analytics_token").write_text(value)

    def fixture_sources(self):
        bars = [{"date": (DAY - timedelta(days=259-i)).isoformat(),
                 "open": 200, "high": 210, "low": 190, "close": 200, "volume": 1}
                for i in range(260)]
        self.seen = []
        def history(*args):
            self.seen.append(os.environ.get("UPSTOX_ANALYTICS_TOKEN"))
            return {"provider": "UPSTOX", "bars": bars}
        self.manager = self.stack.enter_context(patch.object(auto, "MarketDataManager"))
        self.manager.return_value.fetch_daily_history.side_effect = history
        reg = {"sha256": "a"*64, "source_url": "https://nsearchives.nseindia.com/report",
               "stocks": {t: {"asm_stage": 0, "gsm_stage": 0, "t2t": False,
                                "nse_gsm_code": 100, "nse_long_asm_code": 100,
                                "nse_short_asm_code": 100, "nse_series": "EQ", "nse_status": "A"} for t in NAMES}}
        self.reg = self.stack.enter_context(patch.object(auto.surveillance, "collect", return_value=reg))
        ci = {"sha256": "b"*64, "stocks": {t: {"circuit_hits_126": 0,
              "circuit_hits_120": 0, "circuit_hits_5": 0, "circuit_history_verified": True} for t in NAMES}}
        self.stack.enter_context(patch.object(auto.circuits, "rolling", return_value=ci))
        corporate = {"stocks": {t: {"adjusted_prices_verified": True, "response_sha256": "c"*64,
                     "future_price_actions": [], "events_requiring_rebuild": []} for t in NAMES}, "missing": {}}
        self.actions = self.stack.enter_context(patch.object(auto.actions, "all_members", return_value=corporate))
        nse = {"sha256": "d"*64, "source_url": "https://www.nseindia.com/api/corporates-corporateActions",
               "stocks": {t: [] for t in NAMES}}
        self.stack.enter_context(patch.object(auto.nse_actions, "collect", return_value=nse))
        sectors = {"stocks": {t: {"sector": "Financial Services", "response_sha256": "e"*64} for t in NAMES}, "missing": {}}
        self.sectors = self.stack.enter_context(patch.object(auto.sectors, "collect", return_value=sectors))

    def test_missing_secret_clears_stale_token_and_does_not_publish(self):
        os.environ["UPSTOX_ANALYTICS_TOKEN"] = "previously-resolved-stale-key"
        with patch.object(auto, "MarketDataManager") as manager:
            def fail(*args):
                self.assertNotIn("UPSTOX_ANALYTICS_TOKEN", os.environ)
                raise ValueError("UPSTOX: NOT_CONFIGURED")
            manager.return_value.fetch_daily_history.side_effect = fail
            with self.assertRaisesRegex(ValueError, "NOT_CONFIGURED"):
                auto.build(self.root, DAY, now=NOW)
        self.assertFalse((self.root / auto.DEST / f"{DAY}.json").exists())

    def test_mounted_secret_reaches_all_three_clients_and_dated_audit(self):
        self.mounted()
        self.fixture_sources()
        result = auto.build(self.root, DAY, now=NOW)
        self.assertEqual(result["status"], "AUTO_AUDIT_WRITTEN")
        self.assertEqual(self.seen, [TOKEN])
        self.manager.assert_called_once_with(now=NOW, root=self.root)
        self.assertEqual(self.actions.call_args.kwargs["token"], TOKEN)
        self.assertEqual(self.sectors.call_args.kwargs["token"], TOKEN)
        artifact = (self.root / auto.DEST / f"{DAY}.json").read_text()
        self.assertNotIn(TOKEN, artifact)
        self.assertEqual(len(json.loads(artifact)["stocks"]), 500)
        self.assertEqual(len(auto.load_eligibility(self.root, DAY, NAMES, now=NOW)), 500)

    def test_expiry_rotation_and_removal_are_applied_on_every_failed_attempt(self):
        self.mounted()
        expiry = self.mount / "upstox_analytics_expires_at"
        expiry.write_text((NOW + timedelta(minutes=1)).isoformat())
        seen = []
        with patch.object(auto, "MarketDataManager") as manager:
            def fail(*args):
                seen.append(os.environ.get("UPSTOX_ANALYTICS_TOKEN"))
                raise ValueError("EXTERNAL_DATA_UNAVAILABLE")
            manager.return_value.fetch_daily_history.side_effect = fail
            for at in (NOW, NOW + timedelta(minutes=2)):
                with self.assertRaises(ValueError):
                    auto.build(self.root, DAY, now=at)
            expiry.unlink()
            self.mounted("rotated-synthetic-token")
            with self.assertRaises(ValueError):
                auto.build(self.root, DAY, now=NOW)
            (self.mount / "upstox_analytics_token").unlink()
            with self.assertRaises(ValueError):
                auto.build(self.root, DAY, now=NOW)
        self.assertEqual(seen, [TOKEN, None, "rotated-synthetic-token", None])
        self.assertFalse((self.root / auto.DEST / f"{DAY}.json").exists())

    def test_dashboard_store_uses_worker_root_and_expiry(self):
        folder = self.root / "trader/secrets"
        folder.mkdir(parents=True)
        (folder / "upstox.json").write_text(json.dumps({"version": 1, "provider": "upstox",
            "analytics_token": TOKEN, "expires_at": (NOW + timedelta(minutes=1)).isoformat()}))
        self.assertEqual(auto._refresh_credentials(self.root, NOW), TOKEN)
        self.assertEqual(auto._refresh_credentials(self.root, NOW + timedelta(minutes=2)), "")
        self.assertNotIn("UPSTOX_ANALYTICS_TOKEN", os.environ)

    def test_missing_external_report_still_blocks_publication(self):
        self.mounted()
        self.fixture_sources()
        self.reg.side_effect = ValueError("NSE_REG1_UNAVAILABLE")
        with self.assertRaisesRegex(ValueError, "NSE_REG1_UNAVAILABLE"):
            auto.build(self.root, DAY, now=NOW)
        self.assertFalse((self.root / auto.DEST / f"{DAY}.json").exists())
        self.actions.assert_not_called()

    def test_partial_company_evidence_keeps_explicit_exclusion(self):
        self.mounted()
        self.fixture_sources()
        del self.sectors.return_value["stocks"]["S0000.NS"]
        self.sectors.return_value["missing"]["S0000.NS"] = "SectorUnavailable"
        auto.build(self.root, DAY, now=NOW)
        doc = json.loads((self.root / auto.DEST / f"{DAY}.json").read_text())
        self.assertEqual(doc["exclusions"]["sector_unverified"], 1)
        self.assertEqual(doc["stocks"]["S0000.NS"]["sector"], "")

    def test_compose_service_mounts_existing_secret(self):
        import yaml
        root = Path(__file__).resolve().parents[1]
        doc = yaml.safe_load((root / "compose.upstox.yaml").read_text())
        self.assertEqual(doc["services"]["positional_evidence"]["secrets"], ["upstox_analytics_token"])
        self.assertEqual(doc["secrets"]["upstox_analytics_token"]["file"], "./secrets/upstox_analytics_token")
