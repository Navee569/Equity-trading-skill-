"""AI committee usage ledger persistence cannot follow redirected temp/state paths."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from india_trader.ai_committee import (
    CommitteeError, _blank_state, _save, _state)


class AiStatePersistenceAudit(TestCase):
    def test_predictable_old_temp_symlink_never_overwritten(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "trader/state/ai-committee.json"
            target.parent.mkdir(parents=True)
            old_tmp = target.with_name(target.name + ".tmp")
            outside = root / "outside.json"
            outside.write_text("DO NOT MODIFY")
            try:
                old_tmp.symlink_to(outside)
            except (OSError, NotImplementedError):
                self.skipTest("symlinks unavailable")
            _save(target, _blank_state("2026-11-11"))
            self.assertEqual(outside.read_text(), "DO NOT MODIFY")
            self.assertEqual(_state(target, "2026-11-11")["usage"]["calls"], 0)
            self.assertTrue(old_tmp.is_symlink())

    def test_state_symlink_cannot_be_read_or_overwritten(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "ai.json"
            outside = root / "elsewhere.json"
            outside.write_text("{}")
            try:
                target.symlink_to(outside)
            except (OSError, NotImplementedError):
                self.skipTest("symlinks unavailable")
            with self.assertRaisesRegex(CommitteeError, "SYMLINK"):
                _state(target, "2026-11-11")
            with self.assertRaisesRegex(CommitteeError, "SYMLINK"):
                _save(target, _blank_state("2026-11-11"))
            self.assertEqual(outside.read_text(), "{}")
