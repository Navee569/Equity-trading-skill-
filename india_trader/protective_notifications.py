"""F-08: durable Web Push alerts for UNFILLED overnight protective paper exits.

Reuses the opt-in Push worker and operations database. Only reconciled,
strategy-isolated paper ledgers are evidence. Never treats an order intent,
an alert, or push-service acceptance as a broker fill.
"""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta, timezone
import hashlib
from pathlib import Path
import re

from .core import IST

STRATEGIES = ("swing", "positional")
RISK_REASONS = frozenset(("STOP_OR_TRAIL", "TARGET", "TARGET_T1"))
GUARD_STATES = frozenset((
    "EOD_PROTECTIVE_RISK_DETECTED", "EOD_RISK_EVIDENCE_UNAVAILABLE"))
TICKER_PATTERN = re.compile(r"[A-Z0-9.-]{1,24}\Z")
RESOLUTION_RETENTION = timedelta(hours=24)
MONITOR_MAX_AGE = timedelta(seconds=180)


def _utc(at):
    if not isinstance(at, datetime) or at.tzinfo is None or at.utcoffset() is None:
        raise ValueError("protective alert clock must have timezone")
    return at.astimezone(timezone.utc)


def _identity(strategy, category, label):
    return hashlib.sha256(
        (strategy + "|" + category + "|" + label).encode("utf-8")).hexdigest()


def _event(identity, stage, at, title, body, severity):
    digest = hashlib.sha256((identity + "|" + stage).encode("ascii")).hexdigest()
    return {
        "id": "protective-" + digest,
        "at": _utc(at).isoformat(), "title": title, "body": body,
        "tag": "paper-protective-" + digest[:17],
        "kind": "PROTECTIVE_RISK", "severity": severity,
        "paper_only": True, "orders_possible": False,
    }


def _safe_ticker(ticker):
    return ticker if isinstance(ticker, str) and TICKER_PATTERN.fullmatch(ticker) else None


def _collect_source(root, strategy, now):
    """Return (validated, active risks, order index) without mutating the ledger.

    False validation means an old risk must NEVER be marked as recovered.
    """
    from .overnight_paper import _load, _path, OvernightError
    from .paper_accounting import AccountingError
    path = _path(root, strategy)
    if not path.is_file() or path.is_symlink():
        return False, {}, {}, False
    try:
        state = _load(path, strategy)  # validates account isolation + accounting
    except (OvernightError, AccountingError, OSError, ValueError,
            TypeError, KeyError, AttributeError):
        return False, {}, {}, False

    orders = {o["id"]: o for o in state["orders"]}
    risks = {}
    prefix = "SWINGM|" if strategy == "swing" else "POSITIONALM|"
    for order in state["orders"]:
        if (order.get("side") != "SELL" or
                order.get("status") not in ("PENDING", "PARTIAL") or
                not isinstance(order.get("id"), str) or
                not order["id"].startswith(prefix) or
                order.get("source_strategy") != strategy or
                order.get("reason") not in RISK_REASONS):
            continue
        ticker = _safe_ticker(order.get("ticker"))
        remaining = order.get("quantity", 0) - order.get("filled_quantity", 0)
        if not ticker or type(remaining) is not int or remaining <= 0:
            continue
        key = _identity(strategy, "ORDER", order["id"])
        risks[key] = ("ORDER", ticker, order["reason"], order["id"], remaining)

    guard = state.get("eod_risk_guard") or {}
    if isinstance(guard, dict) and guard.get("status") in GUARD_STATES:
        # A malformed protective guard is not "clear": retain existing
        # operator risks and escalate the unverifiable evidence instead.
        fields = ("confirmed_stops", "missing_evidence_tickers",
                  "conflicting_order_tickers", "pending_protective_tickers")
        if any(not isinstance(guard.get(field, ()), (list, tuple))
               for field in fields):
            return False, {}, {}, False
        holdings = {_safe_ticker(p.get("ticker")) for p in state["positions"]}
        affected = set()
        for item in guard.get("confirmed_stops", ()):
            if isinstance(item, dict):
                affected.add(_safe_ticker(item.get("ticker")))
        for field in fields[1:]:
            affected.update(_safe_ticker(x) for x in guard.get(field, ())
                            if isinstance(x, str))
        for ticker in sorted((affected & holdings) - {None}):
            # Do not double-page an issue if its protective SELL is already
            # visible as a pending order. The EOD guard remains a distinct
            # durable risk when no executable order has been submitted.
            if any(item[1] == ticker and item[0] == "ORDER" for item in risks.values()):
                continue
            key = _identity(strategy, "EOD", ticker)
            risks[key] = ("EOD", ticker, guard["status"], ticker, 0)

    # A fresh monitor warning must reach the operator even when no SELL can
    # be staged (for example, a stop cannot be assessed after data loss).
    status_path = Path(root) / "trader/state" / (strategy + "-protection-status.json")
    status_fresh = False
    if status_path.is_file() and not status_path.is_symlink():
        try:
            import json
            if status_path.stat().st_size <= 65_536:
                doc = json.loads(status_path.read_text(encoding="utf-8"))
                stamp = datetime.fromisoformat(doc["at"])
                status_fresh = (doc.get("paper_only") is True and
                    doc.get("orders_possible") is False and
                    doc.get("strategy") == strategy and
                    doc.get("portfolio_id") == "overnight-" + strategy and
                    stamp.tzinfo is not None and
                    timedelta(0) <= now - stamp.astimezone(timezone.utc) <= MONITOR_MAX_AGE)
                if status_fresh and not isinstance(doc.get("alerts"), list):
                    status_fresh = False
                if status_fresh:
                    held = {_safe_ticker(p.get("ticker")) for p in state["positions"]}
                    for alert in doc["alerts"]:
                        if not isinstance(alert, dict):
                            continue
                        ticker = _safe_ticker(alert.get("ticker"))
                        reason = alert.get("status")
                        if (ticker not in held or not isinstance(reason, str) or
                                reason not in ("DATA_UNAVAILABLE",
                                    "TRIGGER_JOURNAL_UNAVAILABLE",
                                    "PREVIOUS_MARK_UNVERIFIED",
                                    "QUOTE_OUT_OF_ORDER",
                                    "QUOTE_BEFORE_POSITION_ENTRY",
                                    "TRAILING_PEAK_UNAVAILABLE")):
                            continue
                        if any(x[0] == "ORDER" and x[1] == ticker
                               for x in risks.values()):
                            continue
                        key = _identity(strategy, "MONITOR", ticker + "|" + reason)
                        risks[key] = ("MONITOR", ticker, reason, reason, 0)
        except (OSError, ValueError, TypeError, KeyError, UnicodeError):
            status_fresh = False
    return True, risks, orders, status_fresh


