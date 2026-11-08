"""Step 11: offline, read-only paper-runtime acceptance preflight.

This is an integrity/operations check, not a market-data, historical-return,
Windows, broker-execution, or investment certification. It makes no HTTP
requests, creates no trading accounts, and never repairs ledgers automatically.
The user-specific Step 10 exception is delegated to Codex and does not
silently upgrade historical evidence to accepted.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from .overnight_settings import load as load_overnight_settings
from .overnight_paper import STRATEGIES, _load as read_overnight_ledger
from .entry_control import read_control
from .overnight_automation import _restore as read_cycle_state


class PreflightError(ValueError):
    pass


def _json(path, limit=2_000_000):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > limit:
        raise PreflightError("UNTRUSTED_LOCAL_REPORT_FILE")
    with path.open("r", encoding="utf-8") as stream:
        value = json.load(stream)
    if not isinstance(value, dict):
        raise PreflightError("UNTRUSTED_LOCAL_REPORT_SCHEMA")
    return value


def _check_research(root, strategy):
    path = root / "trader/state/overnight/research" / (strategy + ".json")
    if not path.exists() and not path.is_symlink():
        return "NO_REPORT"
    obj = _json(path)
    if (obj.get("strategy") != STRATEGIES[strategy] or
            obj.get("mode") != "PAPER_RESEARCH_ONLY" or
            obj.get("orders_possible") is not False or
            obj.get("entry_ready") is not False or
            obj.get("backtest_ready") is True):
        raise PreflightError("UNTRUSTED_PAPER_RESEARCH_REPORT")
    return "UNCERTIFIED_PAPER_RESEARCH"


def _check_backtest(root, strategy):
    path = root / "trader/state/overnight/backtests" / (strategy + ".json")
    if not path.exists() and not path.is_symlink():
        return "NO_REPORT"
    obj = _json(path)
    if (obj.get("schema") != 1 or obj.get("strategy") != strategy or
            obj.get("status") not in ("REPLAY_COMPLETE_UNCERTIFIED", "REPLAY_BLOCKED") or
            obj.get("acceptance") != "NOT_ACCEPTED" or
            obj.get("backtest_ready") is not False or
            obj.get("orders_possible") is not False or
            obj.get("paper_only") is not True or
            obj.get("research_only") is not True or
            obj.get("source_provenance_independently_verified") is not False or
            obj.get("historical_corporate_actions_verified") is not False):
        raise PreflightError("UNCERTIFIED_RESEARCH_CANNOT_BECOME_APPROVED")
    return "NOT_ACCEPTED_STEP10_CODEX_EXCEPTION"


def inspect(root):
    """Sanitized diagnostics; no secrets, symbols, positions, prices or P&L."""
    root = Path(root)
    if root.is_symlink() or not root.is_dir():
        raise PreflightError("ROOT_DIRECTORY_UNAVAILABLE_OR_SYMLINKED")
    checks = []
    issues = []

    def mark(area, status, *, failure=False):
        checks.append({"area": area, "status": status})
        if failure:
            issues.append(area)

    try:
        config = load_overnight_settings(root)
        mark("settings", "VALID_PAPER_ONLY")
    except (ValueError, TypeError, OSError, KeyError, UnicodeError) as exc:
        mark("settings", "INVALID_" + type(exc).__name__, failure=True)
        config = None

    path = root / "trader/state/overnight-automation.json"
    try:
        if path.exists() or path.is_symlink():
            if path.is_symlink():
                raise PreflightError("UNTRUSTED_AUTOMATION_STATE_PATH")
            state = read_cycle_state(path)
            if state.get("mode") != "PAPER_ONLY" or state.get("orders_possible") is not False:
                raise PreflightError("INVALID_AUTOMATION_STATE_MODE")
            mark("automation_state", "VALID_PAPER_ONLY")
        else:
            mark("automation_state", "NO_CYCLE_RECORDED")
    except (ValueError, TypeError, OSError, KeyError, UnicodeError) as exc:
        mark("automation_state", "INVALID_" + type(exc).__name__, failure=True)

    guard = root / "trader/state/entry-control.json"
    # The existing entry control is a sibling of paper-lifecycle.json.
    try:
        if guard.is_symlink():
            raise PreflightError("UNTRUSTED_ENTRY_CONTROL_PATH")
        if guard.exists():
            status = read_control(guard, strict=True)
            mark("entry_control", "HALTED" if status["halted"] else "VALID")
        else:
            mark("entry_control", "NOT_SET")
    except (ValueError, TypeError, OSError, KeyError, UnicodeError) as exc:
        mark("entry_control", "INVALID_" + type(exc).__name__, failure=True)

    active = 0
    # Default-enabled research on a clean checkout does not magically create
    # cash or count as an operational failure. Once users save an explicit
    # request or initialize either account, missing enabled strategy ledgers
    # are actionable and must remain ATTENTION_REQUIRED.
    has_saved_profile = (root / "trader/settings/overnight_automation.json").is_file()
    any_existing_account = any(
        (root / "trader/state/overnight" / kind / "ledger.json").is_file()
        for kind in ("swing", "positional"))
    for strategy in ("swing", "positional"):
        ledger = root / "trader/state/overnight" / strategy / "ledger.json"
        requested = bool(config and config["automation_enabled"] and
                         config[strategy]["enabled"] and
                         (has_saved_profile or any_existing_account))
        if not ledger.is_file() or ledger.is_symlink():
            mark(strategy + "_ledger",
                 "MISSING_ENABLED_ACCOUNT" if requested else "NOT_INITIALIZED",
                 failure=requested or ledger.is_symlink())
        else:
            try:
                state = read_overnight_ledger(ledger, strategy)
                active += 1
                if (config is not None and not config["monitor_stops"] and
                        len(state["positions"]) > 0):
                    mark(strategy + "_ledger", "OPEN_POSITION_MONITOR_DISABLED",
                         failure=True)
                else:
                    mark(strategy + "_ledger", "RECONCILED_PAPER_ONLY")
            except (ValueError, TypeError, OSError, KeyError, UnicodeError) as exc:
                mark(strategy + "_ledger", "INVALID_" + type(exc).__name__,
                     failure=True)
        for kind, checker in (("research", _check_research),
                              ("backtest", _check_backtest)):
            try:
                mark(strategy + "_" + kind, checker(root, strategy))
            except (ValueError, TypeError, OSError, KeyError, UnicodeError) as exc:
                mark(strategy + "_" + kind,
                     "INVALID_" + type(exc).__name__, failure=True)

    if issues:
        status = "ATTENTION_REQUIRED"
    elif active == 0:
        # No initialized account means this is not an operationally ready system,
        # even if the global master switch was enabled with both modes disabled.
        status = "SAFE_NOT_CONFIGURED"
    else:
        status = "PAPER_RUNTIME_INTEGRITY_PASSED"
    return {
        "schema": 1, "status": status, "mode": "PAPER_ONLY",
        "paper_only": True, "orders_possible": False,
        "network_calls": False, "checks": checks,
        "failed_areas": sorted(set(issues)),
        "accounts_present": active,
        "step10_historical_acceptance": "DELEGATED_TO_CODEX_EXCEPTION_NOT_PASSED",
        "step10_strategy_profitability_verified": False,
        "windows_validation": "DELEGATED_TO_CODEX_NOT_RUN",
        "scope": "LOCAL_RUNTIME_INTEGRITY_NOT_TRADING_OR_INVESTMENT_APPROVAL",
    }


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Read-only Step11 paper account, controls and report integrity preflight")
    parser.add_argument("--root", default=".")
    args = parser.parse_args(argv)
    try:
        result = inspect(args.root)
    except (ValueError, TypeError, OSError, KeyError, UnicodeError) as exc:
        result = {
            "schema": 1, "status": "ATTENTION_REQUIRED",
            "mode": "PAPER_ONLY", "orders_possible": False,
            "error_category": type(exc).__name__,
            "step10_historical_acceptance": "DELEGATED_TO_CODEX_EXCEPTION_NOT_PASSED",
        }
    print(json.dumps(result, sort_keys=True, allow_nan=False))
    return 2 if result["status"] == "ATTENTION_REQUIRED" else 0


if __name__ == "__main__":
    raise SystemExit(main())
