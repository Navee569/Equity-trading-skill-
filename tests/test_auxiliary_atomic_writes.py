"""Concurrent auxiliary writers must not share a fixed scratch file."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import tempfile
from unittest import TestCase
from india_trader.insider_tracker import _save as save_insiders
from india_trader.paper_monitor import _save as save_monitor

class AuxiliaryAtomicWrites(TestCase):
    def test_parallel_writes_preserve_unrelated_legacy_temp_file(self):
        for save in (save_insiders, save_monitor):
            with self.subTest(writer=save.__module__), tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / 'state.json'
                legacy = path.with_name(path.name + '.tmp')
                legacy.write_text('unrelated existing file')
                with ThreadPoolExecutor(max_workers=4) as workers:
                    list(workers.map(lambda n: save(path, {'n':n}), range(24)))
                self.assertIn(json.loads(path.read_text())['n'], range(24))
                self.assertEqual(legacy.read_text(), 'unrelated existing file')
