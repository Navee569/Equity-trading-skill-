"""Scanner state cannot be redirected by symlinks or shared temp filenames."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from india_trader.market_engine import (
    EngineError, _empty, _read_state, _write_state)


class ScannerStatePersistenceAudit(TestCase):
    def test_shared_legacy_temp_symlink_does_not_redirect_state_write(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "trader/state/market-engine.json"
            target.parent.mkdir(parents=True)
            old_tmp = target.with_name(target.name + ".tmp")
            outside = root / "outside.txt"
            outside.write_text("UNMODIFIED")
            try:
                old_tmp.symlink_to(outside)
            except (OSError, NotImplementedError):
                self.skipTest("symlinks unavailable on this filesystem")
            doc = _empty("2026-11-11")
            _write_state(target, doc)
            self.assertEqual(_read_state(target)["day"], "2026-11-11")
            self.assertEqual(outside.read_text(), "UNMODIFIED")
            self.assertTrue(old_tmp.is_symlink())

    def test_state_symlink_does_not_trust_or_overwrite_external_data(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "trader/state/market-engine.json"
            target.parent.mkdir(parents=True)
            outside = root / "elsewhere.json"
            outside.write_text("{}")
            try:
                target.symlink_to(outside)
            except (OSError, NotImplementedError):
                self.skipTest("symlinks unavailable on this filesystem")
            with self.assertRaisesRegex(EngineError, "symlink"):
                _read_state(target)
            with self.assertRaisesRegex(EngineError, "symlink"):
                _write_state(target, _empty("2026-11-11"))
            self.assertEqual(outside.read_text(), "{}")

    def test_repeat_writes_leave_no_unvalidated_temp_files(self):
        with TemporaryDirectory() as tmp:
            target = Path(tmp) / "trader/state/market-engine.json"
            for i in range(6):
                row = _empty("2026-11-11")
                row["broad_cursor"] = i
                _write_state(target, row)
            self.assertEqual(_read_state(target)["broad_cursor"], 5)
            self.assertEqual([p.name for p in target.parent.iterdir()],
                             ["market-engine.json"])
