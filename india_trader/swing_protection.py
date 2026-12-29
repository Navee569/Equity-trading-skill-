"""Swing market-hours protective paper monitor.

Independent of Swing EOD screening, AI reviews, and scheduled next-close settlement.
Never places broker orders. It uses the existing isolated ledger, paper broker,
market-data manager, delivery cost schedule and atomic reconciliation.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager, ExitStack
import traceback
from datetime import datetime, time, timedelta
import json
import math
import os
from pathlib import Path
import sys
import time as clock_time
from uuid import uuid4

from .auto_paper_broker import LocalPaperBroker, dec, money
from .core import IST
from .market_data_manager import MarketDataManager, FeedUnavailable
from .market_scanner import trading_day, session as nse_session
from .overnight_paper import (_path, _load, _broker_settings, _clock,
                               _stamp, _num, OvernightError)
from .paper_lifecycle import _save, _state_lock, LifecycleError
from .paper_accounting import reconcile
from .protection_latency import append_rows, provider_failover

MAX_QUOTE_AGE = 30
TRAILING_PCT = 8  # Reuse existing monitor_eod() default. Not a strategy change.
OPEN, CLOSE = time(9, 15), time(15, 30)



@contextmanager
def _protection_lock(path):
    """Retry only lock acquisition, never replay an entered ledger transaction."""
    deadline = clock_time.monotonic() + 1.0
    with ExitStack() as stack:
        while True:
            try:
                stack.enter_context(_state_lock(path))
                break
            except LifecycleError as exc:
                if (str(exc) != "another paper lifecycle cycle holds the state lock"
                        or clock_time.monotonic() >= deadline):
                    raise
                clock_time.sleep(min(0.05, max(0, deadline-clock_time.monotonic())))
        yield


def _failure_details(exc):
    # Stack locations contain no arguments, local values, provider payloads
    # or exception messages that might contain private credentials.
    frames = traceback.extract_tb(exc.__traceback__)[-5:]
    locations = [{"module": Path(f.filename).name,
                  "function": f.name, "line": f.lineno} for f in frames]
    if isinstance(exc, LifecycleError) and str(exc) == "another paper lifecycle cycle holds the state lock":
        reason = "LEDGER_LOCK_BUSY"
    elif any(f["module"] == "paper_accounting.py" for f in locations):
        reason = "LEDGER_ACCOUNTING_VALIDATION_FAILED"
    elif isinstance(exc, OSError):
        reason = "STATE_OR_SOURCE_IO_FAILED"
    else:
        reason = "MONITOR_OPERATION_FAILED"
    return {"reason": reason, "error_category": type(exc).__name__,
            "locations": locations, "errno": getattr(exc, "errno", None)}


def _record_failure(root, strategy, exc, *, consecutive, started):
    details = _failure_details(exc)
    at = datetime.now(IST)
    doc = {"status": "MONITOR_DEGRADED", "strategy": strategy,
           "portfolio_id": "overnight-"+strategy, "at": at.isoformat(),
           "paper_only": True, "orders_possible": False,
           "monitor_checks_completed": False, "positions_seen": None,
           "fills": [], "pending_exits": [], "entry_events": [],
           "alerts": [{"ticker": "ALL", "status": details["reason"]}],
           "failure": details, "consecutive_failures": consecutive,
           "cycle_duration_ms": round((clock_time.monotonic()-started)*1000, 2)}
    try:
        prior = _status_path(root, strategy)
        if prior.is_file() and not prior.is_symlink() and prior.stat().st_size <= 65536:
            previous = json.loads(prior.read_bytes())
            for key in ("last_exit_trigger_at", "last_exit_fill_at",
                        "last_exit_source_quote_at"):
                value = previous.get(key)
                if isinstance(value, str):
                    doc[key] = value
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    try:
        _persist_health(root, doc)
        doc["failure_heartbeat"] = "RECORDED"
    except (OSError, ValueError, TypeError):
        doc["failure_heartbeat"] = "UNAVAILABLE"
    try:
        folder = Path(root)/"trader/state/monitor-failures"/strategy
        path = folder/(at.date().isoformat()+".jsonl")
        if any(p.is_symlink() for p in (path, *path.parents)):
            raise ValueError("UNSAFE_DIAGNOSTIC_PATH")
        folder.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.stat().st_size >= 10_000_000:
            raise ValueError("DAILY_DIAGNOSTIC_LIMIT")
        with path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(doc, allow_nan=False)+"\n")
        doc["failure_history"] = "RECORDED"
    except (OSError, ValueError, TypeError):
        doc["failure_history"] = "UNAVAILABLE"
    return doc


def _status_path(root, strategy="swing"):
    if strategy not in ("swing", "positional"):
        raise OvernightError("UNKNOWN_OVERNIGHT_PROTECTION_STRATEGY")
    return Path(root) / "trader/state" / (strategy + "-protection-status.json")


def _latch_recorded_crossing_without_quote(path, root, state, broker,
                                           position, checked, result, strategy):
    """Latch a recorded crossing when the next REST/stream quote is unavailable.

    This does not use a historical quote for any paper execution. The
    protective SELL remains PENDING until the regular fill path obtains
    fresh orderbook and completed-bar evidence in a later cycle.
    """
    from .overnight_trigger_journal import pending_crossings, JournalError
    ticker = position["ticker"]
    events = pending_crossings(root / "trader/state", strategy, position, checked)
    t1_left = max(0, position.get("t1_plan_quantity", 0) -
                  position.get("t1_filled_quantity", 0))
    from .strategy_contracts import CANDIDATES
    donchian = (strategy == "swing" and
                position.get("strategy_version") == CANDIDATES["swing"])
    priorities = ("SWING_CATASTROPHE", "STOP_OR_TRAIL", "TARGET", "TARGET_T1")
    eligible = [e for e in events if (
        e.get("reason") == "SWING_CATASTROPHE" if donchian else
        e.get("reason") == "STOP_OR_TRAIL" or
        strategy == "swing" and (e.get("reason") == "TARGET" or
        e.get("reason") == "TARGET_T1" and t1_left > 0))]
    if not eligible:
        return False
    crossed = min(eligible, key=lambda e: priorities.index(e["reason"]))
    reason = crossed["reason"]
    pending = broker.pending(ticker, "SELL")
    prior = pending[0] if pending else None
    if prior and (reason == "STOP_OR_TRAIL" and
                  prior.get("reason") in ("TARGET", "TARGET_T1") or
                  reason == "TARGET" and prior.get("reason") == "TARGET_T1"):
        broker.cancel(prior, checked, "HIGHER_PRIORITY_JOURNALED_CROSSING")
        prior = None
    if prior is not None:
        result["pending_exits"].append({"ticker": ticker,
            "order_id": prior["id"],
            "remaining": prior["quantity"] - prior["filled_quantity"],
            "status": "JOURNALED_TRIGGER_AWAITING_FRESH_EXECUTABLE_DATA"})
        return True  # a saved protective SELL is already awaiting evidence
    identifier = (("SWINGM|" if strategy == "swing" else "POSITIONALM|") +
                  position["signal_id"] + "|" + reason + "|" + position["opened_at"])
    if any(o["id"] == identifier for o in state["orders"]):
        result["alerts"].append({"ticker": ticker,
                                  "status": "PREVIOUS_JOURNAL_EXIT_INTENT_REQUIRES_REVIEW"})
        return True
    order = broker.submit({
        "id": identifier, "ticker": ticker, "side": "SELL",
        "signal_id": position["signal_id"], "source_strategy": strategy,
        "instrument_id": position["instrument_id"],
        "quantity": t1_left if reason == "TARGET_T1" else position["quantity"],
        "reserved_inr": 0.0, "reason": reason,
        "risk_fingerprint": identifier,
        "execution_model": "MARKET_HOURS_PAPER_DEPTH",
        "crossing_id": crossed["id"],
        "crossing_quote_at": crossed["source_quote_at"]}, checked)
    if reason in ("STOP_OR_TRAIL", "TARGET", "SWING_CATASTROPHE"):
        broker.invalidate_overnight_entry(
            ticker, position["signal_id"], checked, order)
    result.setdefault("trigger_events", []).append({
        "id": crossed["id"], "ticker": ticker,
        "reason": reason, "source_quote_at": crossed["source_quote_at"],
        "execution_quote_reused": False, "latched_without_current_quote": True})
    result["last_exit_trigger_at"] = checked.isoformat()
    result["last_exit_source_quote_at"] = crossed["source_quote_at"]
    result["pending_exits"].append({
        "ticker": ticker, "order_id": order["id"], "remaining": order["quantity"],
        "status": "JOURNALED_TRIGGER_AWAITING_FRESH_EXECUTABLE_DATA"})
    _save(path, state)
    return True



def _observe_book_stop(path, root, state, broker, position, manager,
                       observed, result, strategy, *, real_time=False,
                       trailing_pct=TRAILING_PCT):
    """Latch an actual bid breach, without a peak update, mark or ANY fill."""
    fetch = getattr(manager, "fetch_protective_book", None)
    if not callable(fetch):
        return False
    from .quote_observation import protective_book
    from .overnight_session import monitoring_window
    from .strategy_contracts import CANDIDATES
    # Gemini positional remains an EOD-only strategy; no new live stop rule.
    if strategy == "positional" and position.get("strategy_version") == CANDIDATES["positional"]:
        return False
    manager.now = None if real_time else observed
    raw = fetch(position["ticker"], max_age_seconds=MAX_QUOTE_AGE)
    checked = datetime.now(IST) if real_time else observed
    bounds = monitoring_window(root, checked,
        nse_session(checked.date(), now=checked, root=root))
    book = protective_book(raw, position["ticker"], checked, bounds, MAX_QUOTE_AGE)
    at = _stamp(book["book_at"])
    if at < _stamp(position["opened_at"]):
        raise OvernightError("BOOK_OBSERVATION_BEFORE_POSITION")
    prior_mark = state["last_marks"].get(position["ticker"], {})
    if prior_mark.get("mark_kind") == "LIVE_INTRADAY_BROKER" and at < _stamp(prior_mark["at"]):
        raise OvernightError("BOOK_OBSERVATION_OUT_OF_ORDER")
    ticker = position["ticker"]
    result.setdefault("book_observations", []).append({
        "ticker": ticker, "book_at": book["book_at"], "trade_at": book["time"],
        "bid": book["bid"], "ask": book["ask"],
        "book_age_seconds": book["book_age_seconds"],
        "trade_age_seconds": book["trade_age_seconds"],
        "execution_authorized": False,
        "observation_audit_status": (raw.get("observation_audit_status")
            if raw.get("observation_audit_status") in ("RECORDED", "DISABLED", "UNAVAILABLE")
            else "NOT_REPORTED")})
    donchian = strategy == "swing" and position.get("strategy_version") == CANDIDATES["swing"]
    threshold = (_num(position["catastrophe_stop_inr"], "catastrophe_stop") if donchian else
                 max(_num(position["stop_inr"], "stop"),
                     _num(position.get("trailing_stop_inr", position["stop_inr"]), "trail")))
    from .strategy_contracts import PARTICIPATION
    if not donchian and position.get("strategy_version") != PARTICIPATION:
        # A known, post-entry historical trade peak may still own a higher
        # trail. Recover it at the book's time, never from its stale LTP.
        from .overnight_trigger_journal import persisted_high_water, JournalError
        try:
            high = dec(persisted_high_water(root / "trader/state", strategy, position, at))
            threshold = max(threshold, money(high * (1-dec(trailing_pct)/100)))
        except (JournalError, ValueError, TypeError, KeyError, OSError):
            result["alerts"].append({"ticker": ticker, "status": "TRAILING_PEAK_UNAVAILABLE"})
    if dec(book["bid"]) > threshold:
        return False
    reason = "SWING_CATASTROPHE" if donchian else "STOP_OR_TRAIL"
    pending = broker.pending(ticker, "SELL")
    order = pending[0] if pending else None
    if order and order.get("strategy_version") != position.get("strategy_version"):
        result["alerts"].append({"ticker": ticker, "status": "CROSS_VERSION_EXIT_REQUIRES_REVIEW"})
        return False
    if order and reason == "STOP_OR_TRAIL" and order.get("reason") in ("TARGET", "TARGET_T1"):
        broker.cancel(order, checked, "HIGHER_PRIORITY_BOOK_OBSERVED_STOP")
        order = None
    if order is None:
        identifier = (("SWINGM|" if strategy == "swing" else "POSITIONALM|") +
            position["signal_id"] + "|" + reason + "|" + position["opened_at"])
        if any(o["id"] == identifier for o in state["orders"]):
            result["alerts"].append({"ticker": ticker,
                                    "status": "PREVIOUS_EXIT_INTENT_REQUIRES_REVIEW"})
            return False
        order = broker.submit({
            "id": identifier, "ticker": ticker, "instrument_id": position["instrument_id"],
            "signal_id": position["signal_id"], "side": "SELL", "quantity": position["quantity"],
            "reserved_inr": 0.0, "source_strategy": strategy, "reason": reason,
            "risk_fingerprint": identifier, "execution_model": "MARKET_HOURS_PAPER_DEPTH",
            "trigger_evidence_kind": "BROKER_BOOK_OBSERVATION_ONLY",
            "trigger_evidence_at": book["book_at"], "trigger_trade_at": book["time"],
            "trigger_book_provider": "UPSTOX", "trigger_bid_inr": book["bid"],
            "trigger_ask_inr": book["ask"], "trigger_stop_inr": float(threshold),
        }, checked)
    broker.invalidate_overnight_entry(ticker, position["signal_id"], checked, order)
    result["last_exit_trigger_at"] = order["submitted_at"]
    result["last_exit_source_quote_at"] = book["book_at"]
    result["pending_exits"].append({"ticker": ticker, "order_id": order["id"],
        "remaining": order["quantity"] - order["filled_quantity"],
        "status": "BOOK_OBSERVED_STOP_AWAITING_FRESH_EXECUTABLE_TRADE"})
    _save(path, state)
    return True


def _data_failure_details(exc):
    """Expose only known provider/gate codes and bounded quote timing."""
    from .failure_diagnostics import exception_details, encode
    result = {"error_category": type(exc).__name__,
              "failure": json.loads(encode({"failure": exception_details(
                  exc, "QUOTE_VALIDATION")}))["failure"]}
    allowed = {
        "AUTH", "RATE_LIMIT", "OUTAGE", "HTTP_ERROR", "INVALID_DATA",
        "UNAVAILABLE", "MARKET_STATUS_OR_FEED_UNAVAILABLE",
        "MARKET_STATUS_UNVERIFIED", "QUOTE_STALE",
        "QUOTE_STALE_OR_SESSION_UNVERIFIED",
        "QUOTE_EXPIRED_DURING_STATUS_CHECK",
        "QUOTE_IDENTITY_OR_CURRENCY_MISMATCH", "QUOTE_PRICE_OR_TIMESTAMP_INVALID",
        "UPSTOX_QUOTE_SCHEMA_OR_IDENTITY_INVALID", "BROKER_MARKET_STATUS_UNVERIFIED",
        "INSTRUMENT_NOT_IN_CURRENT_UNIVERSE", "FAILED", "COOLDOWN",
        "EXPIRED", "NOT_CONFIGURED_OR_INELIGIBLE", "INELIGIBLE_FOR_FRESH_QUOTES",
    }
    from .quote_observation import TIMING_CODES, BOOK_CODES
    allowed.update(TIMING_CODES | BOOK_CODES)
    attempts = getattr(exc, "attempts", None)
    if isinstance(attempts, list):
        safe = []
        for item in attempts[:12]:
            if not isinstance(item, dict):
                continue
            source = item.get("source")
            if source not in ("UPSTOX", "FYERS", "NSE", "YAHOO",
                              "UPSTOX_STREAM", "FYERS_STREAM"):
                continue
            row = {"source": source}
            for key in ("status", "reason", "detail", "validation_code", "validation_reason"):
                if isinstance(item.get(key), str) and item[key] in allowed:
                    row[key] = item[key]
            for key in ("quote_at", "checked_at"):
                try:
                    stamp = _stamp(item[key])
                    row[key] = stamp.isoformat()
                except (KeyError, TypeError, ValueError):
                    pass
            if isinstance(item.get("failure"), dict):
                from .failure_diagnostics import encode
                row["failure"] = json.loads(encode({"failure": item["failure"]}))["failure"]
            for key in ("age_seconds", "allowed_age_seconds"):
                value = item.get(key)
                if type(value) in (int, float) and math.isfinite(value):
                    row[key] = value
            safe.append(row)
        result["provider_attempts"] = safe
    # Heartbeats are bounded and must not become unreadable just because a
    # provider emitted a long failure chain. Full traces remain in provider
    # audit; retain codes/timing/HTTP status here without duplicating stacks.
    def compact_failure(value, depth=0):
        if not isinstance(value, dict) or depth > 2:
            return {}
        clean = {k: value[k] for k in
                 ("stage", "reason", "error_category", "http_status", "errno") if k in value}
        if isinstance(value.get("cause"), dict):
            clean["cause"] = compact_failure(value["cause"], depth+1)
        if isinstance(value.get("provider_attempts"), list):
            clean["provider_attempts"] = [{k: row[k] for k in
                ("source", "status", "reason", "validation_code") if k in row}
                for row in value["provider_attempts"][:6] if isinstance(row, dict)]
        return clean
    result["failure"] = compact_failure(result["failure"])
    for row in result.get("provider_attempts", ()):
        if "failure" in row:
            row["failure"] = compact_failure(row["failure"])
    if len(json.dumps(result, sort_keys=True).encode()) > 1800:
        for row in result.get("provider_attempts", ()):
            row.pop("failure", None)
        result["failure"].pop("provider_attempts", None)
    if len(json.dumps(result, sort_keys=True).encode()) > 1800:
        result["provider_attempts"] = result.get("provider_attempts", [])[:3]
        result["provider_attempts_truncated"] = True
    code = getattr(exc, "quote_validation_code", None)
    if isinstance(code, str) and code in BOOK_CODES | TIMING_CODES | frozenset(("IDENTITY_UNVERIFIED", "PROVIDER_UNVERIFIED", "ENTRY_READINESS_UNVERIFIED",
                "TIMESTAMP_UNVERIFIED", "QUOTE_STALE", "QUOTE_FROM_FUTURE",
                "ORDER_BOOK_UNAVAILABLE", "QUOTE_PRICE_INVALID")):
        result["validation_code"] = code
    return result


def _quote(manager, ticker, observed_at, *, real_time=False):
    manager.now = None if real_time else observed_at
    doc = manager.fetch_quote(ticker, require_fresh=True,
                              max_age_seconds=MAX_QUOTE_AGE)
    checked_at = datetime.now(IST) if real_time else observed_at
    def reject(code):
        error = OvernightError("SWING_QUOTE_UNVERIFIED")
        error.quote_validation_code = code
        raise error
    if doc.get("ticker") != ticker:
        reject("IDENTITY_UNVERIFIED")
    if doc.get("provider") not in ("UPSTOX", "FYERS"):
        reject("PROVIDER_UNVERIFIED")
    if doc.get("entry_ready") is not True:
        reject("ENTRY_READINESS_UNVERIFIED")
    try:
        stamp = _stamp(doc.get("time"))
    except (ValueError, TypeError):
        reject("TIMESTAMP_UNVERIFIED")
    age = (checked_at-stamp).total_seconds()
    if age < 0:
        reject("QUOTE_FROM_FUTURE")
    if stamp.date() != checked_at.date() or age > MAX_QUOTE_AGE:
        reject("QUOTE_STALE")
    bid, ask, price = (doc.get(k) for k in ("bid", "ask", "price"))
    if any(type(x) not in (int, float) or not math.isfinite(x)
           for x in (bid, ask)):
        reject("ORDER_BOOK_UNAVAILABLE")
    if bid <= 0 or ask < bid:
        reject("ORDER_BOOK_UNAVAILABLE")
    if (type(price) not in (int, float) or not math.isfinite(price) or
            price <= 0 or abs(price / ((bid+ask)/2)-1) > 0.02):
        reject("QUOTE_PRICE_INVALID")
    return doc, stamp


def _bar(manager, ticker, observed_at, quote_at, *, real_time=False, root=None):
    manager.now = None if real_time else observed_at
    doc = manager.fetch_candles(ticker, "1d", interval=1,
                                require_entry_ready=True, allow_yahoo=False)
    if doc.get("provider") not in ("UPSTOX", "FYERS") or not doc.get("entry_ready"):
        raise OvernightError("SWING_CANDLE_UNVERIFIED")
    row = doc["bars"][-1]
    validated_at = datetime.now(IST) if real_time else observed_at
    at = _stamp(row["timestamp"])
    end = at + timedelta(minutes=1)
    volume = row["volume"]
    bounds = nse_session(observed_at.date(), now=validated_at,
                         root=root if root is not None else getattr(manager, "root", "."))
    if (not bounds or at.time() < bounds[0] or end.time() > bounds[1] or
            at.date() != observed_at.date() or not 0 <=
            (validated_at - end).total_seconds() <= 120 or
            end > quote_at or type(volume) not in (int, float) or
            not math.isfinite(volume) or volume <= 0):
        raise OvernightError("SWING_COMPLETED_CANDLE_UNAVAILABLE")
    return float(volume), at.isoformat()


def _observe_without_execution(root, strategy, manager, observed, result, *, real_time=False):
    """Observe published cash hours without inventing auction/fresh-fill proof."""
    started = clock_time.monotonic()
    path = _path(root, strategy)
    result.update(observation_only=True, execution_authorized=False,
                  latency_telemetry_status="NOT_APPLICABLE_NO_EXECUTION",
                  observed_without_execution=[])
    if not path.is_file():
        result["status"] = "ACCOUNT_NOT_INITIALIZED"
        _persist_health(root, result)
        return result
    if manager is None:
        manager = MarketDataManager(root=root,
            stream_cache_path=root / "trader/state/market-stream-quotes.json")
    with _protection_lock(path):
        state = _load(path, strategy)
        broker = LocalPaperBroker(state, {**_broker_settings(state),
                                         "session_root": str(root)})
        from .strategy_controls import apply as apply_controls
        try:
            apply_controls(state, strategy, root, observed)
        except (ValueError, OSError):
            result["alerts"].append({"ticker": "ALL",
                                     "status": "STRATEGY_CONTROLS_UNAVAILABLE"})
        # Expiring BUY remainders must still release reservations at CTS close.
        if strategy == "swing":
            from .swing_entry_session import expire_if_due
        else:
            from .positional_entry_session import expire_if_due
        try:
            expired = expire_if_due(path, state, broker, observed)
            if expired:
                result["entry_events"].append(expired)
        except (ValueError, OSError, KeyError, TypeError):
            # A failed entry-calendar/expiry check must not prevent us from
            # observing holdings and persisting an independently proven stop.
            result["alerts"].append({"ticker": "ALL",
                                     "status": "ENTRY_EXPIRY_UNAVAILABLE"})
        result["positions_seen"] = len(state["positions"])
        for position in list(state["positions"]):
            ticker = position["ticker"]
            try:
                manager.now = None if real_time else observed
                quote = manager.fetch_quote(ticker, require_fresh=False,
                                            max_age_seconds=MAX_QUOTE_AGE)
                checked = datetime.now(IST) if real_time else observed
                from .overnight_session import monitoring_window
                bounds = monitoring_window(root, checked, None)
                at = _stamp(quote["time"])
                values = [quote.get(k) for k in ("price", "bid", "ask")]
                if (quote.get("ticker") != ticker or
                        quote.get("provider") not in ("UPSTOX", "FYERS") or
                        checked.date() != observed.date() or not bounds or
                        not bounds[0] <= checked.time() < bounds[1] or
                        not bounds[0] <= at.time() < bounds[1] or
                        at.date() != checked.date() or
                        not 0 <= (checked-at).total_seconds() <= MAX_QUOTE_AGE or
                        at < _stamp(position["opened_at"]) or
                        any(type(v) not in (int,float) or not math.isfinite(v)
                            or v <= 0 for v in values) or
                        quote["bid"] > quote["ask"] or
                        abs(quote["price"] / ((quote["bid"]+quote["ask"])/2)-1) > .02):
                    raise OvernightError("OBSERVATION_QUOTE_UNVERIFIED")
                prior = state["last_marks"].get(ticker, {})
                if prior.get("at") and at < _stamp(prior["at"]):
                    raise OvernightError("OBSERVATION_QUOTE_OUT_OF_ORDER")
                state["last_marks"][ticker] = {
                    "price_inr": quote["price"], "at": quote["time"],
                    "provider": quote["provider"],
                    "mark_kind": "BROKER_OBSERVATION_ONLY",
                    "execution_authorized": False}
                from .overnight_trigger_journal import capture_crossings
                capture_crossings(root / "trader/state", quote, checked)
                from .strategy_contracts import CANDIDATES
                if not (strategy == "positional" and position.get(
                        "strategy_version") == CANDIDATES["positional"]):
                    if not broker.pending(ticker, "SELL"):
                        _latch_recorded_crossing_without_quote(
                            path, root, state, broker, position, checked,
                            result, strategy)
                result["observed_without_execution"].append(ticker)
            except (FeedUnavailable, OvernightError, ValueError, KeyError,
                    TypeError, IndexError, OSError):
                result["alerts"].append({"ticker": ticker,
                                         "status": "OBSERVATION_DATA_UNAVAILABLE"})
                try:
                    at = datetime.now(IST) if real_time else observed
                    _observe_book_stop(path, root, state, broker, position, manager,
                                       at, result, strategy, real_time=real_time)
                except (FeedUnavailable, OvernightError, ValueError, KeyError,
                        TypeError, IndexError, OSError) as exc:
                    result["alerts"].append({"ticker": ticker,
                        "status": "BOOK_OBSERVATION_UNAVAILABLE",
                        **_data_failure_details(exc)})
            for order in broker.pending(ticker, "SELL"):
                if not any(p.get("order_id") == order["id"]
                           for p in result["pending_exits"]):
                    result["pending_exits"].append({"ticker": ticker,
                        "order_id": order["id"],
                        "remaining": order["quantity"]-order["filled_quantity"],
                        "status": "AWAITING_EXECUTABLE_CONTINUOUS_SESSION"})
        from .overnight_monitor_readiness import observation_window_verified
        observation_only_window = observation_window_verified(root, observed)
        result["status"] = ("MONITOR_DEGRADED" if result["alerts"] or
                            result["pending_exits"] else
                            "MONITOR_OBSERVING" if observation_only_window else
                            "MARKET_CLOSED")
        from .overnight_monitor_readiness import assess
        finished = datetime.now(IST) if real_time else observed
        result["at"] = finished.isoformat()
        result["cycle_duration_ms"] = round((clock_time.monotonic()-started)*1000,2)
        readiness = assess(root, strategy, result, finished)
        previous = state.get(strategy+"_protection") or {}
        state[strategy+"_protection"] = {**previous, **readiness,
            "at": finished.isoformat(), "status": result["status"],
            "cycle_duration_ms": result["cycle_duration_ms"],
            "last_exit_trigger_at": result.get("last_exit_trigger_at") or previous.get("last_exit_trigger_at"),
            "last_exit_source_quote_at": result.get("last_exit_source_quote_at") or previous.get("last_exit_source_quote_at"),
            "observation_only": True, "execution_authorized": False,
            "alerts": result["alerts"][-20:], "fills": 0,
            "pending_exits": result["pending_exits"][-20:],
            "observed_without_execution":
                result["observed_without_execution"][-20:],
            "book_observations": result.get("book_observations", [])[-20:]}
        reconcile(state)
        _save(path, state)
    _persist_health(root, result)
    return result


def _persist_health(root, result):
    target = _status_path(root, result["strategy"])
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + "." + uuid4().hex + ".tmp")
    try:
        tmp.write_text(json.dumps(result, sort_keys=True, allow_nan=False) + "\n",
                       encoding="utf-8")
        for attempt in range(4):
            try:
                tmp.replace(target)
                break
            except PermissionError:
                if os.name != "nt" or attempt == 3:
                    raise
                clock_time.sleep((0.01, 0.03, 0.06)[attempt])
    finally:
        tmp.unlink(missing_ok=True)


def once(root, *, now=None, manager=None, trailing_pct=TRAILING_PCT,
         clock_fn=None, strategy="swing", latency_clock=None):
    """Protect isolated overnight holdings; no trading outside NSE hours.

    A current quote can stage a SELL intent even if the completed 1m candle
    is unavailable. A fill requires that candle and a still-fresh executable
    quote with displayed book quantity, preserving partial fills and replays.
    """
    if strategy not in ("swing", "positional"):
        raise OvernightError("UNKNOWN_OVERNIGHT_PROTECTION_STRATEGY")
    tick = latency_clock or clock_time.monotonic
    cycle_started = tick()
    root = Path(root)
    observed = _clock(now)
    result = {"status": "MONITOR_OK", "strategy": strategy,
              "portfolio_id": "overnight-" + strategy, "at": observed.isoformat(),
              "paper_only": True, "orders_possible": False,
              "positions_seen": 0, "fills": [], "alerts": [], "pending_exits": [],
              "entry_events": []}
    if type(trailing_pct) not in (int, float) or not 0 <= trailing_pct <= 20:
        raise OvernightError("INVALID_TRAILING_STOP_SETTING")
    window = nse_session(observed.date(), now=observed, root=root)
    session = window is not None
    from .overnight_session import monitoring_window
    monitor_bounds = monitoring_window(root, observed, window)
    if (monitor_bounds and monitor_bounds[0] <= observed.time() < monitor_bounds[1]
            and (not session or not window[0] <= observed.time() < window[1])):
        return _observe_without_execution(root, strategy, manager, observed, result,
                                          real_time=now is None and clock_fn is None)
    if not session or not window[0] <= observed.time() < window[1]:
        # Finish the opted-in next-session entry batch without fetching
        # data after cash close; never manufacture an end-of-day fill.
        if session and observed.time() >= window[1]:
            path = _path(root, strategy)
            if path.is_file():
                if strategy == "swing":
                    from .swing_entry_session import expire_if_due
                else:
                    from .positional_entry_session import expire_if_due
                with _protection_lock(path):
                    state = _load(path, strategy)
                    broker = LocalPaperBroker(state, {
                        **_broker_settings(state), "intraday_book_required": True,
                        "max_quote_age_seconds": MAX_QUOTE_AGE})
                    expired = expire_if_due(path, state, broker, observed)
                    if expired:
                        result["entry_events"].append(expired)
        result["status"] = "MARKET_CLOSED"
        result["cycle_duration_ms"] = round(
            (clock_time.monotonic() - cycle_started) * 1000, 2)
        _persist_health(root, result)
        return result
    path = _path(root, strategy)
    if not path.is_file():
        result["status"] = "ACCOUNT_NOT_INITIALIZED"
        result["cycle_duration_ms"] = round(
            (clock_time.monotonic() - cycle_started) * 1000, 2)
        _persist_health(root, result)
        return result
    if manager is None:
        manager = MarketDataManager(
            stream_cache_path=root / "trader/state/market-stream-quotes.json")
    real_time = now is None and clock_fn is None
    real_clock = clock_fn or (lambda: datetime.now(IST) if now is None else observed)
    # Append only after the protective ledger has reconciled and been saved.
    # Elapsed timings use monotonic time. Replay observations remain explicitly
    # separate from live market/VM measurements.
    latency_rows = []
    mode = "LIVE_CLOCK" if real_time else "REPLAY_CLOCK"

    def _elapsed(since):
        return max(0.0, (tick() - since) * 1000.0)

    def _complete_latency(row, since):
        row["position_elapsed_ms"] = _elapsed(since)

    def bar_loader(manager, ticker, at, quote_at, *, real_time=False):
        return _bar(manager, ticker, at, quote_at, real_time=real_time, root=root)

    with _protection_lock(path):
        state = _load(path, strategy)
        broker = LocalPaperBroker(state, {
            **_broker_settings(state), "intraday_book_required": True,
            "max_quote_age_seconds": MAX_QUOTE_AGE,
            "session_root": str(root)})
        result["positions_seen"] = len(state["positions"])
        from .stream_cache import read_snapshot
        stream_health = read_snapshot(root / "trader/state/market-stream-quotes.json")
        if stream_health and stream_health.get("trigger_journal_status") == "DEGRADED":
            result["alerts"].append({"ticker": "ALL", "status": "TRIGGER_JOURNAL_DEGRADED"})
        for position in list(state["positions"]):
            ticker = position["ticker"]
            position_started = tick()
            metric = {
                "strategy": strategy, "ticker": ticker, "clock_mode": mode,
                "observation_at": observed.isoformat(), "provider": None,
                "failover": "NOT_REPORTED", "outcome": "NO_TRIGGER",
                "trigger_source": "NONE",
            }
            metric["position_queue_wait_ms"] = _elapsed(cycle_started)
            latency_rows.append(metric)
            checked = _clock(real_clock())
            checked_window = nse_session(checked.date(), now=checked, root=root)
            if (checked.date() != observed.date() or not checked_window or
                    not checked_window[0] <= checked.time() < checked_window[1]):
                result["alerts"].append({"ticker": ticker,
                                          "status": "MARKET_CLOSED"})
                metric["outcome"] = "SESSION_CLOSED"
                _complete_latency(metric, position_started)
                continue
            quote_request_started = tick()
            try:
                doc, stamp = _quote(manager, ticker, checked, real_time=real_time)
            except (FeedUnavailable, OvernightError, ValueError, TypeError,
                    KeyError, IndexError, OSError) as exc:
                metric["quote_failure"] = _data_failure_details(exc)
                metric["quote_fetch_ms"] = _elapsed(quote_request_started)
                metric["outcome"] = "QUOTE_UNAVAILABLE"
                result["alerts"].append({"ticker": ticker,
                                          "status": "DATA_UNAVAILABLE",
                                          **_data_failure_details(exc)})
                latched = False
                try:
                    from .strategy_contracts import CANDIDATES
                    if (strategy == "positional" and
                            position.get("strategy_version") ==
                            CANDIDATES["positional"]):
                        metric["outcome"] = "EOD_ONLY_QUOTE_UNAVAILABLE"
                        _complete_latency(metric, position_started)
                        continue
                    # A witnessed crossing must survive a later quote outage.
                    # This path ONLY stages a SELL intent, never a fill.
                    journal_started = tick()
                    before_events = len(result.get("trigger_events", ()))
                    latched = _latch_recorded_crossing_without_quote(
                        path, root, state, broker, position, checked,
                        result, strategy)
                    if latched:
                        metric["outcome"] = "JOURNAL_TRIGGER_PENDING"
                        metric["trigger_source"] = "JOURNAL"
                        metric["trigger_detected_at"] = _clock(real_clock()).isoformat()
                        new_events = result.get("trigger_events", [])[before_events:]
                        if new_events:
                            metric["trigger_source_at"] = new_events[-1].get("source_quote_at")
                            metric["intent_created_at"] = result.get("last_exit_trigger_at")
                            metric["trigger_to_intent_ms"] = _elapsed(journal_started)
                except (OvernightError, ValueError, TypeError, KeyError,
                        IndexError, OSError):
                    result["alerts"].append({"ticker": ticker,
                                              "status": "TRIGGER_JOURNAL_UNAVAILABLE"})
                # A fresh BOOK is observation-only, never a substitute trade.
                # Check it independently even if journal replay failed above.
                try:
                    book_at = _clock(real_clock())
                    if not latched and _observe_book_stop(path, root, state, broker, position, manager,
                            book_at, result, strategy, real_time=real_time,
                            trailing_pct=trailing_pct):
                        metric["outcome"] = "BOOK_OBSERVATION_STOP_PENDING"
                        metric["trigger_source"] = "BOOK_OBSERVATION"
                        metric["trigger_source_at"] = result.get("last_exit_source_quote_at")
                except (FeedUnavailable, OvernightError, ValueError, TypeError,
                        KeyError, IndexError, OSError) as book_error:
                    result["alerts"].append({"ticker": ticker,
                        "status": "BOOK_OBSERVATION_UNAVAILABLE",
                        **_data_failure_details(book_error)})
                _complete_latency(metric, position_started)
                continue
            metric["quote_fetch_ms"] = _elapsed(quote_request_started)
            metric["provider"] = doc.get("provider")
            metric["failover"] = provider_failover(
                doc.get("provider"), doc.get("attempts"))
            metric["quote_at"] = stamp.isoformat()
            metric["quote_received_at"] = _clock(real_clock()).isoformat()
            metric["quote_source_age_ms"] = max(0, (
                _clock(real_clock()) - stamp).total_seconds() * 1000)
            quote_received_tick = tick()
            if stamp < _stamp(position["opened_at"]):
                result["alerts"].append({"ticker": ticker,
                                          "status": "QUOTE_BEFORE_POSITION_ENTRY"})
                metric["outcome"] = "QUOTE_UNUSABLE"
                _complete_latency(metric, position_started)
                continue
            previous_mark = state["last_marks"].get(ticker, {})
            if previous_mark.get("mark_kind") == "LIVE_INTRADAY_BROKER":
                try:
                    last_observed = _stamp(previous_mark["at"])
                except (OvernightError, ValueError, KeyError, TypeError):
                    result["alerts"].append({
                        "ticker": ticker, "status": "PREVIOUS_MARK_UNVERIFIED"})
                    metric["outcome"] = "QUOTE_UNUSABLE"
                    _complete_latency(metric, position_started)
                    continue
                if stamp < last_observed:
                    result["alerts"].append({
                        "ticker": ticker, "status": "QUOTE_OUT_OF_ORDER"})
                    metric["outcome"] = "QUOTE_UNUSABLE"
                    _complete_latency(metric, position_started)
                    continue
            from .strategy_contracts import CANDIDATES
            if (strategy == "positional" and
                    position.get("strategy_version") == CANDIDATES["positional"]):
                # POS_MOMENTUM is an EOD-close strategy. Live quotes update
                # P&L only, never manufacture intraday structural exits.
                high = max(dec(position["high_water_inr"]), dec(doc["price"]))
                position["high_water_inr"] = float(money(high))
                state["last_marks"][ticker] = {
                    "price_inr": doc["price"], "at": doc["time"],
                    "provider": doc["provider"],
                    "mark_kind": "LIVE_INTRADAY_BROKER"}
                pending = broker.pending(ticker, "SELL")
                owned = [order for order in pending if
                         order.get("id", "").startswith("POSITIONALM|") and
                         order.get("reason") in (
                            "EOD_STRUCTURAL_STOP", "EOD_REGIME_TRIM",
                            "EOD_SURVEILLANCE_EXIT", "EOD_MEMBERSHIP_EXIT",
                            "EOD_SECTOR_TRIM")]
                if not owned:
                    metric["outcome"] = "EOD_ONLY_MONITORING"
                    _save(path, state)
                    _complete_latency(metric, position_started)
                    continue
                from .positional_momentum_entry import window_ok
                if not window_ok(checked, checked_window, "SELL"):
                    metric["outcome"] = "WAIT_VERIFIED_10_11_EXIT_WINDOW"
                    result["pending_exits"].append({
                        "ticker": ticker, "remaining": owned[0]["quantity"] -
                            owned[0]["filled_quantity"],
                        "status": metric["outcome"]})
                    _save(path, state)
                    _complete_latency(metric, position_started)
                    continue
                order = owned[0]
                try:
                    volume, bar_start = bar_loader(
                        manager, ticker, _clock(real_clock()), stamp,
                        real_time=real_time)
                    fill_at = _clock(real_clock())
                    fill = broker.fill(order, fill_at, doc, volume, bar_start)
                    if fill is not None:
                        result["last_exit_fill_at"] = fill_at.isoformat()
                        result["fills"].append({**fill,
                            "trigger_at": order["submitted_at"],
                            "quote_at": doc["time"], "fill_at": fill_at.isoformat(),
                            "quote_to_fill_seconds": round(
                                (fill_at - stamp).total_seconds(), 3)})
                        metric["outcome"] = "SIMULATED_EOD_EXIT_FILL"
                        _save(path, state)
                except (FeedUnavailable, OvernightError, ValueError, TypeError,
                        KeyError, IndexError, OSError):
                    order["pending_reason"] = "EXECUTABLE_EVIDENCE_UNAVAILABLE"
                    result["alerts"].append({"ticker": ticker,
                                              "status": "EOD_EXIT_EVIDENCE_UNAVAILABLE"})
                    metric["outcome"] = "EOD_EXIT_PENDING"
                    _save(path, state)
                if order["status"] in ("PENDING", "PARTIAL"):
                    result["pending_exits"].append({
                        "ticker": ticker,
                        "remaining": order["quantity"] - order["filled_quantity"],
                        "status": order.get("pending_reason", "LIQUIDITY_PENDING")})
                _complete_latency(metric, position_started)
                continue
            if (strategy == "swing" and
                    position.get("strategy_version") == CANDIDATES["swing"]):
                # Stage 3: a normal Donchian 2.5ATR trail, 10-day low and
                # 15-session time exit is evaluated only at completed EOD.
                # Live bid is allowed to trigger ONLY the separately labelled
                # 2.5R catastrophe safety exit and execute already staged EOD
                # paper SELL orders. The current quote still refreshes P&L.
                state["last_marks"][ticker] = {
                    "price_inr": doc["price"], "at": doc["time"],
                    "provider": doc["provider"],
                    "mark_kind": "LIVE_INTRADAY_BROKER"}
                position["high_water_inr"] = float(money(max(
                    dec(position["high_water_inr"]), dec(doc["price"]))))
                threshold = dec(position["catastrophe_stop_inr"])
                if threshold <= 0:
                    metric["outcome"] = "SWING_CATASTROPHE_THRESHOLD_MISSING"
                    result["alerts"].append({
                        "ticker": ticker, "status": metric["outcome"]})
                    _complete_latency(metric, position_started)
                    continue
                pending = broker.pending(ticker, "SELL")
                existing = pending[0] if pending else None
                if existing is not None and existing.get("reason") not in (
                        "SWING_CATASTROPHE", "EOD_SWING_ATR_TRAIL_EXIT",
                        "EOD_SWING_10DAY_LOW_EXIT", "EOD_SWING_TIME_15_EXIT",
                        "EOD_SWING_MEMBERSHIP_EXIT",
                        "EOD_SWING_SURVEILLANCE_EXIT"):
                    metric["outcome"] = "CROSS_VERSION_EXIT_REQUIRES_REVIEW"
                    result["alerts"].append({"ticker": ticker,
                                              "status": metric["outcome"]})
                    _save(path, state)
                    _complete_latency(metric, position_started)
                    continue
                from .overnight_trigger_journal import pending_crossings, JournalError
                journal_events = []
                try:
                    journal_events = [e for e in pending_crossings(
                        root / "trader/state", strategy, position, checked)
                        if e.get("reason") == "SWING_CATASTROPHE"]
                except (JournalError, ValueError, OSError, TypeError):
                    result["alerts"].append({
                        "ticker": ticker, "status": "DONCHIAN_JOURNAL_UNAVAILABLE"})
                catastrophe = (dec(doc["bid"]) <= threshold or bool(journal_events))
                if existing is None and catastrophe:
                    identifier = ("SWINGM|" + position["signal_id"] +
                                  "|SWING_CATASTROPHE|" + position["opened_at"])
                    if any(o.get("id") == identifier for o in state["orders"]):
                        metric["outcome"] = "CATASTROPHE_ALREADY_RECORDED_REVIEW"
                        result["alerts"].append({"ticker": ticker,
                                                  "status": metric["outcome"]})
                        _save(path, state)
                        _complete_latency(metric, position_started)
                        continue
                    existing = broker.submit({
                        "id": identifier, "ticker": ticker,
                        "instrument_id": position["instrument_id"],
                        "signal_id": position["signal_id"], "side": "SELL",
                        "quantity": position["quantity"], "reserved_inr": 0.0,
                        "source_strategy": "swing", "reason": "SWING_CATASTROPHE",
                        "risk_fingerprint": identifier,
                        "trigger_evidence_kind": ("LIVE_BID" if
                            dec(doc["bid"]) <= threshold else "RECORDED_CROSSING"),
                        "trigger_evidence_at": doc["time"],
                        "execution_model": "MARKET_HOURS_PAPER_DEPTH",
                    }, checked)
                    broker.invalidate_overnight_entry(
                        ticker, position["signal_id"], checked, existing)
                    result["last_exit_trigger_at"] = checked.isoformat()
                _save(path, state)
                if existing is None:
                    metric["outcome"] = "DAILY_CLOSE_ONLY_MONITORING"
                    _complete_latency(metric, position_started)
                    continue
                try:
                    volume, bar_start = bar_loader(
                        manager, ticker, _clock(real_clock()), stamp,
                        real_time=real_time)
                    filled_at = _clock(real_clock())
                    fill = broker.fill(existing, filled_at, doc, volume, bar_start)
                    if fill is not None:
                        result["last_exit_fill_at"] = filled_at.isoformat()
                        result["fills"].append({
                            **fill, "trigger_at": existing["submitted_at"],
                            "quote_at": doc["time"], "fill_at": filled_at.isoformat()})
                        metric["outcome"] = "DONCHIAN_EXIT_PAPER_FILL"
                    else:
                        metric["outcome"] = "DONCHIAN_EXIT_LIQUIDITY_PENDING"
                except (FeedUnavailable, OvernightError, ValueError, TypeError,
                        KeyError, IndexError, OSError):
                    existing["pending_reason"] = "EXECUTABLE_EVIDENCE_UNAVAILABLE"
                    metric["outcome"] = "DONCHIAN_EXIT_EVIDENCE_UNAVAILABLE"
                    result["alerts"].append({"ticker": ticker,
                                              "status": metric["outcome"]})
                _save(path, state)
                if existing["status"] in ("PENDING", "PARTIAL"):
                    result["pending_exits"].append({
                        "ticker": ticker,
                        "remaining": existing["quantity"] - existing["filled_quantity"],
                        "status": existing.get("pending_reason",
                                               "LIQUIDITY_PENDING")})
                _complete_latency(metric, position_started)
                continue
            original = _num(position["stop_inr"], "stop")
            prior = _num(position.get("trailing_stop_inr", original), "trail")
            previous_high = _num(position["high_water_inr"], "high_water")
            from .strategy_contracts import PARTICIPATION
            participation = position.get("strategy_version") == PARTICIPATION
            # Recover peaks seen between 15s polls; never let a newer stream
            # observation alter an earlier executable quote's trailing level.
            from .overnight_trigger_journal import persisted_high_water, JournalError
            try:
                previous_high = (previous_high if participation else max(previous_high, dec(persisted_high_water(
                    root / "trader/state", strategy, position, stamp))))
            except (JournalError, ValueError, TypeError, KeyError, OSError) as exc:
                result["alerts"].append({
                    "ticker": ticker, "status": "TRAILING_PEAK_UNAVAILABLE",
                    "error_type": type(exc).__name__,
                    "errno": getattr(exc, "errno", None),
                    "reason": str(exc)[:120] if isinstance(exc, JournalError) else "PEAK_READ_OR_VALIDATION_FAILURE"})
                # The quote was independently validated above. Losing stream
                # peak history must not disable an already stored stop, the
                # current-quote trail, pending SELLs or valid journal triggers.
                # Keep the explicit alert/readiness degradation; never infer
                # the missing peak, loosen a stored trail, or reuse its quote.
                metric["outcome"] = "NO_TRIGGER"
            from .strategy_contracts import PARTICIPATION
            participation = position.get("strategy_version") == PARTICIPATION
            high = previous_high
            if not participation and stamp >= _stamp(position["opened_at"]):
                high = max(high, dec(doc["price"]))
            effective = (money(max(original,prior)) if participation else
                         money(max(original, prior, money(high * (1 - dec(trailing_pct) / 100)))))
            position["high_water_inr"] = float(money(high))
            position["trailing_stop_inr"] = float(effective)
            state["last_marks"][ticker] = {
                "price_inr": doc["price"], "at": doc["time"],
                "provider": doc["provider"],
                "mark_kind": "LIVE_INTRADAY_BROKER"}
            _save(path, state)
            target = _num(position["target_inr"], "target") if position.get("target_inr") else None
            t1 = _num(position["t1_inr"], "t1") if position.get("t1_inr") else None
            t1_left = max(0, position.get("t1_plan_quantity", 0) -
                          position.get("t1_filled_quantity", 0))
            reason = ("STOP_OR_TRAIL" if dec(doc["bid"]) <= effective else
                      "TARGET" if strategy == "swing" and target is not None and
                          dec(doc["bid"]) >= target else
                      "TARGET_T1" if strategy == "swing" and t1 is not None and
                          t1_left > 0 and dec(doc["bid"]) >= t1 else None)
            # Historical stream crossing == trigger evidence ONLY. Never use
            # the journal's (possibly stale) quote to justify a paper fill.
            from .overnight_trigger_journal import pending_crossings, JournalError
            crossed = None
            try:
                observed_crossings = pending_crossings(
                    root / "trader/state", strategy, position, checked)
                priorities = ("STOP_OR_TRAIL", "TARGET", "TARGET_T1")
                valid = [event for event in observed_crossings
                         if event["reason"] in priorities and
                         (event["reason"] == "STOP_OR_TRAIL" or
                          strategy == "swing" and
                          (event["reason"] != "TARGET_T1" or t1_left > 0))]
                if valid:
                    crossed = min(valid, key=lambda e: priorities.index(e["reason"]))
                    if reason is None or priorities.index(crossed["reason"]) < priorities.index(reason):
                        reason = crossed["reason"]
                    result.setdefault("trigger_events", []).append({
                        "id": crossed["id"], "ticker": ticker,
                        "reason": crossed["reason"],
                        "source_quote_at": crossed["source_quote_at"],
                        "received_at": crossed["received_at"],
                        "execution_quote_reused": False})
            except (JournalError, OSError, ValueError):
                result["alerts"].append({"ticker": ticker,
                                          "status": "TRIGGER_JOURNAL_UNAVAILABLE"})
            if reason is not None:
                trigger_tick = tick()
                metric["trigger_detected_at"] = _clock(real_clock()).isoformat()
                metric["receipt_to_trigger_ms"] = _elapsed(quote_received_tick)
                metric["trigger_source"] = ("JOURNAL" if crossed is not None and
                                            crossed["reason"] == reason else "QUOTE")
                metric["trigger_source_at"] = (crossed["source_quote_at"] if
                    metric["trigger_source"] == "JOURNAL" else stamp.isoformat())
                metric["outcome"] = "TRIGGER_DETECTED"
            else:
                trigger_tick = None
            if (strategy == "positional" and target is not None and
                    dec(doc["bid"]) >= target and reason is None):
                # The 3R adapter bracket is not an approved Clenow exit.
                # It is visible to research/UI only and cannot liquidate shares.
                result.setdefault("research_target_observations", []).append({
                    "ticker": ticker, "status": "SYNTHETIC_3R_NOT_EXECUTABLE"})
            pending = broker.pending(ticker, "SELL")
            order = pending[0] if pending else None
            if participation and order and order.get("reason","").startswith("PARTICIPATION_") and reason is None and checked_window[0] != time(9,15):
                result["pending_exits"].append({"ticker":ticker,"remaining":order["quantity"]-order["filled_quantity"],"status":"WAIT_NORMAL_SESSION_FOR_PARTICIPATION_EXIT"})
                _complete_latency(metric,position_started)
                continue
            if order and (reason == "STOP_OR_TRAIL" and
                    (order.get("reason") in ("TARGET", "TARGET_T1") or participation and order.get("reason","").startswith("PARTICIPATION_")) or
                    reason == "TARGET" and order.get("reason") == "TARGET_T1"):
                broker.cancel(order, checked, "HIGHER_PRIORITY_EXIT_SUPERSEDES_TARGET")
                _save(path, state)
                order = None
            if order is None and reason is None:
                _complete_latency(metric, position_started)
                continue
            if order is not None:
                metric["outcome"] = "ORDER_REUSED"
            if order is None:
                identifier = (("SWINGM|" if strategy == "swing" else "POSITIONALM|") +
                              position["signal_id"] + "|" + reason + "|" +
                              position["opened_at"])
                # A previously seen ID must not be resent following recovery.
                if any(item["id"] == identifier for item in state["orders"]):
                    result["alerts"].append({"ticker": ticker,
                                               "status": "PREVIOUS_EXIT_INTENT_REQUIRES_REVIEW"})
                    metric["outcome"] = "ORDER_PENDING"
                    _complete_latency(metric, position_started)
                    continue
                order = broker.submit({
                    "id": identifier, "ticker": ticker,
                    "instrument_id": position["instrument_id"],
                    "signal_id": position["signal_id"], "side": "SELL",
                    "quantity": (t1_left if reason == "TARGET_T1"
                                 else position["quantity"]), "reserved_inr": 0.0,
                    "source_strategy": strategy,
                    "reason": reason,
                    "risk_fingerprint": identifier,
                    "execution_model": "MARKET_HOURS_PAPER_DEPTH",
                    "crossing_id": crossed["id"] if crossed and reason == crossed["reason"] else None,
                    "crossing_quote_at": crossed["source_quote_at"]
                        if crossed and reason == crossed["reason"] else None},
                    checked)
                metric["intent_created_at"] = _clock(real_clock()).isoformat()
                metric["trigger_to_intent_ms"] = (
                    _elapsed(trigger_tick) if trigger_tick is not None else None)
                metric["outcome"] = "ORDER_PENDING"
                intent_tick = tick()
            else:
                intent_tick = None
            # Same atomic write: terminal intent, BUY remainder cancellation,
            # and the permanent signal-level block. Also repairs pre-upgrade
            # portfolios where a terminal SELL was left pending.
            if order.get("reason") in ("STOP_OR_TRAIL", "TARGET"):
                cancelled = broker.invalidate_overnight_entry(
                    ticker, position["signal_id"], checked, order)
                if cancelled:
                    result.setdefault("entry_invalidations", []).append({
                        "ticker": ticker, "cancelled_buy_orders": cancelled,
                        "status": "TERMINAL_EXIT_BLOCKS_REENTRY"})
            _save(path, state)
            result["last_exit_trigger_at"] = order["submitted_at"]
            result["last_exit_source_quote_at"] = doc["time"]
            remaining = order["quantity"] - order["filled_quantity"]
            if (order.get("reason") == "TARGET" and
                    (target is None or dec(doc["bid"]) < target)) or (
                    order.get("reason") == "TARGET_T1" and
                    (t1 is None or dec(doc["bid"]) < t1)):
                result["pending_exits"].append({
                    "ticker": ticker, "remaining": remaining,
                    "status": "TARGET_QUOTE_NO_LONGER_VALID"})
                _complete_latency(metric, position_started)
                continue
            candle_request_started = tick()
            try:
                # Only spend the depth from the observed quote if the required
                # completed minute is available and quote remains fresh.
                volume, bar_start = bar_loader(manager, ticker, _clock(real_clock()), stamp, real_time=real_time)
                metric["candle_fetch_ms"] = _elapsed(candle_request_started)
                fill_at = _clock(real_clock())
                fill = broker.fill(order, fill_at, doc, volume, bar_start)
                if fill is not None:
                    metric["modeled_fill_at"] = fill_at.isoformat()
                    metric["outcome"] = "SIMULATED_FILL"
                    metric["trigger_to_fill_ms"] = (
                        _elapsed(trigger_tick) if trigger_tick is not None else None)
                    metric["intent_to_fill_ms"] = (
                        _elapsed(intent_tick) if intent_tick is not None else None)
                    # Wall-clock source-event latency is meaningful only with
                    # a real observation clock; virtual replay samples must
                    # never be presented as live market reaction time.
                    if real_time and metric.get("trigger_source_at"):
                        elapsed_ms = (fill_at - _stamp(
                            metric["trigger_source_at"])).total_seconds() * 1000
                        metric["source_event_to_fill_ms"] = (
                            elapsed_ms if 0 <= elapsed_ms <= 86_400_000 else None)
                    result["last_exit_fill_at"] = fill_at.isoformat()
                    result["fills"].append({
                        **fill, "trigger_at": order["submitted_at"],
                        "quote_at": doc["time"],
                        "fill_at": fill_at.isoformat(),
                        "quote_to_fill_seconds": round(
                            (fill_at - stamp).total_seconds(), 3)})
                    _save(path, state)
            except (FeedUnavailable, OvernightError, ValueError, TypeError,
                    KeyError, IndexError, OSError):
                metric["candle_fetch_ms"] = _elapsed(candle_request_started)
                metric["outcome"] = "EVIDENCE_UNAVAILABLE"
                order["pending_reason"] = "EXECUTABLE_EVIDENCE_UNAVAILABLE"
                _save(path, state)
            if order["status"] in ("PENDING", "PARTIAL"):
                result["pending_exits"].append({
                    "ticker": ticker, "remaining": order["quantity"] - order["filled_quantity"],
                    "status": order.get("pending_reason", "LIQUIDITY_UNAVAILABLE")})
                if metric["outcome"] not in ("SIMULATED_FILL", "EVIDENCE_UNAVAILABLE"):
                    metric["outcome"] = "ORDER_PENDING"
            _complete_latency(metric, position_started)
        # Entry research already completed after EOD. This separate opt-in
        # execution path never calls the Swing scanner or the AI committee.
        if strategy == "swing":
            from .swing_entry_session import process as process_entry_batch
        else:
            from .positional_entry_session import process as process_entry_batch
        try:
            result["entry_events"] = process_entry_batch(
                path, state, broker, manager, observed, real_clock,
                _quote, bar_loader, real_time=real_time)
        except (OvernightError, OSError, ValueError, KeyError, TypeError) as exc:
            result["entry_events"] = [{"status": "ENTRY_PROCESSING_FAILED",
                                      **_failure_details(exc)}]
            result["alerts"].append({"ticker": "ENTRY",
                                     "status": "ENTRY_PROCESSING_FAILED"})
        # Reconciliation below remains mandatory. An entry failure never
        # authorizes saving an inconsistent ledger or repeating an order.
        result["status"] = ("MONITOR_DEGRADED" if result["alerts"] or result["pending_exits"]
                            or any(e.get("status") in ("DATA_UNAVAILABLE", "ENTRY_HALT",
                                                      "EXECUTABLE_EVIDENCE_UNAVAILABLE",
                                                      "DONCHIAN_ENTRY_PREREQUISITE_UNAVAILABLE",
                                                      "DONCHIAN_EVENT_EVIDENCE_UNAVAILABLE")
                                   for e in result["entry_events"])
                            else "MONITOR_OK")
        prior_protection = state.get(strategy + "_protection") or {}
        from .overnight_monitor_readiness import assess
        readiness_info = assess(root, strategy, result, _clock(real_clock()))
        state[strategy + "_protection"] = {
            "at": _clock(real_clock()).isoformat(),
            "readiness": readiness_info["readiness"],
            "readiness_reason": readiness_info["readiness_reason"],
            "last_exit_trigger_at": (result.get("last_exit_trigger_at") or
                                     prior_protection.get("last_exit_trigger_at")),
            "last_exit_fill_at": (result.get("last_exit_fill_at") or
                                  prior_protection.get("last_exit_fill_at")),
            "last_exit_source_quote_at": (result.get("last_exit_source_quote_at") or
                                          prior_protection.get("last_exit_source_quote_at")),
            "status": result["status"],
            "alerts": result["alerts"][-20:],
            "pending_exits": result["pending_exits"][-20:],
            "book_observations": result.get("book_observations", [])[-20:],
            "fills": len(result["fills"]),
            "cycle_duration_ms": round(
                (clock_time.monotonic() - cycle_started) * 1000, 2),
            "entry_events": result["entry_events"][-20:],
            "research_target_observations": result.get("research_target_observations", [])[-20:]}
        reconcile(state)
        _save(path, state)
    result["at"] = _clock(real_clock()).isoformat()
    result["cycle_duration_ms"] = round(
        (tick() - cycle_started) * 1000, 2)
    for row in latency_rows:
        row["cycle_total_ms"] = result["cycle_duration_ms"]
    # Telemetry I/O must never block an otherwise safe protective SELL.
    try:
        append_rows(root, strategy, latency_rows)
        result["latency_telemetry_status"] = "RECORDED"
    except (OSError, ValueError, TypeError, UnicodeError):
        result["latency_telemetry_status"] = "UNAVAILABLE"
    _persist_health(root, result)
    return result


def health(root, *, now=None, max_age_seconds=180, strategy="swing"):
    """Liveness + readiness metadata, with no side effects or broker calls.

    Informational liveness remains available even when risk protection is
    degraded; the separate `readiness()` must be used for Docker gating.
    """
    current = _clock(now)
    path = _status_path(root, strategy)
    if not path.is_file() or path.is_symlink() or path.stat().st_size > 65536:
        raise OvernightError("OVERNIGHT_MONITOR_HEARTBEAT_MISSING_OR_OVERSIZED")
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        at = _stamp(doc["at"])
    except (OSError, UnicodeError, ValueError, TypeError, KeyError) as exc:
        raise OvernightError("OVERNIGHT_MONITOR_HEARTBEAT_INVALID") from exc
    age = (current - at).total_seconds()
    if not -30 <= age <= max_age_seconds:
        raise OvernightError("OVERNIGHT_MONITOR_HEARTBEAT_STALE")
    if (not isinstance(doc, dict) or doc.get("paper_only") is not True or
            doc.get("orders_possible") is not False or
            doc.get("strategy") != strategy or
            doc.get("portfolio_id") != "overnight-" + strategy):
        raise OvernightError("OVERNIGHT_MONITOR_HEARTBEAT_IDENTITY_INVALID")
    from .overnight_monitor_readiness import assess, ReadinessEvidenceError
    try:
        gate = assess(root, strategy, doc, current)
    except (ReadinessEvidenceError, ValueError, TypeError, OSError):
        # The heartbeat can be fresh while protection evidence is unusable.
        # Informational liveness must not imply readiness; Docker uses ready.
        gate = {
            "readiness": "DEGRADED",
            "readiness_reason": "UNVERIFIABLE_OVERNIGHT_RISK_EVIDENCE",
            "alerts_count": None,
            "pending_exits_count": None,
            "session_active": False,
            "paper_only": True,
            "orders_possible": False,
        }
    return {"status": doc["status"], "age_seconds": round(age, 1),
            "liveness": "ALIVE", **gate}


def readiness(root, *, now=None, max_age_seconds=180, strategy="swing"):
    """Return only safe readiness, or raise to produce a nonzero exit code."""
    details = health(root, now=now, max_age_seconds=max_age_seconds,
                     strategy=strategy)
    if details["readiness"] not in ("READY", "READY_OBSERVATION_ONLY",
                                    "READY_OFF_SESSION", "IDLE_UNCONFIGURED"):
        raise OvernightError("OVERNIGHT_MONITOR_NOT_READY")
    return details


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m india_trader swing-protection")
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in ("once", "run", "health", "ready", "latency-report"):
        p = sub.add_parser(name)
        p.add_argument("--root", default=".")
        p.add_argument("--strategy", choices=("swing", "positional"), default="swing")
        if name == "run":
            p.add_argument("--interval", type=int, default=15)
        if name == "latency-report":
            p.add_argument("--days", type=int, default=30)
    args = parser.parse_args(argv)
    try:
        if args.cmd == "latency-report":
            from .protection_latency import report
            print(json.dumps(report(args.root, strategy=args.strategy,
                                    days=args.days), allow_nan=False))
            return 0
        if args.cmd in ("health", "ready"):
            probe = readiness if args.cmd == "ready" else health
            print(json.dumps(probe(args.root, strategy=args.strategy), allow_nan=False))
            return 0
        if args.cmd == "run" and not 5 <= args.interval <= 120:
            raise OvernightError("SWING_MONITOR_INTERVAL_OUT_OF_BOUNDS")
        consecutive_failures = 0
        while True:
            started = clock_time.monotonic()
            try:
                result = once(args.root, strategy=args.strategy)
            except (OvernightError, OSError, ValueError, KeyError, TypeError) as exc:
                consecutive_failures += 1
                failure = _record_failure(
                    args.root, args.strategy, exc,
                    consecutive=consecutive_failures, started=started)
                print(json.dumps({**failure, "log_event": "MONITOR_FAILED"},
                                 allow_nan=False), file=sys.stderr, flush=True)
                if args.cmd == "once":
                    return 2
            else:
                consecutive_failures = 0
                print(json.dumps(result, allow_nan=False), flush=True)
                if args.cmd == "once":
                    return 0
            clock_time.sleep(max(0, args.interval - (clock_time.monotonic() - started)))
    except KeyboardInterrupt:
        return 0
    except (OvernightError, OSError, ValueError, KeyError, TypeError) as exc:
        print(json.dumps({"status": "MONITOR_FAILED",
                          "error": type(exc).__name__,
                          "orders_possible": False}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
