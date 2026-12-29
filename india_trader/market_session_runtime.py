"""Read-only Upstox-backed NSE cash-session proof for PAPER execution.

A published calendar is not proof that the exchange is open. A session is
available only with date-specific NSE cash timings, reviewed schedule evidence,
and a current exchange-status response reporting NORMAL_OPEN. Unsupported CAS,
auctions, conflicting calendars, missing credentials, and stale proof fail closed.

This module NEVER places broker orders. The persistent status is shared between
the session watcher, intraday scanner and the independent protective monitors.
"""
from __future__ import annotations

import argparse
from datetime import date, datetime, time, timedelta
import json
import os
from pathlib import Path
import sys
import time as time_module
from urllib import request
from uuid import uuid4

from .core import IST
from .provider_credentials import resolve_credentials

STATE = Path("trader/state/nse-execution-session.json")
STATUS_URL = "https://api.upstox.com/v2/market/status/NSE"
MAX_STATUS_BYTES = 32_768
TIMEOUT = 4
PROOF_TTL_SECONDS = 40
OPEN_STATUS = "NORMAL_OPEN"
# All paper fills use continuous-trading depth/candles, never CAS auction
# indicative prices or synthetic auction fills. CAS may start at 15:15.
NORMAL_CTS_END = time(15, 15)
LAST_ENTRY_BUFFER = timedelta(minutes=5)


def _clock(value=None):
    current = datetime.now(IST) if value is None else value
    if not isinstance(current, datetime) or current.tzinfo is None or (
            current.utcoffset() is None):
        raise ValueError("SESSION_CLOCK_MUST_BE_TIMEZONE_AWARE")
    return current.astimezone(IST)


def _stamp(value):
    stamp = datetime.fromisoformat(value)
    if stamp.tzinfo is None or stamp.utcoffset() is None:
        raise ValueError("INVALID_SESSION_TIMESTAMP")
    return stamp.astimezone(IST)


def _read(path):
    path = Path(path)
    if not path.is_file() or path.is_symlink() or path.stat().st_size > 64_000:
        return None
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
        return record if isinstance(record, dict) and record.get("version") == 1 else None
    except (ValueError, TypeError, KeyError, OSError, UnicodeError):
        return None


def _write(path, record):
    path = Path(path)
    if path.is_symlink():
        raise ValueError("SESSION_STATUS_PATH_MUST_NOT_BE_A_SYMLINK")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + "." + uuid4().hex + ".tmp")
    try:
        tmp.write_text(json.dumps(record, allow_nan=False, sort_keys=True) + "\n",
                       encoding="utf-8")
        for attempt in range(4):
            try:
                os.replace(tmp, path)
                break
            except PermissionError:
                if os.name != "nt" or attempt == 3:
                    raise
                time_module.sleep((0.01, 0.03, 0.06)[attempt])
    finally:
        tmp.unlink(missing_ok=True)


def _fetch_status(token):
    if not isinstance(token, str) or not token:
        raise ValueError("UPSTOX_SESSION_STATUS_TOKEN_REQUIRED")
    headers = {"Authorization": "Bearer " + token, "Accept": "application/json",
               "User-Agent": "IndiaTraderPaperSessionMonitor/1.0"}
    req = request.Request(STATUS_URL, headers=headers)
    with request.urlopen(req, timeout=TIMEOUT) as response:
        raw = response.read(MAX_STATUS_BYTES + 1)
    if len(raw) > MAX_STATUS_BYTES:
        raise ValueError("EXCHANGE_STATUS_OVERSIZED")
    return raw


