"""Full-only Upstox V3 rotation on one connection; no real-money API.

The subscription control plane is serialized in the existing read-only
supervisor thread. A 2,000-key Full window is active at a time; held positions
and pending exits stay pinned across windows. Rotating other keys creates
unavoidable observation gaps, which are reported rather than concealed.
"""
from __future__ import annotations

import time
from threading import Lock

from .core import DataError
from .market_streams import ReadOnlyStreamSupervisor, parse_upstox_message
from .market_data_manager import _clock
from .full_rotation_plan import FULL_CAPACITY, make_pages, transition

WIRE_CHUNK = 200


class FullRotationSupervisor(ReadOnlyStreamSupervisor):
    def __init__(self, master, pinned, on_quote, on_status=None, *,
                 on_rotation=None, on_transition=None, dwell_seconds=30.0, credentials=None,
                 now=None, audit_path=None):
        if not 5 <= dwell_seconds <= 300:
            raise DataError("rotation dwell must be between 5 and 300 seconds")
        self.master = dict(master)
        self.plan = make_pages(self.master, pinned)
        super().__init__(self.plan.pages[0], on_quote, on_status,
                         credentials=credentials, now=now, audit_path=audit_path)
        self.on_rotation = on_rotation or (lambda info: None)
        self.on_transition = on_transition or (lambda phase, symbols: None)
        self.dwell_seconds = dwell_seconds
        self._rotation_lock = Lock()
        self._page = 0
        self._active_symbols = tuple(self.plan.pages[0])
        self._active_identities = self._identity_map(self._active_symbols)
        self._last_rotation = time.monotonic()
        self._dirty_priority = False

    def _identity_map(self, symbols):
        return {"NSE_EQ|" + self.master[ticker]: ticker for ticker in symbols}

    def _message(self, provider, message, identities):
        """High-volume quotes: validate every row, audit state transitions only.

        The legacy supervisor appends one disk audit per tick; a 2,000-name
        rotating feed must not stall its socket on thousands of log writes.
        """
        if provider != "UPSTOX" or self._active_provider not in (None, "UPSTOX"):
            return
        now = _clock(self.now)
        try:
            rows = parse_upstox_message(message, identities, now,
                                        ignore_invalid_quotes=True)
        except (DataError, TypeError, ValueError, KeyError):
            return
        if rows:
            self._last_tick = now
            self._had_quote = True
            self.manager.health.record("UPSTOX", "OK", now)
        for row in rows:
            try:
                self.on_quote(row)
            except (OSError, ValueError, TypeError, OverflowError, RuntimeError) as exc:
                # A protective quote persistence/crossing failure must never
                # leave a stale CONNECTED socket feeding old executable data.
                # Disconnect first even if the status/audit disk is also bad.
                self._disconnected.set()
                self.manager.health.record("UPSTOX", "FAILED", now, "INVALID_DATA")
                try:
                    self.manager._audit({"at": now.isoformat(),
                        "kind": "stream_pipeline_error", "provider": "UPSTOX",
                        "error_type": type(exc).__name__})
                except (OSError, ValueError):
                    pass
                try:
                    self._status("UPSTOX", "DISCONNECTED", "PROTECTIVE_PIPELINE_FAILED")
                except (OSError, ValueError):
                    # An audit-file failure must not prevent socket teardown.
                    pass
                return

    def _identity_snapshot(self):
        # The current NIFTY 500 plan has one immutable subscription page.
        # Avoid copying roughly 500 instrument mappings for every packet.
        if len(self.plan.pages) == 1:
            return self._active_identities
        with self._rotation_lock:
            return dict(self._active_identities)

    def set_pinned(self, pinned):
        """Update protected/qualified priority without replacing the socket."""
        plan = make_pages(self.master, pinned)
        with self._rotation_lock:
            if plan.pinned != self.plan.pinned:
                self.plan = plan
                self._dirty_priority = True
                return True
        return False

    def _report(self, state):
        with self._rotation_lock:
            page = self._page
            plan = self.plan
            active = self._active_symbols
        self.on_rotation({
            "status": state, "page": page + 1, "pages": len(plan.pages),
            "active": active, "pinned": plan.pinned,
            "universe": plan.universe_size, "capacity": FULL_CAPACITY,
            "read_only": True, "orders_possible": False,
        })

    def _upstox_socket(self):
        token = self.credentials.get("UPSTOX_ANALYTICS_TOKEN", "").strip()
        if not token:
            raise DataError("Upstox data-only credential unavailable")
        import upstox_client  # optional official SDK
        config = upstox_client.Configuration()
        config.access_token = token
        with self._rotation_lock:
            self._page = 0
            self._active_symbols = self.plan.pages[0]
            self._active_identities = self._identity_map(self._active_symbols)
            self._last_rotation = time.monotonic()
            self._dirty_priority = False
            keys = list(self._active_identities)
        socket = upstox_client.MarketDataStreamerV3(
            upstox_client.ApiClient(config), instrumentKeys=keys, mode="full")
        socket.auto_reconnect(False)
        socket.on("message", lambda packet: self._message(
            "UPSTOX", packet, self._identity_snapshot()))
        socket.on("open", lambda: self._opened())
        socket.on("error", lambda error=None, *_: self._socket_error("UPSTOX", error))
        socket.on("close", lambda *_: self._socket_closed("UPSTOX"))
        return socket

    def _opened(self):
        self._status("UPSTOX", "CONNECTED")
        # The SDK sent initial subscriptions before this callback. We only
        # measure first observed depth from this point, not an acknowledgement.
        self.on_transition("BEGIN", self._active_symbols)
        self.on_transition("SENT", self._active_symbols)
        self._report("SUBSCRIPTION_REQUESTED")

    def _fyers_socket(self):
        # A small FYERS socket cannot silently stand in for full NSE coverage.
        # The existing paper market-data manager can still perform its
        # independent, validated REST fallback for individual positions.
        raise DataError("no FYERS full-universe equivalent configured")

    @staticmethod
    def _chunks(values):
        for start in range(0, len(values), WIRE_CHUNK):
            yield values[start:start + WIRE_CHUNK]

    def _sync_subscriptions(self):
        """Run from the sole socket-owner loop, not a UI or scanner thread."""
        if (self._active_provider != "UPSTOX" or not self._connected.is_set()
                or self._socket is None or self._disconnected.is_set()):
            return
        with self._rotation_lock:
            old_page = self._page
            old_symbols = self._active_symbols
            elapsed = time.monotonic() - self._last_rotation
            if not self._dirty_priority and (
                    len(self.plan.pages) == 1 or elapsed < self.dwell_seconds):
                return
            next_page = (old_page if self._dirty_priority else
                         (old_page + 1) % len(self.plan.pages))
            next_page %= len(self.plan.pages)
            wanted = self.plan.pages[next_page]
            remove, add = transition(old_symbols, wanted, self.master)
            self._page = next_page
            self._dirty_priority = False
            if not remove and not add:
                # A protected-slot priority change on the single NIFTY 500
                # page only reorders names; its subscribed identities stay
                # identical. Do not emit a phantom rotation or reset observed
                # first-quote counts/latency while the socket is still live.
                self._active_symbols = wanted
                self._last_rotation = time.monotonic()
                return
            # Invalidate removed keys *before* unsubscribing, so late packets
            # cannot be treated as observations of the next slice.
            allowed = self._identity_map(wanted)
            self._active_identities = {
                key: ticker for key, ticker in self._active_identities.items()
                if ticker in wanted}
        try:
            # Old page first-quote timers must be revoked whenever those
            # instruments leave Full mode. Acknowledge only SDK command sends,
            # never falsely claim a provider subscription acknowledgement.
            self.on_transition("REVOKE", tuple(s for s in old_symbols if s not in wanted))
            self.on_transition("BEGIN", tuple(s for s in wanted if s not in old_symbols))
            for chunk in self._chunks(remove):
                self._socket.unsubscribe(list(chunk))
            for chunk in self._chunks(add):
                # The SDK can deliver a new Full snapshot synchronously with
                # subscribe(). Install exact key mappings BEFORE the call so
                # an early protected-position tick is not discarded.
                with self._rotation_lock:
                    self._active_identities.update(
                        (key, allowed[key]) for key in chunk)
                self._socket.subscribe(list(chunk), "full")
            self.on_transition("SENT", tuple(s for s in wanted if s not in old_symbols))
            with self._rotation_lock:
                self._active_identities = allowed
                self._active_symbols = wanted
                self._last_rotation = time.monotonic()
            self._report("SUBSCRIPTION_REQUESTED")
        except Exception:
            self.on_transition("FAILED", tuple(s for s in wanted if s not in old_symbols))
            with self._rotation_lock:
                self._active_identities = {}
                self._active_symbols = ()
            self._status("UPSTOX", "DISCONNECTED", "ROTATION_SUBSCRIPTION_FAILED")
            self._disconnected.set()
            self._report("DEGRADED_SUBSCRIPTION_UNCONFIRMED")
