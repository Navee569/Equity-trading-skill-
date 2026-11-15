"""Point 7 — authenticated, read-only dashboard projection of F11 paper evidence.

Never expose raw order journals, credentials, source file paths or unsigned
historical alpha as a validated performance result. The optional F11 reports
directory is configured by the server operator, not by a browser argument.
Existing production accounts, protective orders, strategy settings and
capital remain untouched.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path
import json
import math
import os
import re

from .core import IST
from .strategy_contracts import LEGACY, CANDIDATES

HORIZONS = ("intraday", "swing", "positional")
VERSIONS = {"baseline": LEGACY, "gemini": CANDIDATES}
REPORT_DIR_ENV = "DAY_TRADER_GEMINI_REVIEW_DIR"
SUMMARY_RE = re.compile(r"^f11-summary-(\d{8}T\d{12})\.json$")
MAX_SUMMARY_BYTES = 2 * 1024 * 1024
MAX_CAPTURE_BYTES = 32 * 1024 * 1024
STALE_AFTER = timedelta(hours=48)


class DashboardReviewError(ValueError):
    pass


def _reject_constant(value):
    raise DashboardReviewError("NONFINITE_PAPER_OBSERVATION")


def _safe_file(path: Path, limit: int) -> bytes:
    # Reject symlinks in the entire supplied ancestry, including any
    # symlinked report directory. Never follow a report-selected external
    # capture path. Only same-name files beside the summary are accepted.
    if any(part.is_symlink() for part in (path, *path.parents)):
        raise DashboardReviewError("SYMLINKED_PAPER_REPORT_REFUSED")
    if not path.is_file() or not 0 < path.stat().st_size <= limit:
        raise DashboardReviewError("MISSING_OR_OVERSIZED_PAPER_REPORT")
    return path.read_bytes()


def _json_bytes(raw):
    try:
        obj = json.loads(raw, parse_constant=_reject_constant)
    except (UnicodeError, ValueError, TypeError) as exc:
        raise DashboardReviewError("INVALID_PAPER_OBSERVATION_JSON") from exc
    if not isinstance(obj, dict):
        raise DashboardReviewError("PAPER_OBSERVATION_OBJECT_REQUIRED")
    return obj


def _clock(value):
    try:
        if not isinstance(value, str):
            raise ValueError("not a datetime")
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError("naive datetime")
        return parsed.astimezone(IST)
    except (ValueError, TypeError) as exc:
        raise DashboardReviewError("INVALID_PAPER_OBSERVATION_CLOCK") from exc


def _amount(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise DashboardReviewError("INVALID_PAPER_COMPARISON_AMOUNT")
    number = float(value)
    if not math.isfinite(number) or abs(number) > 1_000_000_000:
        raise DashboardReviewError("INVALID_PAPER_COMPARISON_AMOUNT")
    return round(number, 2)


def _count(value):
    if type(value) is not int or value < 0 or value > 10_000_000:
        raise DashboardReviewError("INVALID_PAPER_OBSERVATION_COUNT")
    return value


def _unavailable(status, *, reason):
    return {
        "mode": "PAPER_ONLY",
        "status": status,
        "reason": reason,
        "paper_only": True,
        "versions": {
            label: {h: {"expected": versions[h],
                        "observed": None, "matched": None}
                    for h in HORIZONS}
            for label, versions in VERSIONS.items()
        },
        "profiles": None,
        "comparison": None,
        "last_observed_at": None,
        "observations": 0,
        "provenance": {
            "source_capture_hash_verified": False,
            "market_marks_independently_verified": False,
            "broker_executions_independently_verified": False,
            "profitable_edge_certified": False,
        },
    }


def _project(summary, capture, now):
    if (summary.get("mode") != "PAPER_ONLY" or
            summary.get("status") !=
            "OBSERVED_PAPER_SNAPSHOTS_NOT_STATISTICALLY_ACCEPTED" or
            summary.get("separate_parallel_simulations") is not True or
            summary.get("shared_live_capital_claim") is not False or
            capture.get("mode") != "PAPER_ONLY" or
            not isinstance(capture.get("observations"), list) or
            not capture["observations"]):
        raise DashboardReviewError("UNVERIFIED_PARALLEL_PAPER_SUMMARY")
    stamp = _clock(summary.get("last_observed_at"))
    capture_clock = _clock(capture.get("captured_at"))
    if (stamp != capture_clock or
            stamp > now + timedelta(minutes=5) or
            summary.get("observations") != len(capture["observations"]) or
            summary.get("study_identity_sha256") !=
            capture.get("study_identity_sha256") or
            not isinstance(summary.get("study_identity_sha256"), str) or
            len(summary["study_identity_sha256"]) != 64):
        raise DashboardReviewError("PAPER_SUMMARY_SOURCE_TIMELINE_MISMATCH")
    latest = capture["observations"][-1]
    if (not isinstance(latest, dict) or latest.get("as_of") !=
            capture.get("captured_at") or
            not isinstance(latest.get("profiles"), dict)):
        raise DashboardReviewError("LATEST_PAPER_OBSERVATION_MISSING")
    reported = summary.get("profiles")
    progress = summary.get("sample_progress")
    comparison = summary.get("marked_equity_comparison")
    if (not isinstance(reported, dict) or set(reported) != set(VERSIONS) or
            not isinstance(progress, dict) or set(progress) != set(VERSIONS) or
            not isinstance(comparison, dict) or
            comparison.get("mode") != "PAPER_ONLY" or
            comparison.get("net_outperformance_NOT_CLAIMED") is not True or
            comparison.get("comparison") !=
            "TWO_SEPARATELY_FUNDED_RESEARCH_SIMULATIONS"):
        raise DashboardReviewError("PAPER_COMPARISON_PROVENANCE_MISSING")
    values = comparison.get("by_horizon")
    if not isinstance(values, dict) or set(values) != set(HORIZONS):
        raise DashboardReviewError("INCOMPLETE_PAPER_HORIZON_COMPARISON")
    if _amount(comparison.get("equal_paper_capital_per_profile_inr")) != (
            _amount(capture.get("capital_inr"))):
        raise DashboardReviewError("PAPER_COMPARISON_CAPITAL_MISMATCH")
    from .gemini_costs_stage5 import D, rup
    from .gemini_stage5_monthly_proof import validate as validate_months
    versions = {}
    profiles = {}
    for label, expected in VERSIONS.items():
        raw_accounts = latest["profiles"].get(label)
        reported_accounts = reported.get(label)
        milestones = progress.get(label)
        if (not isinstance(raw_accounts, dict) or
                set(raw_accounts) != set(HORIZONS) or
                not isinstance(reported_accounts, dict) or
                set(reported_accounts) != set(HORIZONS) or
                not isinstance(milestones, dict) or
                set(milestones) != set(HORIZONS)):
            raise DashboardReviewError("INCOMPLETE_PAPER_STRATEGY_VERSION_REPORT")
        versions[label] = {}
        profiles[label] = {}
        for horizon in HORIZONS:
            raw = raw_accounts[horizon]
            account = reported_accounts[horizon]
            gate = milestones[horizon]
            if not all(isinstance(x, dict) for x in (raw, account, gate)):
                raise DashboardReviewError("MALFORMED_PAPER_RISK_EVIDENCE")
            observed = raw.get("active_strategy_version")
            if (raw.get("mode") != "PAPER_ONLY" or
                    raw.get("orders_possible") is not False or
                    observed != expected[horizon]):
                raise DashboardReviewError("ACTIVE_PAPER_STRATEGY_VERSION_MISMATCH")
            cash = _amount(account.get("cash_inr"))
            equity = _amount(account.get("marked_equity_inr"))
            positions = raw.get("positions")
            trades = raw.get("trades")
            marks = raw.get("last_marks")
            if (not isinstance(positions, list) or
                    not isinstance(trades, list) or
                    not isinstance(marks, dict) or cash < 0 or
                    _amount(raw.get("cash_inr")) != cash or
                    _count(account.get("open_positions")) != len(positions)):
                raise DashboardReviewError("PAPER_ACCOUNT_CASH_OR_HOLDINGS_MISMATCH")
            try:
                from_source = rup(
                    D(raw["cash_inr"]) + sum((
                        D(marks[p["ticker"]]["price_inr"]) * p["quantity"]
                        for p in positions), D(0)))
            except (ValueError,TypeError,KeyError,ArithmeticError) as exc:
                raise DashboardReviewError("PAPER_SOURCE_MARK_PROOF_INCOMPLETE") from exc
            if _amount(float(from_source)) != equity:
                raise DashboardReviewError("PAPER_MARKED_EQUITY_NOT_DERIVED_FROM_SOURCE")
            if any(not isinstance(trade,dict) for trade in trades):
                raise DashboardReviewError("MALFORMED_PAPER_SELL_SOURCE_ROW")
            visible_trades = [
                trade for trade in trades
                if trade.get("strategy_version",LEGACY[horizon]) ==
                   expected[horizon]]
            source_completed = sum(
                type(trade.get("remaining_shares_after_exit")) is int and
                trade["remaining_shares_after_exit"] == 0
                for trade in visible_trades)
            if (_count(account.get("closed_trades")) != len(visible_trades) or
                    _count(account.get(
                        "completed_flat_to_flat_trades_with_proof")) !=
                    source_completed):
                raise DashboardReviewError("PAPER_CLOSED_TRADE_COUNT_NOT_SOURCE_BACKED")
            count = _count(gate.get("count")) if gate.get("count") is not None else None
            target = _count(gate.get("target"))
            if horizon == "positional":
                source_months = account.get("completed_positional_review_months")
                raw_proofs = raw.get("monthly_review_evidence")
                if source_months is None:
                    if raw_proofs is not None:
                        raise DashboardReviewError("MISSING_REPORTED_MONTHLY_REVIEW_PROOF")
                    expected_count = None
                else:
                    if not isinstance(source_months,list) or not isinstance(raw_proofs,list):
                        raise DashboardReviewError("PAPER_MONTHLY_REVIEW_SOURCE_MALFORMED")
                    try:
                        source_months_checked = validate_months(
                            raw_proofs,label,capture["captured_at"])
                    except (ValueError,TypeError,KeyError) as exc:
                        raise DashboardReviewError(
                            "PAPER_MONTHLY_REVIEW_PROOF_INVALID") from exc
                    if source_months_checked != source_months:
                        raise DashboardReviewError(
                            "PAPER_MONTHLY_MILESTONE_SOURCE_DISAGREES")
                    expected_count = len(source_months)
            else:
                expected_count = _count(
                    account.get("completed_flat_to_flat_trades_with_proof"))
            if (count != expected_count or
                    gate.get("sample_gate_met") is not
                    (count is not None and count >= target) or
                    target != {"intraday": 100, "swing": 40,
                               "positional": 3}[horizon]):
                raise DashboardReviewError("PAPER_SAMPLE_GATE_PROOF_MISMATCH")
            early = account.get("suspicious_sub_two_minute_exit_details", [])
            unknown_age = account.get("unverifiable_holding_period_trades", [])
            unknown_cycles = account.get(
                "unverifiable_closed_trade_completion", [])
            if not all(isinstance(items, list) for items in (
                    early, unknown_age, unknown_cycles)):
                raise DashboardReviewError("MALFORMED_PAPER_RISK_COUNTERS")
            versions[label][horizon] = {
                "expected": expected[horizon],
                "observed": observed,
                "matched": True,
            }
            profiles[label][horizon] = {
                "cash_inr": cash,
                "marked_equity_inr": equity,
                "open_positions": _count(account["open_positions"]),
                "completed_trades": _count(
                    account["completed_flat_to_flat_trades_with_proof"]),
                "sell_fills": _count(account["closed_trades"]),
                "early_exit_count": len(early),
                "unverified_exit_age_count": len(unknown_age),
                "unverified_completion_count": len(unknown_cycles),
                "legacy_trades_excluded": _count(account[
                    "legacy_closed_trades_excluded_from_candidate_sample"]),
                "sample_count": count,
                "sample_target": target,
                "sample_gate_met": gate["sample_gate_met"],
                "sample_basis": str(gate.get("observation_basis", ""))[:100],
                "reported_trade_anomaly_count": (
                    len(unknown_age)+len(unknown_cycles)+len(early)),
            }
    differences = {}
    for horizon in HORIZONS:
        row = values[horizon]
        if not isinstance(row, dict) or (
                row.get("marked_equity_is_not_a_verified_fill_or_a_profit_claim")
                is not True):
            raise DashboardReviewError("PAPER_MARK_PROVENANCE_INCOMPLETE")
        baseline = profiles["baseline"][horizon]["marked_equity_inr"]
        gemini = profiles["gemini"][horizon]["marked_equity_inr"]
        delta = _amount(row.get("gemini_minus_baseline_inr"))
        if (_amount(row.get("baseline_marked_equity_inr")) != baseline or
                _amount(row.get("gemini_marked_equity_inr")) != gemini or
                abs(delta - (gemini - baseline)) > 0.011):
            raise DashboardReviewError("PAPER_BASELINE_GEMINI_DELTA_MISMATCH")
        differences[horizon] = {
            "baseline_marked_equity_inr": baseline,
            "gemini_marked_equity_inr": gemini,
            "gemini_minus_baseline_inr": delta,
        }
    stale = now - stamp > STALE_AFTER
    return {
        "mode": "PAPER_ONLY",
        "paper_only": True,
        "status": ("STALE_OBSERVATION" if stale else
                   "OBSERVATIONS_RECORDED_UNVERIFIED"),
        "reason": ("Last comparison is older than 48 hours" if stale else
                   "Paper comparison is descriptive; source and execution "
                   "acceptance remain unverified"),
        "versions": versions,
        "profiles": profiles,
        "comparison": {
            "capital_per_profile_inr": _amount(capture["capital_inr"]),
            "by_horizon": differences,
            "mark_values_are_not_executable_exit_prices": True,
            "outperformance_certified": False,
            "separately_funded_virtual_profiles": True,
        },
        "last_observed_at": stamp.isoformat(),
        "observations": len(capture["observations"]),
        "provenance": {
            "source_capture_hash_verified": True,
            "market_marks_independently_verified": False,
            "broker_executions_independently_verified": False,
            "profitable_edge_certified": False,
        },
    }


def latest_review(now=None, reports_dir=None):
    """Read only a previously generated F11 summary and its paired snapshot.

    Missing configuration is not an error; the dashboard can still show
    the expected strategy versions without pretending accounts are running.
    """
    now = datetime.now(IST) if now is None else now.astimezone(IST)
    configured = (str(reports_dir) if reports_dir is not None
                  else os.environ.get(REPORT_DIR_ENV, ""))
    if not configured:
        return _unavailable("NOT_CONFIGURED",
                            reason="No separate F11 observation directory configured")
    root = Path(configured).expanduser()
    if not root.is_absolute():
        return _unavailable("SOURCE_UNAVAILABLE",
                            reason="Review directory must be an absolute path")
    try:
        if (any(p.is_symlink() for p in (root, *root.parents)) or
                not root.is_dir()):
            raise DashboardReviewError("UNTRUSTED_PAPER_REPORT_DIRECTORY")
        matching = sorted(
            (item for item in root.iterdir()
             if SUMMARY_RE.fullmatch(item.name)),
            key=lambda item: item.name, reverse=True)
        if not matching:
            return _unavailable(
                "NO_OBSERVATIONS", reason="No recorded F11 comparison summaries")
        # Fail closed on the latest report, never fall back to an older
        # apparently-successful file when a newer report is damaged.
        summary_file = matching[0]
        summary = _json_bytes(_safe_file(summary_file, MAX_SUMMARY_BYTES))
        date_part = SUMMARY_RE.fullmatch(summary_file.name).group(1)
        capture_file = root / ("f11-capture-" + date_part + ".json")
        capture_bytes = _safe_file(capture_file, MAX_CAPTURE_BYTES)
        if (summary.get("source_capture_sha256") !=
                sha256(capture_bytes).hexdigest()):
            raise DashboardReviewError("PAPER_SNAPSHOT_SHA256_MISMATCH")
        return _project(summary, _json_bytes(capture_bytes), now)
    except (DashboardReviewError, OSError, ValueError, TypeError,
            KeyError, IndexError, AttributeError, ArithmeticError):
        return _unavailable(
            "SOURCE_UNAVAILABLE",
            reason="Comparison observation is missing, inconsistent or unreadable")


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Read-only Point 7 review")
    parser.add_argument("--reports-dir")
    args = parser.parse_args()
    print(json.dumps(latest_review(reports_dir=args.reports_dir),
                     indent=2, allow_nan=False))