def parse_market_status(raw, observed_at):
    """Validate the NSE exchange transition, never confuse CAS with CTS."""
    observed_at = _clock(observed_at)
    if not isinstance(raw, bytes) or len(raw) > MAX_STATUS_BYTES:
        raise ValueError("MARKET_STATUS_INVALID_BYTES")
    try:
        payload = json.loads(raw)
        data = payload["data"]
        if (not isinstance(payload, dict) or payload["status"] != "success" or
                not isinstance(data, dict) or data["exchange"] != "NSE"):
            raise ValueError("MARKET_STATUS_WRONG_EXCHANGE")
        status = data["status"]
        if status not in ("NORMAL_OPEN", "NORMAL_CLOSE", "PRE_OPEN_START",
                          "PRE_OPEN_END", "CLOSING_START", "CLOSING_END"):
            raise ValueError("MARKET_STATUS_UNKNOWN_PHASE")
        updated_ms = data["last_updated"]
        if type(updated_ms) is not int or updated_ms < 1_577_836_800_000:
            raise ValueError("MARKET_STATUS_INVALID_EPOCH")
        updated = datetime.fromtimestamp(updated_ms / 1000, IST)
        if (updated.date() != observed_at.date() or updated > observed_at +
                timedelta(seconds=5)):
            raise ValueError("MARKET_STATUS_NOT_CURRENT_SESSION")
        cas = data.get("cas_eligible_status")
        cas_status = None
        if cas is not None:
            if not isinstance(cas, dict) or cas.get("status") not in (
                    "CTS_CLOSE", "CAS_LM_START", "CAS_M_STOP", "CAS_STOP"):
                raise ValueError("MARKET_STATUS_INVALID_CAS_PHASE")
            cas_status = cas["status"]
            transition_ms = cas.get("last_updated")
            if type(transition_ms) is not int:
                raise ValueError("MARKET_STATUS_INVALID_CAS_TIME")
            transitioned = datetime.fromtimestamp(transition_ms / 1000, IST)
            if transitioned.date() != observed_at.date() or (
                    transitioned > observed_at + timedelta(seconds=5)):
                raise ValueError("MARKET_STATUS_INVALID_CAS_TIME")
        return {"status": status, "last_updated": updated.isoformat(),
                "cas_status": cas_status}
    except (KeyError, TypeError, ValueError, OverflowError, OSError) as exc:
        raise ValueError("UNVERIFIABLE_NSE_MARKET_STATUS") from exc


def _window(session):
    if not isinstance(session, dict) or session.get("kind") not in (
            "NORMAL", "SPECIAL") or session.get("source_conflict") is not False:
        raise ValueError("UNVERIFIABLE_SESSION_CALENDAR")
    opened = _stamp(session["start_at"])
    ended = _stamp(session["end_at"])
    if opened.date() != ended.date() or ended <= opened or (
            ended - opened > timedelta(hours=12)):
        raise ValueError("UNVERIFIABLE_SESSION_HOURS")
    # The paper broker only models continuous trading, not CAS/auction.
    # The NSE 2026 Muhurat notice specifies non-CAS 15:30 vs CAS 15:15.
    # For other announced specials, conservatively leave the final 15 min
    # unsupported without verified instrument-level phase data.
    if session["kind"] == "SPECIAL":
        end = min(ended, datetime.combine(
            opened.date(), NORMAL_CTS_END, IST)) if (
                session.get("security_timing_scope") == "NON_CAS_REFERENCE") else (
                ended - timedelta(minutes=15))
    else:
        end = min(ended, datetime.combine(opened.date(), NORMAL_CTS_END, IST))
    if end <= opened + timedelta(minutes=15):
        raise ValueError("SESSION_TOO_SHORT_FOR_CONTINUOUS_PAPER_EXECUTION")
    return {"date": opened.date().isoformat(),
            "kind": session["kind"], "start_at": opened.isoformat(),
            "end_at": end.isoformat(),
            "published_end_at": ended.isoformat(),
            "source": session.get("source", ""),
            "instrument_specific_approval": False}


def _observed_previous(previous, today):
    seen = (previous or {}).get("observed_session")
    if isinstance(seen, dict) and seen.get("date") == today and (
            seen.get("source") and seen.get("start_at") and seen.get("end_at")):
        return seen
    return None


