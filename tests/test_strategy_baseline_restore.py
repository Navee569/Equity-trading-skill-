import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from india_trader import strategy_baseline_snapshot as snapshot_module
from india_trader.strategy_baseline_restore import (
    SnapshotError, restore_snapshot,
)


def _fake_git(_root, *args):
    if args == ("rev-parse", "HEAD"):
        return "a" * 40
    if args == ("status", "--porcelain", "--untracked-files=no"):
        return ""
    if args == ("rev-parse", "--abbrev-ref", "HEAD"):
        return "stage1-test"
    return None


def _seed(root):
    (root / "trader/state/overnight/swing").mkdir(parents=True)
    (root / "trader/settings").mkdir(parents=True)
    (root / "examples").mkdir()
    (root / "trader/state/paper-lifecycle.json").write_text(
        '{"cash_inr": 100000}\n', encoding="utf-8")
    (root / "trader/settings/risk.json").write_text(
        '{"max_positions": 4}\n', encoding="utf-8")
    (root / "examples/paper_lifecycle_config.json").write_text(
        '{"initial_capital_inr": 100000}\n', encoding="utf-8")
    (root / ".env").write_text("must not be backed up\n", encoding="utf-8")


class StrategyBaselineRestoreTest(unittest.TestCase):
    def test_dry_run_then_apply_restores_files_and_keeps_pre_restore_snapshot(self):
        with TemporaryDirectory() as temporary:
            base = Path(temporary)
            root = base / "checkout"
            root.mkdir()
            _seed(root)
            before = base / "before-stage1"
            with patch.object(snapshot_module, "_git", side_effect=_fake_git):
                manifest = snapshot_module.snapshot(root, before)

            self.assertFalse((before / ".env").exists())
            original_ledger = (root / "trader/state/paper-lifecycle.json")
            original_settings = root / "trader/settings/risk.json"
            original_ledger.write_text('{"cash_inr": 7}\n', encoding="utf-8")
            original_settings.write_text('{"max_positions": 99}\n',
                                         encoding="utf-8")
            later_ledger = root / "trader/state/overnight/swing/ledger.json"
            later_ledger.write_text('{"cash_inr": 8}\n', encoding="utf-8")

            dry = restore_snapshot(root, before)
            self.assertEqual(dry["status"], "DRY_RUN")
            self.assertEqual(original_ledger.read_text(encoding="utf-8"),
                             '{"cash_inr": 7}\n')
            self.assertTrue(later_ledger.exists())
            self.assertTrue(any(item["action"] == "REMOVE"
                                for item in dry["actions"]))

            pre_restore = base / "before-rollback"
            with patch.object(snapshot_module, "_git", side_effect=_fake_git):
                applied = restore_snapshot(
                    root, before, apply=True,
                    pre_restore_destination=pre_restore)

            self.assertEqual(applied["status"], "APPLIED")
            self.assertEqual(json.loads(original_ledger.read_text(encoding="utf-8")),
                             {"cash_inr": 100000})
            self.assertEqual(json.loads(original_settings.read_text(encoding="utf-8")),
                             {"max_positions": 4})
            self.assertFalse(later_ledger.exists())
            self.assertEqual(applied["pre_restore_snapshot"], str(pre_restore.resolve()))
            pre_manifest = json.loads(
                (pre_restore / "manifest.json").read_text(encoding="utf-8"))
            self.assertTrue(any(
                item["path"] == "trader/state/overnight/swing/ledger.json" and
                item["status"] == "COPIED"
                for item in pre_manifest["files"]))

    def test_apply_requires_separate_pre_restore_backup(self):
        with TemporaryDirectory() as temporary:
            base = Path(temporary)
            root = base / "checkout"
            root.mkdir()
            _seed(root)
            backup = base / "backup"
            with patch.object(snapshot_module, "_git", side_effect=_fake_git):
                snapshot_module.snapshot(root, backup)
            with self.assertRaisesRegex(SnapshotError, "PRE_RESTORE_BACKUP_REQUIRED"):
                restore_snapshot(root, backup, apply=True)

    def test_tampered_payload_is_refused_before_any_restore(self):
        with TemporaryDirectory() as temporary:
            base = Path(temporary)
            root = base / "checkout"
            root.mkdir()
            _seed(root)
            backup = base / "backup"
            with patch.object(snapshot_module, "_git", side_effect=_fake_git):
                snapshot_module.snapshot(root, backup)
            target = root / "trader/state/paper-lifecycle.json"
            target.write_text('{"cash_inr": 50}\n', encoding="utf-8")
            (backup / "trader/state/paper-lifecycle.json").write_text(
                '{"cash_inr": 100001}\n', encoding="utf-8")
            with self.assertRaisesRegex(SnapshotError,
                                        "SNAPSHOT_PAYLOAD_CHECKSUM_MISMATCH"):
                restore_snapshot(root, backup)
            self.assertEqual(target.read_text(encoding="utf-8"),
                             '{"cash_inr": 50}\n')

    def test_path_traversal_and_wrong_checkout_are_refused(self):
        with TemporaryDirectory() as temporary:
            base = Path(temporary)
            root = base / "checkout"
            root.mkdir()
            _seed(root)
            backup = base / "backup"
            with patch.object(snapshot_module, "_git", side_effect=_fake_git):
                snapshot_module.snapshot(root, backup)
            manifest_path = backup / "manifest.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest["files"][0]["path"] = "../outside.json"
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            with self.assertRaisesRegex(SnapshotError, "INVALID_SNAPSHOT_PATH"):
                restore_snapshot(root, backup)
            other = base / "other-checkout"
            other.mkdir()
            with self.assertRaisesRegex(SnapshotError,
                                        "SNAPSHOT_IDENTITY_OR_SCHEMA_MISMATCH"):
                restore_snapshot(other, backup)

    def test_snapshot_directory_cannot_be_inside_checkout(self):
        with TemporaryDirectory() as temporary:
            base = Path(temporary)
            root = base / "checkout"
            root.mkdir()
            _seed(root)
            with patch.object(snapshot_module, "_git", side_effect=_fake_git):
                snapshot_module.snapshot(root, base / "outside")
            with self.assertRaisesRegex(SnapshotError,
                                        "INVALID_OR_IN_ROOT_SNAPSHOT"):
                restore_snapshot(root, root / "backup")

    def test_snapshot_source_symlinked_ancestor_is_rejected(self):
        with TemporaryDirectory() as temporary:
            base = Path(temporary)
            root = base / "checkout"
            root.mkdir()
            _seed(root)
            actual = (root / "trader/state/paper-lifecycle.json").resolve(strict=True)
            with patch.object(snapshot_module, "_git", side_effect=_fake_git):
                with patch.object(Path, "is_symlink", autospec=True,
                                  side_effect=lambda path: path == actual):
                    with self.assertRaisesRegex(
                            SnapshotError, "UNSAFE_SNAPSHOT_SOURCE"):
                        snapshot_module.snapshot(root, base / "backup")

    def test_snapshot_path_symlink_is_rejected(self):
        with TemporaryDirectory() as temporary:
            base = Path(temporary)
            root = base / "checkout"
            root.mkdir()
            _seed(root)
            real = base / "real-backup"
            with patch.object(snapshot_module, "_git", side_effect=_fake_git):
                snapshot_module.snapshot(root, real)
            alias = base / "backup-alias"
            with patch.object(Path, "is_symlink", autospec=True,
                              side_effect=lambda path: path == alias):
                with self.assertRaisesRegex(
                        SnapshotError, "REFUSE_SYMLINK_PATH_COMPONENT"):
                    restore_snapshot(root, alias)


if __name__ == "__main__":
    unittest.main()
