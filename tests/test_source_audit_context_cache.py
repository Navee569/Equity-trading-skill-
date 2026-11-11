"""AI advisory context caches may not redirect or collide on shared temps."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from india_trader.company_context import (
    CACHE, MEMBERSHIP_CACHE, ContextCollector, ContextError,
    _atomic_context_cache)
from india_trader.core import IST
from datetime import datetime


class ContextCacheSafetyAudit(TestCase):
    def test_preexisting_legacy_cache_temp_symlinks_cannot_modify_external_file(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            outside = root / "external.txt"
            outside.write_text("UNCHANGED")
            for relative in (CACHE, MEMBERSHIP_CACHE):
                path = root / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                old_temp = path.with_name(path.name + ".tmp")
                try:
                    old_temp.symlink_to(outside)
                except (OSError, NotImplementedError):
                    self.skipTest("symlinks unavailable")
                _atomic_context_cache(path, {"version": 1, "orders_possible": False})
                self.assertEqual(outside.read_text(), "UNCHANGED")
                self.assertTrue(old_temp.is_symlink())
                self.assertTrue(path.is_file())

    def test_symlink_cache_target_is_rejected(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / CACHE
            path.parent.mkdir(parents=True, exist_ok=True)
            external = root / "elsewhere.json"
            external.write_text("{}")
            try:
                path.symlink_to(external)
            except (OSError, NotImplementedError):
                self.skipTest("symlinks unavailable")
            with self.assertRaisesRegex(ContextError, "redirected"):
                _atomic_context_cache(path, {"version": 1})
            self.assertEqual(external.read_text(), "{}")

    def test_regular_context_collector_save_is_atomic(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            collector = ContextCollector(root)
            when = datetime(2026, 11, 11, 10, tzinfo=IST)
            collector._save(["RELIANCE.NS"], when, [], {})
            state = root / CACHE
            self.assertTrue(state.is_file())
            self.assertFalse(any(p.suffix == ".tmp"
                                 for p in state.parent.iterdir()))