def once(root=".", *, now=None, schedule=None, status_fetcher=None, token=None):
    """Refresh the public, read-only execution proof. Network is injectable."""
    now = _clock(now)
    root = Path(root)
    path = root / STATE
    previous = _read(path)
    seen = _observed_previous(previous, now.date().isoformat())
    report = {"version": 1, "at": now.isoformat(), "date": now.date().isoformat(),
              "status": "NOT_AUTHORIZED", "reason": "CALENDAR_OR_STATUS_UNAVAILABLE",
              "live_exchange_status": None, "continuous_window": None,
              "observed_session": seen, "paper_only": True,
              "orders_possible": False}
    try:
        if schedule is None:
            from .next_market_session import next_session
            schedule = next_session(root, now=now)
        if not isinstance(schedule, dict) or schedule.get("status") != "VERIFIED":
            raise ValueError("SESSION_SCHEDULE_NOT_VERIFIED")
        selected = schedule.get("session")
        if not selected or selected.get("date") != now.date().isoformat():
            raise ValueError("NO_CURRENT_NSE_SESSION")
        window = _window(selected)
        report["continuous_window"] = window
        start, end = _stamp(window["start_at"]), _stamp(window["end_at"])
        if not start <= now < end:
            raise ValueError("OUTSIDE_CONTINUOUS_NSE_CASH_WINDOW")
        if token is None:
            token = resolve_credentials(root=root, compose_dir="/run/secrets", now=now).get(
                "UPSTOX_ANALYTICS_TOKEN", "")
        if not isinstance(token, str) or not token:
            raise ValueError("UPSTOX_SESSION_STATUS_TOKEN_REQUIRED")
        raw = (status_fetcher or _fetch_status)(token)
        exchange = parse_market_status(raw, now)
        report["live_exchange_status"] = exchange["status"]
        if exchange["status"] != OPEN_STATUS or exchange["cas_status"] is not None:
            # A CAS phase, even while the main exchange status says OPEN,
            # requires instrument-specific handling unavailable in this model.
            if exchange["cas_status"] in ("CTS_CLOSE", "CAS_LM_START",
                                          "CAS_M_STOP", "CAS_STOP"):
                raise ValueError("CAS_AUCTION_NOT_EXECUTABLE")
            if exchange["status"] != OPEN_STATUS:
                raise ValueError("NSE_CONTINUOUS_MARKET_NOT_OPEN")
        report["status"], report["reason"] = "OPEN_VERIFIED", "UPSTOX_NSE_OPEN"
        report["observed_session"] = window
    except (ValueError, TypeError, KeyError, IndexError, OSError) as exc:
        # Never record API failure text/token. Failure means no new fills.
        report["reason"] = str(exc) if str(exc).startswith((
            "SESSION_", "NO_CURRENT_", "OUTSIDE_", "NSE_", "CAS_",
            "UNVERIFIABLE_", "UPSTOX_")) else "MARKET_STATUS_UNAVAILABLE"
    _write(path, report)
    return report


def current_window(day, *, root=".", now=None):
    """Evidence-backed continuous-trading window, never unverified future."""
    if not isinstance(day, date):
        return None
    record = _read(Path(root) / STATE)
    # Sample wall time after reading the shared file. A watcher may atomically
    # publish a newer heartbeat between a caller's clock sample and this read,
    # which otherwise makes valid open-session evidence appear future-dated.
    clock = _clock(now)
    if day != clock.date():
        return None
    if not record or record.get("date") != day.isoformat() or (
            record.get("paper_only") is not True or
            record.get("orders_possible") is not False):
        return None
    window = record.get("continuous_window")
    if not isinstance(window, dict) or window.get("date") != day.isoformat():
        return None
    try:
        start, end = _stamp(window["start_at"]), _stamp(window["end_at"])
        update = _stamp(record["at"])
        age = (clock - update).total_seconds()
    except (ValueError, TypeError, KeyError):
        return None
    if (record.get("status") == "OPEN_VERIFIED" and
            0 <= age <= PROOF_TTL_SECONDS and start <= clock < end and
            window.get("kind") in ("NORMAL", "SPECIAL")):
        return window
    return None


