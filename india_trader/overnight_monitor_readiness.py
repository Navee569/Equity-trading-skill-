"""F-03: risk-aware monitor readiness independent of heartbeat liveness.

This module is paper-only and never sends broker orders. A heartbeat's age
establishes liveness; a current session's ability to protect its positions
establishes readiness. Degradation must never be hidden as Docker HEALTHY.
"""
from __future__ import annotations

from datetime import time
import json
from pathlib import Path

from .market_scanner import NSE_HOLIDAYS

OPEN, CLOSE = time(9, 15), time(15, 30)
VALID_STATUSES = frozenset((
    "MONITOR_OK", "MONITOR_DEGRADED", "MARKET_CLOSED", "ACCOUNT_NOT_INITIALIZED"))


class ReadinessEvidenceError(ValueError):
    pass


def _scheduled_session_unverified(root, clock, *, currently_active):
    """An absent exchange proof must not mean 'safe market closure'.

    A validated session watcher may have observed today's expected cash
    opening but failed to verify the actual exchange-open phase. Treat its
    recorded start/end as *attention* evidence only, never trade authority.
    Also guard known normal weekday cash hours if the watcher is absent.
    """
    if currently_active:
        return False
    from .market_session_runtime import STATE, _read, _stamp
    record = _read(Path(root) / STATE)
    if record and record.get("date") == clock.date().isoformat():
        scheduled = record.get("continuous_window")
        if isinstance(scheduled, dict) and (
                scheduled.get("date") == clock.date().isoformat()):
            try:
                beginning = _stamp(scheduled["start_at"])
                ending = _stamp(scheduled["end_at"])
                if (beginning.date() == ending.date() == clock.date() and
                        beginning < ending and beginning <= clock < ending):
                    return True
            except (ValueError, TypeError, KeyError, OverflowError):
                pass
    # Calendar silence during a regular session is a monitoring risk; do not
    # mark Docker 'ready off session' solely because proof could not be read.
    return bool(clock.weekday() < 5 and
                clock.date().isoformat() not in NSE_HOLIDAYS and
                OPEN <= clock.time() < CLOSE)


def assess(root, strategy, doc, clock):
    """Interpret *verified, fresh* heartbeat evidence; no filesystem writes.

    The caller is responsible for checking the heartbeat timestamp, identity,
    age, symlink and JSON size before calling this function.
    """
    if strategy not in ("swing", "positional") or not isinstance(doc, dict):
        raise ReadinessEvidenceError("INVALID_MONITOR_READINESS_REQUEST")
    status = doc.get("status")
    if status not in VALID_STATUSES:
        raise ReadinessEvidenceError("INVALID_MONITOR_STATUS")
    alerts, pending = doc.get("alerts"), doc.get("pending_exits")
    if (not isinstance(alerts, list) or not isinstance(pending, list) or
            len(alerts) > 100 or len(pending) > 100 or
            any(not isinstance(item, dict) for item in alerts + pending)):
        raise ReadinessEvidenceError("INVALID_RISK_EVIDENCE")

    account = (Path(root) / "trader/state/overnight" / strategy / "ledger.json")
    if account.is_symlink():
        raise ReadinessEvidenceError("OVERNIGHT_LEDGER_SYMLINK")
    account_present = account.is_file()
    from .market_scanner import session as nse_session
    bounds = nse_session(clock.date(), now=clock, root=root)
    execution_active = bool(bounds and bounds[0] <= clock.time() < bounds[1])
    from .overnight_session import monitoring_window
    bounds = monitoring_window(root, clock, bounds)
    active = bool(bounds and bounds[0] <= clock.time() < bounds[1])
    expected_but_unverified = _scheduled_session_unverified(
        root, clock, currently_active=execution_active)
    # F-04: an off-session heartbeat is not proof that an EOD stop breach
    # was resolved. Inspect the isolated durable paper ledger read-only;
    # require explicit, consistent evidence rather than stale status text.
    outstanding = False
    risk_unverified = False
    if account_present:
        if account.stat().st_size > 5_000_000:
            raise ReadinessEvidenceError("OVERNIGHT_LEDGER_OVERSIZED")
        try:
            saved = json.loads(account.read_text(encoding="utf-8"))
            if (not isinstance(saved, dict) or
                    saved.get("portfolio_id") != "overnight-" + strategy or
                    saved.get("overnight_strategy") != strategy or
                    saved.get("account_kind") != "OVERNIGHT_PAPER" or
                    saved.get("mode") != "PAPER_ONLY" or
                    saved.get("orders_possible") is not False):
                raise ValueError("invalid isolated ledger identity")
            pending_exits = [order for order in saved.get("orders", ())
                             if order.get("side") == "SELL" and
                             order.get("status") in ("PENDING", "PARTIAL") and
                             order.get("id", "").startswith(
                                 "SWINGM|" if strategy == "swing" else "POSITIONALM|")]
            outstanding = bool(pending_exits)
            risk = saved.get("eod_risk_guard") or {}
            holdings = {p["ticker"] for p in saved.get("positions", ())}
            watched = ({x.get("ticker") for x in risk.get("confirmed_stops", ())} |
                       set(risk.get("missing_evidence_tickers", ())) |
                       set(risk.get("conflicting_order_tickers", ())) |
                       set(risk.get("pending_protective_tickers", ())))
            risk_unverified = bool(
                risk.get("status") in (
                    "EOD_PROTECTIVE_RISK_DETECTED", "EOD_RISK_EVIDENCE_UNAVAILABLE") and
                holdings & watched)
        except (OSError, ValueError, KeyError, TypeError, AttributeError, UnicodeError) as exc:
            raise ReadinessEvidenceError("UNVERIFIABLE_OVERNIGHT_RISK_LEDGER") from exc
    if status == "MONITOR_DEGRADED":
        readiness, reason = "DEGRADED", "MONITOR_DEGRADED"
    elif pending or outstanding:
        readiness, reason = "DEGRADED", "UNFILLED_PROTECTIVE_EXIT"
    elif risk_unverified:
        readiness, reason = "DEGRADED", "UNRESOLVED_EOD_RISK_EVIDENCE"
    elif alerts:
        readiness, reason = "DEGRADED", "PROTECTIVE_CHECK_ALERT"
    elif status == "ACCOUNT_NOT_INITIALIZED" and not account_present:
        readiness, reason = "IDLE_UNCONFIGURED", "PAPER_ACCOUNT_NOT_INITIALIZED"
    elif status == "MARKET_CLOSED" and expected_but_unverified:
        readiness, reason = "DEGRADED", "EXPECTED_NSE_SESSION_WITHOUT_LIVE_PROOF"
    elif status == "MARKET_CLOSED" and not active:
        readiness, reason = "READY_OFF_SESSION", "OUTSIDE_SUPPORTED_NSE_SESSION"
    elif status == "MONITOR_OK" and active and account_present:
        readiness, reason = "READY", "PROTECTIVE_MONITOR_CHECKS_OK"
    else:
        readiness, reason = "DEGRADED", "SESSION_OR_ACCOUNT_STATE_MISMATCH"
    return {
        "readiness": readiness,
        "readiness_reason": reason,
        "alerts_count": len(alerts),
        "pending_exits_count": len(pending),
        "session_active": bool(active),
        "expected_session_unverified": expected_but_unverified,
        "paper_only": True,
        "orders_possible": False,
    }
