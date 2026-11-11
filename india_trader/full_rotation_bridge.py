"""Single Upstox Full-only NIFTY 500 data feed (PAPER DATA ONLY).

Subscribe to the verified official NIFTY 500 constituents on ONE Full-mode
page, without rotating through the broader NSE EQ master. Protection priority,
paper portfolios and strategy selection are otherwise unchanged. A missing or
stale official index list fails closed rather than subscribing to all NSE.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys
from threading import Thread
import time

from .core import IST, DataError, symbol
from .market_engine import _read_state, EngineError
from .market_scanner import session as nse_session
from .provider_credentials import resolve_credentials
from .full_rotation_plan import FULL_CAPACITY, make_pages
from .full_rotation_stream import FullRotationSupervisor
from .full_rotation_cache import FullRotationCache, read_rotation_snapshot
from .stream_cache import (
    StreamQuoteCache, read_snapshot as read_depth_snapshot,
    fresh_quote as fresh_depth_quote)
from .stream_latency import StreamLatencyTelemetry, read_latency
from .nifty500_universe import nifty500_status
from .nifty500_universe import load_nifty500_master

PROTECTED_CAPACITY = 1000
ENTRY_WATCH_CAPACITY = 64
STATE_LIMIT = 5_000_000


def _timestamp(value):
    if not isinstance(value, str):
        raise DataError("paper position missing reliable FIFO timestamp")
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise DataError("paper FIFO timestamp invalid") from exc
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise DataError("paper FIFO timestamp must have timezone")
    return dt.astimezone(timezone.utc)


def _ledger(path, *, strategy=None):
    if not path.exists():
        return {}
    if path.is_symlink() or not path.is_file() or path.stat().st_size > STATE_LIMIT:
        raise DataError("invalid protected paper ledger path")
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError) as exc:
        raise DataError("protected paper ledger cannot be read") from exc
    if (not isinstance(doc, dict) or doc.get("mode") != "PAPER_ONLY" or
            doc.get("orders_possible") is not False or
            not isinstance(doc.get("positions"), list) or
            not isinstance(doc.get("orders"), list)):
        raise DataError("protected paper ledger identity invalid")
    if strategy and (doc.get("portfolio_id") != "overnight-" + strategy or
                     doc.get("overnight_strategy") != strategy or
                     doc.get("account_kind") != "OVERNIGHT_PAPER"):
        raise DataError("strategy account identity mismatch")
    return doc


def priority_from_portfolios(root, master, now, *, protected_limit=PROTECTED_CAPACITY,
                             index_only=False):
    """Recompute FIRST-BOUGHT/FIRST-PROTECTED FIFO across all three ledgers.

    Each ticker consumes one Full slot regardless of how many isolated paper
    strategies hold it. Expired positions disappear when fully sold. A pending
    partial SELL stays pinned until the order is terminal; no owner is inferred
    from stale research or account-independent watchlists.
    """
    root = Path(root)
    directory = root / "trader/state"
    ledgers = [_ledger(directory / "paper-lifecycle.json")]
    for strategy in ("swing", "positional"):
        ledgers.append(_ledger(directory / "overnight" / strategy / "ledger.json",
                               strategy=strategy))
    earliest = {}
    pending_buy = []
    outside_index = set()

    def mapped(ticker, *, protective):
        if not isinstance(ticker, str):
            raise DataError("invalid paper ticker in protection ledger")
        if ticker in master:
            return True
        if not index_only:
            raise DataError("paper ticker missing from NSE master")
        # Restrict this socket only; independent protective monitoring still
        # evaluates legacy/off-index positions through fresh broker data.
        try:
            if symbol(ticker, "NSE") != ticker:
                raise DataError("invalid off-index NSE paper ticker")
        except ValueError as exc:
            raise DataError("invalid off-index NSE paper ticker") from exc
        if protective:
            outside_index.add(ticker)
        return False
    for ledger in ledgers:
        for position in ledger.get("positions", []):
            if not isinstance(position, dict):
                raise DataError("invalid protected paper position")
            ticker = position.get("ticker")
            if (type(position.get("quantity")) is not int or
                    position["quantity"] <= 0):
                raise DataError("invalid held paper position quantity")
            included = mapped(ticker, protective=True)
            stamp = _timestamp(position.get("opened_at"))
            if not included:
                continue
            earliest[ticker] = min(earliest.get(ticker, stamp), stamp)
        for order in ledger.get("orders", []):
            if not isinstance(order, dict):
                raise DataError("invalid paper order in protection ledger")
            if order.get("status") not in ("PENDING", "PARTIAL"):
                continue
            ticker = order.get("ticker")
            included = mapped(ticker, protective=order.get("side") == "SELL")
            if not included:
                continue
            if order.get("side") == "SELL":
                # A partially filled exit remains protected even if its
                # original position has just been reconciled to zero.
                stamp = _timestamp(order.get("submitted_at"))
                earliest[ticker] = min(earliest.get(ticker, stamp), stamp)
            elif order.get("side") == "BUY" and ticker not in pending_buy:
                pending_buy.append(ticker)
        for batch in ledger.get("overnight_batches", []):
            if not isinstance(batch, dict):
                raise DataError("invalid overnight staged batch")
            if (batch.get("status") == "STAGED" and
                    batch.get("execution_model") == "NEXT_SESSION_INTRADAY_PAPER"):
                for action in batch.get("actions", []):
                    if isinstance(action, dict) and action.get("side") == "BUY":
                        ticker = action.get("ticker")
                        if not mapped(ticker, protective=False):
                            continue
                        if ticker not in pending_buy:
                            pending_buy.append(ticker)
    first_bought = tuple(sorted(earliest, key=lambda x: (earliest[x], x)))
    protected = first_bought[:protected_limit]
    overflow = first_bought[protected_limit:]
    # Pending entry and qualified scanner candidates must have continuously
    # available depth while awaiting BUY, but do not steal FIFO held slots.
    candidates = []
    try:
        state = _read_state(directory / "market-engine.json")
        if state.get("day") == now.date().isoformat():
            candidates = sorted(s for s in state.get("candidates", ())
                                if isinstance(s, str) and s in master)
    except (EngineError, OSError, ValueError, TypeError, KeyError):
        pass
    watches = []
    for ticker in pending_buy + candidates:
        if ticker not in protected and ticker not in overflow and ticker not in watches:
            watches.append(ticker)
        if len(watches) >= ENTRY_WATCH_CAPACITY:
            break
    pins = tuple(protected) + tuple(watches)
    # Overflow is explicitly NOT protected, but receives early rotation order.
    # This never allows a new candidate to evict an older held position.
    ordered_master = {s: master[s] for s in
                      tuple(overflow) + tuple(master)}
    return {"pins": pins, "protected": tuple(protected),
            "overflow": tuple(overflow), "entry_watches": tuple(watches),
            "held_tickers": len(first_bought) + len(outside_index),
            "unprotected_outside_index": len(outside_index),
            "ordered_master": ordered_master,
            "protected_capacity": protected_limit,
            "protection_degraded": bool(overflow or outside_index),
            "orders_possible": False, "paper_only": True}


class FullRotationBridge:
    """Reconciliation worker; never starts more than one Upstox connection."""

    def __init__(self, root=".", *, now=None, credentials=None, dwell_seconds=30.0,
                 supervisor_factory=FullRotationSupervisor):
        if not 5 <= dwell_seconds <= 300:
            raise ValueError("Full rotation dwell must be 5..300 seconds")
        self.root = Path(root)
        self.folder = self.root / "trader/state"
        self.now = now or (lambda: datetime.now(IST))
        self.dynamic_credentials = credentials is None
        self.credentials = dict(credentials or {})
        self.dwell_seconds = dwell_seconds
        self.full_cache = FullRotationCache(self.folder / "market-full-rotation.json",
                                            now=self.now)
        self.depth_cache = StreamQuoteCache(self.folder / "market-stream-quotes.json",
                                            now=self.now)
        self.latency = StreamLatencyTelemetry(self.folder / "market-stream-latency.json",
                                              now=self.now)
        self.supervisor_factory = supervisor_factory
        self.supervisor = None
        self.thread = None
        self._master_signature = None
        self._master = {}
        self._master_day = None
        self._next_source_retry = 0.0
        self._active_signature = None
        self._pinned = ()
        self._last_idle = None
        self._last_idle_heartbeat = None

    def _master_map(self):
        # All strategies share only the same current official NIFTY 500 list.
        # Never load or widen to the old NSE EQ universe.
        today = self.now().astimezone(IST)
        # Read the verified daily cache on every reconciliation. NSE index
        # membership can be corrected by the refresh worker *within* an IST
        # day; memoizing by date kept removed symbols subscribed and missed
        # new constituents until midnight. The loader serves current cached
        # JSON without an HTTP call when the source is already verified.
        if time.monotonic() < self._next_source_retry:
            raise DataError("NIFTY 500 source retry backoff active")
        try:
            parsed = load_nifty500_master(self.root, now=today)
            if len(make_pages(parsed).pages) != 1:
                raise DataError("NIFTY 500 must fit in one Full-mode subscription")
        except (OSError, DataError, ValueError, TypeError):
            self._next_source_retry = time.monotonic() + 300
            raise
        signature = hashlib.sha256(
            json.dumps(parsed, sort_keys=True).encode("utf-8")).hexdigest()
        self._master_signature, self._master = signature, parsed
        self._master_day = today.date()
        self._next_source_retry = 0.0
        return parsed

    def _quote(self, quote):
        # Capture callback arrival before protective disk persistence. The
        # advisory latency measurement must not include our own cache writes.
        arrived_at = self.now()
        arrived_tick = time.monotonic()
        # CRITICAL SAFETY: persist protective position book/depth triggers
        # BEFORE any optional research or UI telemetry cache. NIFTY 500
        # snapshot I/O failure must never suppress a valid protective quote.
        if quote.get("bid") is not None and quote.get("ask") is not None:
            self.depth_cache.on_quote(quote)
        try:
            self.latency.on_quote(quote, received=arrived_at,
                                  arrival_tick=arrived_tick)
        except Exception:
            # Telemetry is advisory; its failure cannot tear down the
            # protective stream or reset fresh depth for held positions.
            pass
        for advisory in (self.full_cache.on_quote,):
            try:
                advisory(quote)
            except Exception:
                # Research and telemetry are non-executable. Fail the
                # individual observation without losing protective routing.
                continue

    def _status(self, event):
        self.full_cache.on_stream_status(event)
        self.depth_cache.on_status(event)
        self.latency.on_status(event)

    def _transition(self, phase, symbols):
        self.latency.mode_event(phase, symbols)

    def _rotation(self, event):
        self.full_cache.on_rotation(event)

    def _stop(self):
        if self.supervisor:
            self.supervisor.stop()
        if self.thread:
            self.thread.join(timeout=5)
            if self.thread.is_alive():
                return False
        self.supervisor = self.thread = None
        self._active_signature = None
        self._pinned = ()
        return True

    def _idle(self, reason):
        if not self._stop():
            reason = "UNAVAILABLE"
        # The dashboard requires a recent process heartbeat even when closed.
        # Refresh status without reconnecting or creating fictitious quotes.
        # A 30s heartbeat stays below the 90s snapshot freshness threshold.
        tick = time.monotonic()
        heartbeat_due = (self._last_idle_heartbeat is None or
                         tick - self._last_idle_heartbeat >= 30)
        if reason != self._last_idle or heartbeat_due:
            self.full_cache.set_status(reason)
            if reason != self._last_idle:
                self.depth_cache.reset(status=reason)
                self.latency.on_status({"provider": "ALL", "status": "DISCONNECTED"})
            self._last_idle = reason
            self._last_idle_heartbeat = tick

    def sync(self):
        now = self.now().astimezone(IST)
        window = nse_session(now.date(), root=self.root, now=now)
        session_live = bool(window and window[0] <= now.time() < window[1])
        if not session_live:
            self._idle("MARKET_CLOSED")
            return
        self._last_idle = None
        self._last_idle_heartbeat = None
        if self.dynamic_credentials:
            self.credentials = resolve_credentials(
                root=self.root, compose_dir="/run/secrets", now=now)
        if not self.credentials.get("UPSTOX_ANALYTICS_TOKEN"):
            self._idle("UNAVAILABLE")
            return
        try:
            master = self._master_map()
            selection = priority_from_portfolios(
                self.root, master, now, index_only=True)
            pins = selection["pins"]
            plan = make_pages(selection["ordered_master"], pins)
        except (OSError, DataError, ValueError, TypeError, KeyError):
            self._idle("UNAVAILABLE")
            return
        current = (self._master_signature, hashlib.sha256(
            self.credentials["UPSTOX_ANALYTICS_TOKEN"].encode("utf-8")).hexdigest())
        if (self.supervisor is not None and self.thread is not None and
                self.thread.is_alive() and current == self._active_signature):
            if pins != self._pinned:
                self.depth_cache.configure_symbols(pins)
                self.supervisor.set_pinned(pins)
                self._pinned = pins
            # Refresh FIFO/overflow details without rotating protected keys.
            self.full_cache.set_protection(selection)
            return
        if not self._stop():
            self._idle("UNAVAILABLE")
            return
        self.full_cache.set_status("CONNECTING", universe=len(master))
        self.full_cache.set_protection(selection)
        self.depth_cache.reset(pins, status="CONNECTING")
        self.supervisor = self.supervisor_factory(
            selection["ordered_master"], pins, self._quote, self._status,
            on_rotation=self._rotation, on_transition=self._transition,
            dwell_seconds=self.dwell_seconds, credentials=self.credentials)
        self._pinned = pins
        self._active_signature = current
        self.thread = Thread(target=self.supervisor.run, daemon=True)
        self.thread.start()

    def stop(self):
        if self._stop():
            self._idle("UNAVAILABLE")


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Read-only single-page Upstox Full stream for official NIFTY 500")
    parser.add_argument("command", choices=("run", "once", "status", "health"))
    parser.add_argument("--root", default=".")
    parser.add_argument("--interval", type=float, default=2)
    parser.add_argument("--dwell", type=float, default=30)
    args = parser.parse_args(argv)
    if not 0.5 <= args.interval <= 30 or not 5 <= args.dwell <= 300:
        parser.error("interval must be 0.5..30; dwell must be 5..300")
    root = Path(args.root)
    now = datetime.now(IST)
    if args.command in ("status", "health"):
        snap = read_rotation_snapshot(
            root / "trader/state/market-full-rotation.json", now=now)
        latency = read_latency(root / "trader/state/market-stream-latency.json", now=now)
        bounds = nse_session(now.date(), root=root, now=now)
        live = bool(bounds and bounds[0] <= now.time() < bounds[1])
        # Socket health is operational liveness. A portfolio beyond the
        # protected FIFO capacity is a separate *protection* warning and
        # must never cause the still-running 1,000 pinned stocks to drop.
        # A closed exchange is not evidence that this worker is alive.
        # Require a recently written worker snapshot even off-session;
        # only then does an idle MARKET_CLOSED state count as healthy.
        ready = bool(snap) and (not live or bool(
            snap["status"] == "CONNECTED" and
            snap["provider"] == "UPSTOX" and
            snap["received_this_page"] > 0))
        depth_path = root / "trader/state/market-stream-quotes.json"
        depth = read_depth_snapshot(depth_path) if live else None
        pinned_protected = (snap["pinned"][:snap["protected"]]
                            if snap else [])
        protected_fresh = sum(
            fresh_depth_quote(depth_path, ticker, now, snapshot=depth) is not None
            for ticker in pinned_protected) if depth and live else 0
        protection_status = (
            "OFF_SESSION" if not live else
            "DEGRADED_OUTSIDE_NIFTY500" if snap and
            snap.get("unprotected_outside_index", 0) else
            "DEGRADED_FIFO_OVERFLOW" if snap and snap["protected_overflow"] else
            "DEGRADED_MISSING_FRESH_DEPTH" if
            protected_fresh < len(pinned_protected) else "OK")
        status = {"status": "HEALTHY" if ready else "DEGRADED",
                  "market_session": "ACTIVE" if live else "CLOSED",
                  "page": snap.get("page") if snap else None,
                  "page_count": snap.get("pages") if snap else None,
                  "universe": snap.get("universe", 0) if snap else 0,
                  "universe_refresh": nifty500_status(root, now=now)["status"],
                  "current_page_requested": len(snap["active"]) if snap else 0,
                  "observed_current_page": snap.get("received_this_page", 0) if snap else 0,
                  "protected": snap.get("protected", 0) if snap else 0,
                  "protected_fresh_depth": protected_fresh,
                  "protection_status": protection_status,
                  "protected_overflow": snap.get("protected_overflow", 0) if snap else 0,
                  "unprotected_outside_index": snap.get("unprotected_outside_index", 0)
                  if snap else 0,
                  "latency_status": latency.get("status") if latency else "UNAVAILABLE",
                  "whole_universe_simultaneous": False,
                  "paper_only": True, "orders_possible": False}
        print(json.dumps(status, separators=(",", ":")))
        return 0 if args.command == "status" or ready else 2
    bridge = FullRotationBridge(root, dwell_seconds=args.dwell)
    try:
        while True:
            bridge.sync()
            if args.command == "once":
                return 0
            time.sleep(args.interval)
    except KeyboardInterrupt:
        return 0
    finally:
        bridge.stop()


if __name__ == "__main__":
    raise SystemExit(main())
