"""Step 11 operational QA: paper-only, read-only and fail-closed state audit."""
from __future__ import annotations

from tests.nifty500_fixture import allow_synthetic_nifty500
import contextlib
from datetime import datetime
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from india_trader import overnight_paper as paper
from india_trader import step11_audit as audit
from india_trader.core import IST
from india_trader.entry_control import set_control, control_path
from tests.test_step8_overnight import (
    NAME, SIGNAL_TIME, SETTLE_TIME, SECOND_TIME, NextDayFeed,
    swing_report, positional_report,
)


class Step11Preflight(unittest.TestCase):
    def setUp(self):
        allow_synthetic_nifty500(self)
        tmp = tempfile.TemporaryDirectory(prefix="step11-integrated-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def config(self, **overrides):
        from india_trader.overnight_settings import DEFAULT
        return {**json.loads(json.dumps(DEFAULT)), **overrides}

    def save_config(self, cfg):
        file = self.root / "trader/settings/overnight_automation.json"
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(json.dumps(cfg), encoding="utf-8")

    def account(self, strategy="swing", amount=500000):
        paper.initialize(self.root, strategy, amount, now=SIGNAL_TIME)
        return paper._path(self.root, strategy)

    def report_path(self, strategy, kind):
        p = self.root / "trader/state/overnight" / kind / (strategy + ".json")
        p.parent.mkdir(parents=True, exist_ok=True)
        return p

    def test_01_fresh_install_is_safe_not_false_operational_approval(self):
        result = audit.inspect(self.root)
        self.assertEqual(result["status"], "SAFE_NOT_CONFIGURED")
        self.assertEqual(result["accounts_present"], 0)
        self.assertFalse(result["orders_possible"])
        self.assertFalse(result["step10_strategy_profitability_verified"])
        self.assertFalse(list(self.root.iterdir()), "audit must not write anything")

    def test_02_enabled_automation_requires_real_initialized_account(self):
        cfg = self.config(automation_enabled=True)
        cfg["swing"]["enabled"] = True
        cfg["positional"]["enabled"] = False
        self.save_config(cfg)
        result = audit.inspect(self.root)
        self.assertEqual(result["status"], "ATTENTION_REQUIRED")
        self.assertIn("swing_ledger", result["failed_areas"])
        self.assertNotIn("positional_ledger", result["failed_areas"])

    def test_03_two_accounts_reconcile_without_mutating_any_state(self):
        first = self.account("swing")
        second = self.account("positional", 350000)
        before = (first.read_bytes(), second.read_bytes())
        result = audit.inspect(self.root)
        self.assertEqual(result["status"], "PAPER_RUNTIME_INTEGRITY_PASSED")
        self.assertEqual(result["accounts_present"], 2)
        self.assertEqual((first.read_bytes(), second.read_bytes()), before)
        self.assertNotEqual(first, second)

    def test_04_corrupt_account_never_reports_ready(self):
        original = self.account("swing")
        original.write_text("{ corrupt", encoding="utf-8")
        outcome = audit.inspect(self.root)
        self.assertEqual(outcome["status"], "ATTENTION_REQUIRED")
        self.assertIn("swing_ledger", outcome["failed_areas"])
        self.assertEqual(original.read_text(), "{ corrupt")

    def test_05_swapping_account_identity_is_detected(self):
        swing = self.account("swing")
        positional = self.account("positional")
        swing.write_bytes(positional.read_bytes())
        result = audit.inspect(self.root)
        self.assertEqual(result["status"], "ATTENTION_REQUIRED")
        self.assertIn("swing_ledger", result["failed_areas"])

    def test_06_open_positions_cannot_have_monitor_silently_disabled(self):
        path = self.account("swing")
        source = swing_report()
        paper.stage(self.root, "swing", source, now=SIGNAL_TIME)
        entry = float(source["signals"][0]["entry"])
        settled = paper.settle(self.root, "swing",
                               manager=NextDayFeed({NAME:entry}), now=SETTLE_TIME)
        self.assertEqual(settled["status"], "SETTLED", settled)
        cfg = self.config(monitor_stops=False)
        self.save_config(cfg)
        before = path.read_bytes()
        result = audit.inspect(self.root)
        self.assertEqual(result["status"], "ATTENTION_REQUIRED")
        self.assertIn("swing_ledger", result["failed_areas"])
        self.assertEqual(path.read_bytes(), before)

    def test_07_invalid_report_cannot_expose_executable_order_mode(self):
        self.account("swing")
        report = swing_report()
        report["orders_possible"] = True
        target = self.report_path("swing", "research")
        target.write_text(json.dumps(report))
        result = audit.inspect(self.root)
        self.assertEqual(result["status"], "ATTENTION_REQUIRED")
        self.assertIn("swing_research", result["failed_areas"])

    def test_08_valid_research_remains_read_only_and_uncertified(self):
        # Both are enabled by default; initialize both to test a COMPLETE
        # operational preflight, not missing-account readiness.
        self.account("swing")
        self.account("positional")
        target = self.report_path("swing", "research")
        target.write_text(json.dumps(swing_report(), allow_nan=False))
        result = audit.inspect(self.root)
        self.assertEqual(result["status"], "PAPER_RUNTIME_INTEGRITY_PASSED")
        observed = next(x for x in result["checks"]
                        if x["area"] == "swing_research")
        self.assertEqual(observed["status"], "UNCERTIFIED_PAPER_RESEARCH")

    def test_09_forged_accepted_backtest_blocks_preflight(self):
        # Both are enabled by default; initialize both to test a COMPLETE
        # operational preflight, not missing-account readiness.
        self.account("swing")
        self.account("positional")
        content = {"schema":1, "strategy":"swing",
            "status":"REPLAY_COMPLETE_UNCERTIFIED",
            "acceptance":"NOT_ACCEPTED", "backtest_ready":False,
            "orders_possible":False, "paper_only":True, "research_only":True,
            "source_provenance_independently_verified":False,
            "historical_corporate_actions_verified":False}
        destination = self.report_path("swing", "backtests")
        destination.write_text(json.dumps(content))
        self.assertEqual(audit.inspect(self.root)["status"],
                         "PAPER_RUNTIME_INTEGRITY_PASSED")
        self.assertEqual(audit.inspect(self.root)["step10_historical_acceptance"],
                         "DELEGATED_TO_CODEX_EXCEPTION_NOT_PASSED")
        content["acceptance"] = "ACCEPTED"
        destination.write_text(json.dumps(content))
        result = audit.inspect(self.root)
        self.assertEqual(result["status"], "ATTENTION_REQUIRED")
        self.assertIn("swing_backtest", result["failed_areas"])

    def test_10_broken_global_entry_halt_file_is_not_accepted(self):
        path = control_path(self.root / "trader/state/paper-lifecycle.json")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('{"halted": false, "api_key": "sensitive"}')
        result = audit.inspect(self.root)
        self.assertIn("entry_control", result["failed_areas"])
        self.assertNotIn("sensitive", json.dumps(result))
        set_control(path, halted=True, reason="manual paper halt", now=SIGNAL_TIME)
        result = audit.inspect(self.root)
        self.assertEqual(result["status"], "SAFE_NOT_CONFIGURED")
        self.assertIn({"area":"entry_control", "status":"HALTED"}, result["checks"])

    def test_11_secrets_in_untrusted_report_never_reappear_in_output(self):
        self.account("swing")
        p = self.report_path("swing", "backtests")
        p.write_text('{"api_key":"a-private-secret-123","acceptance":"ACCEPTED"}')
        output = audit.inspect(self.root)
        self.assertEqual(output["status"], "ATTENTION_REQUIRED")
        self.assertNotIn("a-private-secret", json.dumps(output))

    def test_12_no_provider_AI_broker_or_network_calls_and_no_artifact_writes(self):
        # Both are enabled by default; initialize both to test a COMPLETE
        # operational preflight, not missing-account readiness.
        self.account("swing")
        self.account("positional")
        before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        with patch("india_trader.market_data_manager.MarketDataManager",
                   side_effect=AssertionError("broker provider invoked")), \
             patch("india_trader.overnight_ai.veto_buys",
                   side_effect=AssertionError("AI invoked")):
            state = audit.inspect(self.root)
        after = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        self.assertEqual(state["status"], "PAPER_RUNTIME_INTEGRITY_PASSED")
        self.assertEqual(before, after)

    def test_13_cli_reports_machine_readable_status_and_nonzero_on_failure(self):
        with contextlib.redirect_stdout(io.StringIO()) as buffer:
            self.assertEqual(audit.main(["--root", str(self.root)]), 0)
        self.assertEqual(json.loads(buffer.getvalue())["status"],
                         "SAFE_NOT_CONFIGURED")
        self.account("swing")
        p = self.report_path("swing", "backtests")
        p.write_text('not json')
        with contextlib.redirect_stdout(io.StringIO()) as buffer:
            self.assertEqual(audit.main(["--root", str(self.root)]), 2)
        self.assertEqual(json.loads(buffer.getvalue())["status"],
                         "ATTENTION_REQUIRED")

    def test_14_cross_strategy_settlement_never_steals_other_capital_or_position(self):
        a = self.account("swing", 500000)
        b = self.account("positional", 350000)
        swing = swing_report()
        positional = positional_report()
        self.assertEqual(paper.stage(self.root, "swing", swing,
                         now=SIGNAL_TIME)["status"], "STAGED")
        self.assertEqual(paper.stage(self.root, "positional", positional,
                         now=SIGNAL_TIME)["status"], "STAGED")
        original_pos = b.read_bytes()
        swing_entry = float(swing["signals"][0]["entry"])
        first = paper.settle(self.root, "swing",
                             manager=NextDayFeed({NAME:swing_entry}), now=SETTLE_TIME)
        self.assertEqual(first["status"], "SETTLED")
        self.assertEqual(b.read_bytes(), original_pos)
        self.assertTrue(paper.snapshot(self.root, "swing")["positions"])
        self.assertFalse(paper.snapshot(self.root, "positional")["positions"])
        positional_entry = float(next(x for x in positional["proposals"]
                                      if x["action"] == "BUY")["reference_close"])
        original_swing = a.read_bytes()
        second = paper.settle(self.root, "positional",
                             manager=NextDayFeed({NAME:positional_entry}), now=SETTLE_TIME)
        self.assertEqual(second["status"], "SETTLED")
        self.assertTrue(paper.snapshot(self.root, "positional")["positions"])
        self.assertEqual(a.read_bytes(), original_swing)
        self.assertEqual(audit.inspect(self.root)["status"],
                         "PAPER_RUNTIME_INTEGRITY_PASSED")


    def test_15_protective_exit_never_uses_AI_or_mutates_other_strategy(self):
        self.account("swing", 500000)
        positional = self.account("positional", 350000)
        swing = swing_report()
        paper.stage(self.root, "swing", swing, now=SIGNAL_TIME)
        price = float(swing["signals"][0]["entry"])
        filled = paper.settle(self.root, "swing",
                             manager=NextDayFeed({NAME:price}), now=SETTLE_TIME)
        self.assertEqual(filled["status"], "SETTLED")
        before = positional.read_bytes()
        with patch("india_trader.overnight_ai.veto_buys",
                   side_effect=AssertionError("AI must never gate a protective sell")):
            triggered = paper.monitor_eod(
                self.root, "swing",
                manager=NextDayFeed({NAME:price * .65}, day=SECOND_TIME.date()),
                now=SECOND_TIME)
        self.assertEqual(triggered["status"], "STOP_EXITS_STAGED")
        self.assertEqual(positional.read_bytes(), before)
        self.assertTrue(paper.snapshot(self.root, "swing")["positions"])
        swing_state = paper._load(paper._path(self.root, "swing"), "swing")
        self.assertEqual(swing_state["overnight_batches"][-1]["status"], "STAGED")
        self.assertEqual(swing_state["overnight_batches"][-1]["actions"][0]["side"], "SELL")
        self.assertEqual(audit.inspect(self.root)["status"],
                         "PAPER_RUNTIME_INTEGRITY_PASSED")


    def test_16_nonexistent_or_symlink_root_never_reports_safe(self):
        missing = self.root / "missing-project"
        with self.assertRaisesRegex(audit.PreflightError,
                                    "ROOT_DIRECTORY_UNAVAILABLE"):
            audit.inspect(missing)
        with contextlib.redirect_stdout(io.StringIO()) as buffer:
            code = audit.main(["--root", str(missing)])
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(buffer.getvalue())["status"], "ATTENTION_REQUIRED")
        target = self.root / "link-project"
        try:
            target.symlink_to(self.root, target_is_directory=True)
        except (OSError, NotImplementedError):
            pass
        else:
            with self.assertRaises(audit.PreflightError):
                audit.inspect(target)

    def test_17_primary_python_cli_dispatches_existing_preflight(self):
        from india_trader.__main__ import main
        with contextlib.redirect_stdout(io.StringIO()) as buffer:
            self.assertEqual(main(["step11-preflight", "--root", str(self.root)]), 0)
        payload = json.loads(buffer.getvalue())
        self.assertEqual(payload["status"], "SAFE_NOT_CONFIGURED")
        self.assertEqual(payload["step10_historical_acceptance"],
                         "DELEGATED_TO_CODEX_EXCEPTION_NOT_PASSED")


    def test_18_master_switch_alone_never_means_runtime_is_ready(self):
        cfg = self.config(automation_enabled=True)
        cfg["swing"]["enabled"] = False
        cfg["positional"]["enabled"] = False
        self.save_config(cfg)
        result = audit.inspect(self.root)
        self.assertEqual(result["status"], "SAFE_NOT_CONFIGURED")
        self.assertEqual(result["accounts_present"], 0)
        self.assertEqual(result["failed_areas"], [])



if __name__ == "__main__":
    unittest.main()
