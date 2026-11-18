"""Strict Stage 2 admission for monthly POS_MOMENTUM paper proposals."""
from __future__ import annotations
from datetime import datetime, time
from decimal import Decimal
from hashlib import sha256

from .core import IST, symbol
from .positional_momentum import PROFILE
from .strategy_contracts import stamp


class MonthlyStageError(ValueError):
    pass


def admit(report, state, clock, *, root):
    if (not isinstance(report, dict) or
            report.get("strategy") != "POS_MOMENTUM" or
            report.get("strategy_version") != PROFILE or
            report.get("upstream_revision") != "LOCAL_GEMINI_20261114_STAGE2" or
            state.get("active_strategy_version") != PROFILE or
            report.get("mode") != "PAPER_RESEARCH_ONLY" or
            report.get("orders_possible") is not False or
            report.get("entry_ready") is not False or
            report.get("backtest_ready") is not False or
            report.get("status") not in ("SCANNED", "RISK_OFF")):
        raise MonthlyStageError("UNTRUSTED_LOCAL_MONTHLY_RESEARCH")
    from .overnight_paper import _stamp, _date
    day = _date(report.get("as_of"))
    generated = _stamp(report.get("generated_at"))
    if (generated > clock or generated < datetime.combine(day, time(18, 0), IST)
            or (clock.date() - day).days > 7):
        raise MonthlyStageError("MONTHLY_RESEARCH_NOT_FINAL")
    if report.get("regime", {}).get("state") not in ("RISK-ON", "RISK-OFF"):
        raise MonthlyStageError("MONTHLY_NIFTY500_REGIME_UNVERIFIED")
    if ((report["status"] == "RISK_OFF") !=
            (report["regime"]["state"] == "RISK-OFF")):
        raise MonthlyStageError("INCONSISTENT_POS_MOMENTUM_REGIME")
    coverage = report.get("universe_coverage", {})
    from .nifty500_universe import (
        MIN_CONSTITUENTS, MAX_CONSTITUENTS, current_nifty500_master)
    if (not isinstance(coverage, dict) or
            coverage.get("complete") is not True or
            coverage.get("paper_staging_eligible") is not True or
            type(coverage.get("total")) is not int or
            not MIN_CONSTITUENTS <= coverage["total"] <= MAX_CONSTITUENTS or
            type(coverage.get("valid")) is not int or
            coverage["valid"] != coverage["total"] or
            type(coverage.get("excluded")) is not int or
            coverage["excluded"] != 0):
        raise MonthlyStageError("FULL_NIFTY500_HISTORY_REQUIRED")
    # A caller can claim complete=True with only 400 historically surviving
    # stocks, or even 500 unrelated NSE symbols. Revalidate the *original*
    # official source membership at staging time, not the asserted count.
    try:
        master = current_nifty500_master(root, now=clock)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise MonthlyStageError(
            "OFFICIAL_NIFTY500_MEMBERSHIP_UNAVAILABLE_FOR_MONTHLY_ENTRY") from exc
    actual_digest = sha256(
        chr(10).join(sorted(master)).encode("utf8")).hexdigest()
    if (coverage["total"] != len(master) or
            coverage.get("universe_sha256") != actual_digest):
        raise MonthlyStageError(
            "MONTHLY_REPORT_MEMBERSHIP_NOT_CURRENT_OFFICIAL_NIFTY500")
    from .positional_momentum_scan import is_month_end
    if not is_month_end(day, root=root, now=clock):
        raise MonthlyStageError("NOT_LAST_ELIGIBLE_MONTH_SESSION")
    candidates = report.get("proposals")
    quality = report.get("source_quality")
    ranked = report.get("ranked")
    if not isinstance(candidates, list) or len(candidates) > 30 or (
            not isinstance(quality, dict) or not isinstance(ranked, list)):
        raise MonthlyStageError("INVALID_MONTHLY_ACTION_BATCH")
    ranks = {r.get("ticker"): r for r in ranked if isinstance(r, dict)}
    held = {p["ticker"]: p for p in state["positions"]}
    actions, seen = [], set()
    for raw in candidates:
        if not isinstance(raw, dict):
            raise MonthlyStageError("INVALID_MONTHLY_PROPOSAL")
        ticker = symbol(raw.get("ticker"), "NSE")
        if ticker != raw.get("ticker") or ticker in seen:
            raise MonthlyStageError("DUPLICATE_MONTHLY_TICKER")
        seen.add(ticker)
        stamp(raw, "positional", source=report)
        old = held.get(ticker)
        prev = old["quantity"] if old else 0
        if old and old.get("strategy_version") != PROFILE:
            raise MonthlyStageError("LEGACY_POSITION_MUST_KEEP_PREVIOUS_POLICY")
        desired, prior = raw.get("target_shares"), raw.get("held_shares")
        delta = raw.get("change_shares")
        source_action = raw.get("action")
        expected_action = ("BUY" if prev == 0 and desired > 0 else
                           "SELL" if desired == 0 else "RESIZE")
        if source_action != expected_action:
            raise MonthlyStageError("SOURCE_ACTION_DOES_NOT_MATCH_TARGET_DELTA")
        if (type(desired) is not int or type(prior) is not int or
                type(delta) is not int or desired < 0 or prior != prev or
                delta != desired - prev or delta == 0 or
                raw.get("next_session_validation_required") is not True or
                raw.get("orders_possible") is not False or
                raw.get("entry_ready") is not False):
            raise MonthlyStageError("INVALID_MONTHLY_TARGET_SHARES")
        quality_row = quality.get(ticker)
        if delta > 0:
            rank = ranks.get(ticker)
            if (report["regime"]["state"] != "RISK-ON" or
                    not isinstance(rank, dict) or not rank.get("can_enter") or
                    not isinstance(quality_row, dict) or
                    quality_row.get("latest_date") != day.isoformat() or
                    quality_row.get("corporate_actions_verified") is not True or
                    quality_row.get("surveillance_verified") is not True or
                    quality_row.get("circuit_history_verified") is not True):
                raise MonthlyStageError("UNVERIFIED_MONTHLY_BUY_ELIGIBILITY")
            stop = Decimal(str(raw.get("stop")))
            reference = Decimal(str(raw.get("reference_close")))
            if not 0 < stop < reference or (
                    abs(stop / reference - Decimal(".8")) > Decimal(".00001")):
                raise MonthlyStageError("INVALID_MONTHLY_CATASTROPHE_REFERENCE")
        else:
            if prev < 1:
                raise MonthlyStageError("SELL_REQUIRES_EXISTING_POSITION")
            stop = None
            reference = Decimal(str(raw.get("reference_close")))
        sector = raw.get("sector")
        if not isinstance(sector, str) or len(sector) < 2:
            raise MonthlyStageError("MONTHLY_SECTOR_UNAVAILABLE")
        actions.append({
            "ticker": ticker, "side": "BUY" if delta > 0 else "SELL",
            "quantity": abs(delta), "reference_close": float(reference),
            "stop": float(stop) if stop is not None else None,
            "target": None, "source_action": raw["action"],
            "expected_held_shares": prev, "target_held_shares": desired,
            "sector": sector, "source_date": day.isoformat(),
            "strategy_version": PROFILE,
        })
        stamp(actions[-1], "positional", source=report)
    actions.sort(key=lambda row: (row["side"] != "SELL",
                                  row["ticker"]))
    return day, generated, actions