def _stage(first, now):
    age = max(0, (now - first).total_seconds())
    if age < 120:
        return 0
    if age < 600:
        return 1
    if age < 3600:
        return 2
    return 3 + int((age - 3600) // 3600)


def collect_protective_events(root, now=None):
    """Persist risk episodes and return deduplicable push events.

    The only automatic resolution for a SELL requires a reconciled ledger
    with that exact paper order marked FILLED. Cancellations and missing
    records are attention alerts, NEVER a claimed fill.
    """
    now = _utc(now or datetime.now(IST))
    root = Path(root)
    evidence = {s: _collect_source(root, s, now) for s in STRATEGIES}
    from .deployment import connect
    from .orchestrator import _begin_write
    events = []
    with closing(connect(root)) as db:
        _begin_write(db)
        try:
            rows = db.execute(
                "SELECT identity,strategy,ticker,category,reason,order_id,"
                "first_seen_at,last_seen_at,state,resolved_at "
                "FROM protective_alert_state").fetchall()
            prior = {row[0]: row for row in rows}
            active_keys = set()
            for strategy, (verified, active, _, _) in evidence.items():
                if not verified:
                    continue
                for identity, (category, ticker, reason, order_id, remaining) in active.items():
                    active_keys.add(identity)
                    if identity not in prior:
                        db.execute(
                            "INSERT INTO protective_alert_state "
                            "(identity,strategy,ticker,category,reason,order_id,"
                            "first_seen_at,last_seen_at,state,resolved_at) "
                            "VALUES (?,?,?,?,?,?,?,?,?,NULL)",
                            (identity, strategy, ticker, category, reason, order_id,
                             now.isoformat(), now.isoformat(), "OPEN"))
                    else:
                        db.execute(
                            "UPDATE protective_alert_state SET last_seen_at=?,state='OPEN',"
                            "resolved_at=NULL WHERE identity=?",
                            (now.isoformat(), identity))

            # Only a reconciled ledger can close an alert. Missing/corrupt
            # ledger or an absent order record MUST NOT be interpreted as fill.
            for identity, strategy, ticker, category, reason, order_id, first, last, state, resolved in rows:
                if state != "OPEN" or identity in active_keys:
                    continue
                verified, _, orders, monitor_fresh = evidence[strategy]
                if not verified or category == "MONITOR" and not monitor_fresh:
                    continue
                if category == "ORDER":
                    order = orders.get(order_id)
                    if not order or order.get("status") != "FILLED" or (
                            order.get("filled_quantity") != order.get("quantity")):
                        continue
                    final = "FILLED"
                else:
                    final = "CLEARED"
                db.execute(
                    "UPDATE protective_alert_state SET state=?,resolved_at=? "
                    "WHERE identity=? AND state='OPEN'",
                    (final, now.isoformat(), identity))

            current = db.execute(
                "SELECT identity,strategy,ticker,category,reason,order_id,"
                "first_seen_at,last_seen_at,state,resolved_at "
                "FROM protective_alert_state").fetchall()
            for identity, strategy, ticker, category, reason, order_id, first, last, state, resolved in current:
                if state == "OPEN":
                    first_seen = datetime.fromisoformat(first)
                    level = _stage(first_seen, now)
                    verified, active, orders, _ = evidence[strategy]
                    risk = active.get(identity)
                    remaining = risk[4] if risk else None
                    if not verified:
                        detail = "Ledger evidence unavailable; exit cannot be verified."
                    elif category == "ORDER" and not risk:
                        status = (orders.get(order_id) or {}).get("status", "MISSING")
                        detail = ("Protective order is no longer pending; status " +
                                  str(status) + ". Verify manually; no fill confirmed.")
                    elif category == "ORDER":
                        detail = (str(remaining) + " shares remain unfilled; paper SELL "
                                  "intent only. Missing depth/data must not be treated as a fill.")
                    elif category == "EOD":
                        detail = "Unresolved end-of-day protective risk; review pending safeguards."
                    else:
                        detail = "Protective monitor cannot verify this position's exit risk."
                    severity = "WARNING" if level == 0 else "HIGH" if level == 1 else "CRITICAL"
                    phase = ("OPEN" if level == 0 else
                             "ESCALATED" if level == 1 else
                             "URGENT" if level == 2 else f"REMINDER_{level}")
                    # Unknown/cancelled/invalid protection cannot silently
                    # reuse an already-delivered normal pending notification.
                    # It gets a distinct immediate CRITICAL attention event.
                    abnormal = (("EVIDENCE_UNAVAILABLE" if not verified else
                                 "ORDER_" + str((orders.get(order_id) or {}).get(
                                     "status", "MISSING")))
                                if category == "ORDER" and not risk else
                                "EVIDENCE_UNAVAILABLE" if not verified else None)
                    if abnormal:
                        phase += "|" + abnormal
                        severity = "CRITICAL"
                    title = (("URGENT: " if severity == "CRITICAL" else
                              "Escalation: " if level == 1 else "") +
                             strategy.upper() + " protective PAPER risk — " + ticker)
                    event = _event(identity, phase, now, title,
                                   reason + ": " + detail, severity)
                    events.append(event)
                elif state in ("FILLED", "CLEARED") and resolved:
                    when = datetime.fromisoformat(resolved)
                    if timedelta(0) <= now - when <= RESOLUTION_RETENTION:
                        if state == "FILLED":
                            title = strategy.upper() + " protective paper SELL filled"
                            body = (ticker + " protective SELL was marked FILLED in a "
                                    "reconciled paper ledger. This is a simulated fill, "
                                    "not real execution; remaining holdings may exist.")
                        else:
                            title = strategy.upper() + " protective warning cleared"
                            body = (ticker + " protective evidence no longer flags this "
                                    "issue in the reconciled paper ledger. No SELL fill "
                                    "is implied.")
                        events.append(_event(identity, "RECOVERY", when, title,
                                             body, "RECOVERY"))
            cutoff = (now - timedelta(days=30)).isoformat()
            db.execute(
                "DELETE FROM protective_alert_state WHERE resolved_at IS NOT NULL "
                "AND resolved_at < ?", (cutoff,))
            db.commit()
        except Exception:
            db.rollback()
            raise
    # Prioritize unresolved stops over ordinary activity in the shared
    # 10-attempt-per-poll push sender; no sensitive quote or token is included.
    events.sort(key=lambda x: (
        0 if x["severity"] == "CRITICAL" else
        1 if x["severity"] == "HIGH" else
        2 if x["severity"] == "WARNING" else 3, x["at"], x["id"]))
    return events[:100]