def observed_session_day(day, *, root=".", now=None):
    """After close, allow EOD accounting only for a witnessed NSE cash day."""
    clock = _clock(now)
    if day != clock.date():
        return False
    record = _read(Path(root) / STATE)
    if not record or record.get("date") != day.isoformat():
        return False
    seen = record.get("observed_session")
    if not isinstance(seen, dict) or seen.get("date") != day.isoformat() or (
            seen.get("kind") not in ("NORMAL", "SPECIAL")):
        return False
    try:
        end = _stamp(seen["end_at"])
        if end.date() != day or clock < end:
            return False
        return True
    except (ValueError, TypeError, KeyError):
        return False


def watcher_health(root=".", *, now=None, max_age_seconds=75):
    """Process-liveness health only; NOT permission for a paper trade.

    The market can be closed, pre-open, or in outage while the watcher itself
    remains healthy. Trading readiness stays strictly in current_window().
    """
    clock = _clock(now)
    record = _read(Path(root) / STATE)
    if not isinstance(record, dict):
        raise ValueError("SESSION_WATCHER_HEARTBEAT_MISSING")
    try:
        at = _stamp(record["at"])
        age = (clock - at).total_seconds()
    except (ValueError, TypeError, KeyError, OverflowError) as exc:
        raise ValueError("SESSION_WATCHER_HEARTBEAT_INVALID") from exc
    if (record.get("date") != clock.date().isoformat() or
            record.get("paper_only") is not True or
            record.get("orders_possible") is not False or
            not 0 <= age <= max_age_seconds):
        raise ValueError("SESSION_WATCHER_HEARTBEAT_STALE_OR_INVALID")
    return {
        "status": "SESSION_WATCHER_ALIVE",
        "liveness": "ALIVE",
        "last_observed_at": at.isoformat(),
        "age_seconds": round(age, 2),
        "continuous_window_verified": bool(current_window(
            clock.date(), root=root, now=clock)),
        "paper_only": True,
        "orders_possible": False,
    }


def main(argv=None):
    p = argparse.ArgumentParser(prog="python -m india_trader session-runtime",
                                description="Read-only, fail-closed NSE cash execution status")
    p.add_argument("command", choices=("once", "run", "status", "health"))
    p.add_argument("--root", default=".")
    p.add_argument("--interval", type=int, default=15)
    args = p.parse_args(argv)
    if not 5 <= args.interval <= 120:
        p.error("interval must be 5–120 seconds")
    if args.command == "health":
        try:
            print(json.dumps(watcher_health(args.root), allow_nan=False))
            return 0
        except (ValueError, TypeError, OSError):
            print(json.dumps({"status": "SESSION_WATCHER_UNHEALTHY",
                              "paper_only": True, "orders_possible": False}))
            return 2
    if args.command == "status":
        saved = _read(Path(args.root) / STATE)
        print(json.dumps(saved or {"status": "UNAVAILABLE", "orders_possible": False}))
        return 0 if saved and current_window(datetime.now(IST).date(),
                                               root=args.root) else 2
    try:
        while True:
            try:
                result = once(args.root)
            except (OSError, ValueError, TypeError) as exc:
                # A failed status write never authorizes a session. Keep the
                # watcher alive so a transient Windows lock can recover on
                # the next poll; the saved proof expires independently.
                result = {"status": "UNAVAILABLE", "reason": type(exc).__name__,
                          "paper_only": True, "orders_possible": False}
            print(json.dumps(result, allow_nan=False), flush=True)
            if args.command == "once":
                return 0 if result["status"] == "OPEN_VERIFIED" else 2
            time_module.sleep(args.interval)
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
