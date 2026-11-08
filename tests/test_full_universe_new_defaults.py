"""Policy regression: full NSE scanning, opt-in AI, safe paper defaults.

The offline fixture never downloads market data or creates a paper account.
"""
from datetime import date, datetime
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import unittest

from india_trader.core import IST
from india_trader.overnight_settings import DEFAULT, load
from india_trader.paper_lifecycle import load_config
from india_trader import overnight_universe


class SafeStrategyDefaults(unittest.TestCase):
    def test_new_installation_uses_full_universe_both_strategies_and_no_ai(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = load(root)
            self.assertTrue(settings["automation_enabled"])
            self.assertTrue(settings["universe_enabled"])
            self.assertTrue(settings["swing"]["enabled"])
            self.assertTrue(settings["positional"]["enabled"])
            self.assertFalse(settings["ai_veto_enabled"])
            self.assertTrue(settings["monitor_stops"])
            self.assertEqual(settings["mode"], "PAPER_ONLY")
            self.assertFalse((root / "trader/state/overnight/swing/ledger.json").exists())
            self.assertFalse((root / "trader/state/overnight/positional/ledger.json").exists())
            self.assertFalse((root / "trader/settings/overnight_automation.json").exists())
        self.assertFalse(load_config(Path("examples/paper_lifecycle_config.json"))["ai_debate_enabled"])

    def test_prior_explicit_saved_disabled_flags_remain_authoritative(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / "trader/settings/overnight_automation.json"
            state.parent.mkdir(parents=True)
            original = {**DEFAULT, "automation_enabled": False,
                        "universe_enabled": False,
                        "swing": {**DEFAULT["swing"], "enabled": False},
                        "positional": {**DEFAULT["positional"], "enabled": False}}
            state.write_text(json.dumps(original))
            observed = load(root)
            self.assertFalse(observed["automation_enabled"])
            self.assertFalse(observed["swing"]["enabled"])
            self.assertFalse(observed["positional"]["enabled"])
            self.assertFalse(observed["universe_enabled"])

    def test_preflight_distinguishes_new_default_from_explicit_user_request(self):
        from india_trader.step11_audit import inspect
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            fresh = inspect(root)
            self.assertEqual(fresh["status"], "SAFE_NOT_CONFIGURED")
            self.assertEqual(fresh["accounts_present"], 0)
            self.assertEqual(fresh["failed_areas"], [])
            # Explicitly saving enablement without initializing accounts
            # must trigger attention, not false operational readiness.
            p = root / "trader/settings/overnight_automation.json"
            p.parent.mkdir(parents=True)
            p.write_text(json.dumps(DEFAULT))
            unready = inspect(root)
            self.assertEqual(unready["status"], "ATTENTION_REQUIRED")
            self.assertIn("swing_ledger", unready["failed_areas"])
            self.assertIn("positional_ledger", unready["failed_areas"])
            self.assertFalse(unready["orders_possible"])

    def test_unattended_full_pass_never_uses_manual_batch_size(self):
        timestamp = datetime(2026, 11, 9, 1, 30, tzinfo=IST)
        class Clock:
            @staticmethod
            def now(tz):
                return timestamp
        done = {"status": "COMPLETE", "paper_only": True, "orders_possible": False}
        with (patch.object(overnight_universe, "datetime", Clock),
              patch.object(overnight_universe, "_source_day",
                           return_value=date(2026, 11, 6)),
              patch.object(overnight_universe, "once", return_value=done) as process,
              patch.object(overnight_universe.clock_time, "sleep",
                           side_effect=KeyboardInterrupt)):
            with self.assertRaises(KeyboardInterrupt):
                overnight_universe.main(["run", "--batch-size", "1"])
            self.assertEqual(process.call_count, 1)
            self.assertIsNone(process.call_args.kwargs["max_symbols"])
            self.assertFalse(process.call_args.kwargs["research_only"])


if __name__ == "__main__":
    unittest.main()
