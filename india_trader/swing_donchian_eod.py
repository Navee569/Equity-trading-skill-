"""Stage 3 independently evaluated completed-EOD swing exits and drawdown gate.

Existing Clenow swing holdings remain under their frozen live 8% / T1/T2
policy. Donchian holdings use daily completed closes, with a *separate*
live 2.5R catastrophe threshold handled by the existing market monitor.
"""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal, ROUND_FLOOR

from .positional_momentum import _bars
from .swing_donchian import _atr14, PROFILE


class DonchianEODError(ValueError):
    pass


def evaluate(position, rows, as_of, *, member=True, surveillance=None):
    if position.get("strategy_version") != PROFILE:
        return None
    frame = _bars(rows, as_of, minimum=260)
    open_at = datetime.fromisoformat(position["opened_at"])
    if open_at.tzinfo is None or open_at.utcoffset() is None:
        raise DonchianEODError("SWING_ENTRY_TIMESTAMP_UNVERIFIED")
    entry_day = open_at.date()
    if as_of < entry_day:
        raise DonchianEODError("SWING_DAILY_HISTORY_PREDATES_ENTRY")
    after = [r for r in frame if r["date"] >= entry_day]
    if not after:
        raise DonchianEODError("NO_COMPLETED_HOLDING_SESSIONS")
    entry = Decimal(str(position["initial_fill_inr"]))
    frozen_atr = Decimal(str(position["initial_atr14"]))
    if entry <= 0 or frozen_atr <= 0:
        raise DonchianEODError("SWING_INITIAL_FILL_AND_ATR_REQUIRED")
    close = Decimal(str(frame[-1]["close"]))
    last_highest = position.get("highest_completed_close_inr")
    observed_peak = max(Decimal(str(r["close"])) for r in after)
    # The entry print is NOT a completed close. In the first holding
    # session use the actual EOD close, not the simulated intraday fill.
    peak = max(observed_peak, Decimal(str(last_highest))
               if last_highest is not None else observed_peak)
    atr = Decimal(str(_atr14(frame)))
    stop = max(
        Decimal(str(position["initial_stop_inr"])),
        Decimal(str(position.get("trailing_stop_inr", position["initial_stop_inr"]))),
        peak - Decimal("2.5") * atr)
    low10 = min(Decimal(str(r["low"])) for r in frame[-11:-1])
    holding_sessions = len(after)
    reason = None
    if not member:
        reason = "EOD_SWING_MEMBERSHIP_EXIT"
    elif surveillance and (
            surveillance.get("asm_stage", 0) >= 2 or
            surveillance.get("gsm_stage", 0) > 0 or
            surveillance.get("t2t") is True):
        reason = "EOD_SWING_SURVEILLANCE_EXIT"
    elif close <= stop:
        reason = "EOD_SWING_ATR_TRAIL_EXIT"
    elif close < low10:
        reason = "EOD_SWING_10DAY_LOW_EXIT"
    elif holding_sessions >= 15 and close < entry * Decimal("1.01"):
        reason = "EOD_SWING_TIME_15_EXIT"
    return {
        "ticker": position["ticker"], "as_of": as_of.isoformat(),
        "reason": reason, "quantity": position["quantity"] if reason else 0,
        "verified_close": float(close), "atr14": float(atr),
        "prior_ten_day_low": float(low10),
        "trailing_stop": float(max(Decimal("0.01"), stop)),
        "highest_completed_close": float(peak),
        "holding_sessions": holding_sessions,
        "catastrophe_stop": position.get("catastrophe_stop_inr"),
        "normal_stop_is_not_gap_loss_cap": True,
        "paper_only": True,
    }


