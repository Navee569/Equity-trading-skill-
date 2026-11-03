"""Private dashboard credential storage and provider precedence, with dummy values."""
import json
from datetime import datetime, timedelta
from pathlib import Path
import tempfile
import unittest

from india_trader.deployment import _secret_environment
from india_trader.provider_credentials import (CredentialError, credential_status,
    delete_credential, get_credential, resolve_credentials, save_credential)
from india_trader.core import IST


UPSTOX = "example-read-only-analytics-token"
FYERS = "example-data-access-token"


class CredentialTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)

    def test_ui_save_rotate_and_remove_never_echoes_secret(self):
        first = save_credential(self.root, "upstox", {"analytics_token": UPSTOX})
        self.assertEqual(first["effective"]["source"], "dashboard")
        self.assertNotIn(UPSTOX, json.dumps(first))
        self.assertEqual(resolve_credentials(self.root, environ={})["UPSTOX_ANALYTICS_TOKEN"], UPSTOX)
        rotated = "replacement-read-only-analytics-token"
        save_credential(self.root, "upstox", {"analytics_token": rotated})
        self.assertEqual(resolve_credentials(self.root, environ={})["UPSTOX_ANALYTICS_TOKEN"], rotated)
        status = credential_status(self.root, environ={})
        self.assertTrue(status["upstox"]["ui_managed"])
        self.assertNotIn(rotated, json.dumps(status))
        result = delete_credential(self.root, "upstox")
        self.assertFalse(result["effective"]["configured"])
        self.assertFalse((self.root / "trader/secrets/upstox.json").exists())

    def test_fyers_pair_is_atomic_and_external_source_takes_priority(self):
        save_credential(self.root, "fyers", {"app_id": "ABCD-100", "access_token": FYERS})
        self.assertEqual(resolve_credentials(self.root, environ={})["FYERS_ACCESS_TOKEN"], FYERS)
        incomplete = resolve_credentials(self.root, environ={"FYERS_APP_ID": "ENV-100"})
        self.assertNotIn("FYERS_ACCESS_TOKEN", incomplete)
        self.assertEqual(credential_status(self.root, environ={"FYERS_APP_ID": "ENV-100"})
                         ["fyers"]["status"], "INCOMPLETE")
        external = self.root / "mounted"
        external.mkdir()
        (external / "fyers_app_id").write_text("MOUNT-100", encoding="utf-8")
        (external / "fyers_access_token").write_text("mounted-data-token-example", encoding="utf-8")
        selected = resolve_credentials(self.root, environ={"FYERS_APP_ID": "ENV-100"},
                                       compose_dir=external)
        self.assertEqual(selected["FYERS_APP_ID"], "MOUNT-100")
        self.assertEqual(credential_status(self.root, environ={}, compose_dir=external)
                         ["fyers"]["source"], "compose_secret")

    def test_deployed_child_receives_dashboard_values_without_readback(self):
        save_credential(self.root, "upstox", {"analytics_token": UPSTOX})
        values = _secret_environment(base={"PATH": "example"},
                                     directory=self.root / "missing", root=self.root)
        self.assertEqual(values["UPSTOX_ANALYTICS_TOKEN"], UPSTOX)
        self.assertEqual(values["PATH"], "example")

    def test_incomplete_mounted_fyers_pair_cannot_mix_with_environment(self):
        from india_trader.deployment import DeploymentError
        mounted = self.root / "mounted"
        mounted.mkdir()
        (mounted / "fyers_app_id").write_text("MOUNT-100", encoding="utf-8")
        with self.assertRaises(DeploymentError):
            _secret_environment(base={"FYERS_APP_ID": "ENV-100",
                                      "FYERS_ACCESS_TOKEN": FYERS},
                                directory=mounted, root=self.root)

    def test_bad_input_and_corrupt_file_fail_closed(self):
        with self.assertRaises(CredentialError):
            save_credential(self.root, "fyers", {"app_id": "bad", "access_token": FYERS})
        with self.assertRaises(CredentialError):
            save_credential(self.root, "upstox", {"analytics_token": "short"})
        path = self.root / "trader/secrets/upstox.json"
        path.parent.mkdir(parents=True)
        path.write_text('{"version":1,"provider":"upstox","analytics_token":12}', encoding="utf-8")
        self.assertEqual(credential_status(self.root, environ={})["upstox"]["status"], "STORAGE_ERROR")
        self.assertEqual(resolve_credentials(self.root, environ={}), {})

    def test_explicit_expiry_warns_and_blocks_expired_credentials_without_leaks(self):
        now = datetime(2026, 11, 2, 10, 0, tzinfo=IST)
        expires = (now + timedelta(days=5)).isoformat()
        saved = save_credential(self.root, "upstox",
                                {"analytics_token": UPSTOX, "expires_at": expires})
        self.assertNotIn(UPSTOX, json.dumps(saved))
        near = credential_status(self.root, environ={}, now=now)["upstox"]
        self.assertEqual(near["status"], "EXPIRING_SOON")
        self.assertEqual(near["expiry_at"], expires)
        self.assertTrue(near["eligible_for_probe"])
        self.assertEqual(resolve_credentials(self.root, environ={}, now=now)
                         ["UPSTOX_ANALYTICS_TOKEN"], UPSTOX)
        expired = credential_status(self.root, environ={},
                                    now=now + timedelta(days=6))["upstox"]
        self.assertEqual(expired["status"], "EXPIRED")
        self.assertFalse(expired["eligible_for_probe"])
        self.assertNotIn("UPSTOX_ANALYTICS_TOKEN",
                         resolve_credentials(self.root, environ={},
                                             now=now + timedelta(days=6)))

    def test_unknown_expiry_is_labeled_and_invalid_expiry_fails_closed(self):
        save_credential(self.root, "fyers", {"app_id": "ABCD-100",
                                             "access_token": FYERS})
        status = credential_status(self.root, environ={})["fyers"]
        self.assertEqual(status["status"], "EXPIRY_UNKNOWN")
        self.assertTrue(status["warning"])
        with self.assertRaises(CredentialError):
            save_credential(self.root, "upstox", {"analytics_token": UPSTOX,
                                                   "expires_at": "2026-11-02"})
        bad_env = {"UPSTOX_ANALYTICS_TOKEN": UPSTOX,
                   "UPSTOX_ANALYTICS_EXPIRES_AT": "invalid"}
        self.assertEqual(credential_status(self.root, environ=bad_env)["upstox"]
                         ["status"], "STORAGE_ERROR")
        self.assertNotIn("UPSTOX_ANALYTICS_TOKEN",
                         resolve_credentials(self.root, environ=bad_env))

    def test_external_expiry_metadata_obeys_source_precedence(self):
        now = datetime(2026, 11, 2, 10, 0, tzinfo=IST)
        mounted = self.root / "mounted"
        mounted.mkdir()
        (mounted / "upstox_analytics_token").write_text(UPSTOX, encoding="utf-8")
        (mounted / "upstox_analytics_expires_at").write_text(
            (now - timedelta(minutes=1)).isoformat(), encoding="utf-8")
        self.assertEqual(credential_status(self.root, environ={}, compose_dir=mounted,
                                           now=now)["upstox"]["status"], "EXPIRED")
        self.assertNotIn("UPSTOX_ANALYTICS_TOKEN",
                         resolve_credentials(self.root,
                             environ={"UPSTOX_ANALYTICS_TOKEN": "newer-env-token"},
                             compose_dir=mounted, now=now))


if __name__ == "__main__":
    unittest.main()
