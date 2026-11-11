"""Settings saves must not share a predictable, redirectable temporary file."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from india_trader.web_settings import load_settings, save_settings


class AtomicSettingsSaveAudit(TestCase):
    def test_legacy_temp_symlink_is_never_followed(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "trader/settings/market_engine.json"
            target.parent.mkdir(parents=True)
            old_temp = target.with_suffix(".json.tmp")
            external = root / "not-a-settings-file.txt"
            external.write_text("MUST NOT BE MODIFIED", encoding="utf-8")
            try:
                old_temp.symlink_to(external)
            except (OSError, NotImplementedError):
                self.skipTest("symlinks unavailable on this test filesystem")
            settings = load_settings(root, "market")
            settings["max_candidates"] = 9
            response = save_settings(root, "market", settings)
            self.assertTrue(response["saved"])
            self.assertEqual(load_settings(root, "market")["max_candidates"], 9)
            self.assertEqual(external.read_text(encoding="utf-8"),
                             "MUST NOT BE MODIFIED")
            self.assertTrue(old_temp.is_symlink())

    def test_invalid_update_leaves_last_valid_config_untouched(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = load_settings(root, "market")
            save_settings(root, "market", settings)
            target = root / "trader/settings/market_engine.json"
            before = target.read_bytes()
            bad = {**settings, "max_range_pct": settings["min_range_pct"]}
            with self.assertRaises(ValueError):
                save_settings(root, "market", bad)
            self.assertEqual(target.read_bytes(), before)
            self.assertEqual(
                sorted(p.name for p in target.parent.iterdir()),
                ["market_engine.json"])

    def test_exclusive_temp_is_unique_per_write(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = load_settings(root, "market")
            data["max_candidates"] = 7
            save_settings(root, "market", data)
            data["max_candidates"] = 8
            save_settings(root, "market", data)
            self.assertEqual(load_settings(root, "market")["max_candidates"], 8)
            target = root / "trader/settings/market_engine.json"
            self.assertEqual(
                sorted(p.name for p in target.parent.iterdir()),
                [target.name])