def entry_drawdown_audit(state, daily_marks, as_of):
    """Verify all holdings, then update a versioned equity high-water gate.

    A flat all-cash account cannot auto-unpause: only explicit reviewed
    operator reset releases the -12% drawdown latch.
    """
    if not isinstance(daily_marks, dict):
        raise DonchianEODError("SWING_EQUITY_DAILY_MARKS_REQUIRED")
    equity = Decimal(str(state["cash_inr"]))
    if not equity.is_finite() or equity < 0:
        raise DonchianEODError("SWING_CASH_UNVERIFIED")
    for pos in state["positions"]:
        observed = daily_marks.get(pos["ticker"])
        if not isinstance(observed, (float, int, Decimal)):
            raise DonchianEODError("UNVERIFIED_DAILY_MARK_BLOCKS_DRAWDOWN_AUDIT")
        mark = Decimal(str(observed))
        if not mark.is_finite() or mark <= 0:
            raise DonchianEODError("INVALID_MARK_FOR_EQUITY_DRAWDOWN")
        equity += mark * pos["quantity"]
    high = state.get("swing_equity_hwm_inr")
    high = max(Decimal(str(high)) if high is not None else equity, equity)
    if high <= 0:
        raise DonchianEODError("INVALID_SWING_EQUITY_HIGH_WATER")
    loss = (high - equity) / high
    paused = bool(state.get("swing_drawdown_paused", False) or
                  loss >= Decimal(".12"))
    return {
        "as_of": as_of.isoformat(),
        "equity_inr": float(equity),
        "high_water_inr": float(high),
        "drawdown_pct": float(loss * 100),
        "paused": paused, "pause_trigger_pct": -12,
        "resume_rule": "EXPLICIT_OPERATOR_REVIEW_RESET",
        "paper_only": True,
    }


def apply_audit(state, doc):
    """Update only the new profile's drawdown ledger fields."""
    if state.get("active_strategy_version") != PROFILE:
        return
    state["swing_equity_hwm_inr"] = doc["high_water_inr"]
    state["swing_drawdown_last_as_of"] = doc["as_of"]
    state["swing_drawdown_paused"] = doc["paused"]
    state["swing_drawdown_audit"] = doc


def daily_actions(state, manager, as_of, now, root):
    """Independent each-stock verified closes; no index required for exits."""
    from .nifty500_universe import current_nifty500_master
    from .positional_eligibility import load as load_eligibility
    candidates = [p for p in state["positions"]
                  if p.get("strategy_version") == PROFILE]
    reports, missing, marks = [], [], {}
    try:
        members = current_nifty500_master(root, now=now)
    except (ValueError, OSError, TypeError):
        members = None
    try:
        audits = (load_eligibility(root, as_of, members, now=now)
                  if members is not None else {})
    except (ValueError, TypeError, KeyError, OSError):
        audits = {}
    for pos in state["positions"]:
        ticker = pos["ticker"]
        try:
            doc = manager.fetch_daily_history(ticker, as_of)
            if doc.get("provider") not in ("UPSTOX", "FYERS", "NSE"):
                raise DonchianEODError("EOD_SWING_STOCK_SOURCE_NOT_VERIFIED")
            if pos in candidates:
                from .swing_corporate_adjust import adjusted_daily_history
                # Only the new Donchian version receives its exact recorded
                # pre-ex-date factor history. Legacy raw daily bars are never
                # rewritten, nor are new-profile exits retroactively filled.
                from .positional_evidence_recovery import normalized_history
                proof = audits.get(ticker, {})
                valuation_bars = (normalized_history(ticker, doc['bars'], as_of, proof)
                    if '_verified_adjusted_history' in proof else
                    adjusted_daily_history(doc['bars'], pos))
            else:
                valuation_bars = doc["bars"]
            frame = _bars(
                valuation_bars, as_of,
                minimum=260 if pos in candidates else 1)
            marks[ticker] = frame[-1]["close"]
            if pos in candidates:
                audit = audits.get(ticker)
                result = evaluate(
                    pos, valuation_bars, as_of,
                    member=True if members is None else ticker in members,
                    surveillance=audit)
                reports.append(result)
        except (ValueError, OSError, TypeError, KeyError, IndexError):
            missing.append(ticker)
    return {"as_of": as_of.isoformat(), "reports": reports,
            "missing": sorted(set(missing)), "daily_marks": marks,
            "membership_unavailable": members is None,
            "eligibility_missing": sorted(
                p["ticker"] for p in candidates
                if members is not None and p["ticker"] in members and
                p["ticker"] not in audits),
            "paper_only": True}


def queue_exit(state, broker, position, verdict, now):
    """Idempotent future-session paper SELL; no retroactive EOD fill."""
    if position.get("strategy_version") != PROFILE or not verdict.get("reason"):
        raise DonchianEODError("SWING_NOT_AN_APPROVED_DAILY_EXIT")
    reason = verdict["reason"]
    ticker = position["ticker"]
    pending = broker.pending(ticker, "SELL")
    if pending:
        existing = pending[0]
        if existing.get("reason") in (
                "SWING_CATASTROPHE", "EOD_SWING_ATR_TRAIL_EXIT",
                "EOD_SWING_10DAY_LOW_EXIT", "EOD_SWING_TIME_15_EXIT",
                "EOD_SWING_MEMBERSHIP_EXIT", "EOD_SWING_SURVEILLANCE_EXIT"):
            return existing
        raise DonchianEODError("UNRELATED_OUTSTANDING_SWING_EXIT_ORDER")
    oid = ("SWINGM|" + position["signal_id"] + "|" + reason + "|" +
           position["opened_at"])
    old = next((r for r in state["orders"] if r["id"] == oid), None)
    if old is not None:
        raise DonchianEODError("REPLAYED_EOD_EXIT_REQUIRES_OPERATOR_REVIEW")
    order = broker.submit({
        "id": oid, "ticker": ticker, "instrument_id": position["instrument_id"],
        "signal_id": position["signal_id"], "side": "SELL",
        "quantity": position["quantity"], "reserved_inr": 0.0,
        "source_strategy": "swing", "reason": reason,
        "risk_fingerprint": oid,
        "trigger_evidence_kind": "COMPLETED_EOD_ONLY",
        "trigger_evidence_at": verdict["as_of"],
        "execution_model": "MARKET_HOURS_PAPER_DEPTH",
    }, now)
    broker.invalidate_overnight_entry(
        ticker, position["signal_id"], now, order)
    return order


def inspect_and_queue(root, state, broker, manager, as_of, now):
    """Caller holds the paper ledger lock; persist immediately afterwards.

    Verify each Donchian holding independently, stage confirmed full SELLs
    before any other stock's source failure, and update completed-EOD equity
    evidence only when *every* open position has a verified daily mark.
    This is safe to replay across restarts because existing orders are reused.
    """
    verified = daily_actions(state, manager, as_of, now, root)
    results = {
        "as_of": as_of.isoformat(),
        "confirmed": [], "queued_ids": [], "blocked": [],
        "missing_daily_tickers": verified["missing"],
        "eligibility_missing_tickers": verified["eligibility_missing"],
        "membership_unavailable": verified["membership_unavailable"],
        "drawdown_audit_blocked": False,
        "paper_only": True,
    }
    for report in verified["reports"]:
        holding = broker.position(report["ticker"])
        if holding is None or holding.get("strategy_version") != PROFILE:
            results["blocked"].append({
                "ticker": report["ticker"], "reason": "HOLDING_CHANGED"})
            continue
        holding["trailing_stop_inr"] = report["trailing_stop"]
        holding["highest_completed_close_inr"] = report["highest_completed_close"]
        holding["holding_sessions"] = report["holding_sessions"]
        holding["last_swing_daily_valuation"] = {
            "as_of": as_of.isoformat(), "close": report["verified_close"],
            "atr14": report["atr14"], "prior_ten_day_low":
            report["prior_ten_day_low"],
            "trailing_stop": report["trailing_stop"],
            "paper_only": True}
        if not report["reason"]:
            continue
        try:
            order = queue_exit(state, broker, holding, report, now)
            results["confirmed"].append({
                "ticker": report["ticker"], "reason": report["reason"],
                "quantity": holding["quantity"],
                "source_date": as_of.isoformat(),
                "evidence_kind": "COMPLETED_EOD_ONLY",
            })
            results["queued_ids"].append(order["id"])
        except (DonchianEODError, TypeError, ValueError, KeyError) as exc:
            results["blocked"].append({
                "ticker": report["ticker"], "reason": type(exc).__name__})
    try:
        if len(verified["daily_marks"]) != len(state["positions"]):
            raise DonchianEODError("FULL_HOLDINGS_MARK_SET_REQUIRED")
        audit = entry_drawdown_audit(state, verified["daily_marks"], as_of)
        apply_audit(state, audit)
        results["drawdown"] = audit
        from .core import IST
        for ticker, close in verified["daily_marks"].items():
            state["last_marks"][ticker] = {
                "price_inr": float(close),
                "provider": "VERIFIED_STOCK_HISTORY",
                "as_of": as_of.isoformat(),
                "at": datetime.combine(as_of, __import__(
                    "datetime").time(15, 30), IST).isoformat(),
                "mark_kind": "COMPLETED_EOD_BROKER_DAILY"}
    except (DonchianEODError, ValueError, TypeError, KeyError):
        # Missing data cannot be a green approval for tomorrow's new BUY.
        results["drawdown_audit_blocked"] = True
        state["swing_drawdown_last_as_of"] = None
    state["swing_donchian_eod_audit"] = results
    return results
