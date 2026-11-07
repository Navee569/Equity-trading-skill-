"""Upstox V3 mixed-mode universe feed; read-only and paper-execution independent.

A SINGLE Upstox connection watches <= 2,000 distinct NSE EQ keys. The initial
subscription is LTPC; protected/qualified symbols are promoted with change_mode
(full), then demoted with change_mode(ltpc). There is no broker-order API.
FYERS failover is deliberately limited to the <= 100 high-priority full symbols;
it must never be represented as full-universe LTPC coverage.
"""
from __future__ import annotations

from threading import Lock

from .core import DataError
from .market_streams import ReadOnlyStreamSupervisor

MAX_MIXED = 2000
MAX_FULL = 100
MAX_UPSTOX_KEYS_PER_CHANGE = 100


def subscription_plan(universe, priority, *, max_total=MAX_MIXED,
                      max_full=MAX_FULL):
    """Build a deterministic, priority-safe plan using exact NSE_EQ|ISIN keys.

    Each symbol occurs exactly once across LTPC + full. A full symbol consumes
    one of the combined 2,000 slots, not a slot in addition to them.
    """
    if not 1 <= max_total <= MAX_MIXED or not 1 <= max_full <= MAX_FULL:
        raise DataError("invalid Upstox mixed-mode capacity")
    if not isinstance(universe, dict):
        raise DataError("universe must map NSE tickers to verified ISINs")
    import re
    master = {}
    for ticker, isin in universe.items():
        if (not isinstance(ticker, str) or not ticker.endswith(".NS") or
                not isinstance(isin, str) or
                not re.fullmatch(r"IN[A-Z0-9]{10}", isin)):
            raise DataError("invalid canonical NSE universe record")
        if isin in master.values():
            raise DataError("duplicate NSE ISIN in subscription master")
        master[ticker] = isin
    promoted = list(dict.fromkeys(priority))
    if any(p not in master for p in promoted):
        # Do not silently claim a held position is receiving live protection.
        raise DataError("priority symbol missing verified NSE instrument mapping")
    if len(promoted) > max_full:
        raise DataError("full-mode capacity exceeded for protected and qualified symbols")
    # Choose protected keys first when the master exceeds 2,000, then
    # preserve canonical master order for the resulting subscription set.
    # Changing only the full-mode shortlist must not change subscription
    # ordering or force the expensive WebSocket to reconnect.
    ordered = list(promoted) + [s for s in master if s not in promoted]
    selected = set(ordered[:max_total])
    covered = [s for s in master if s in selected]
    full = promoted
    ltpc = [s for s in covered if s not in full]
    keys = {s: "NSE_EQ|" + master[s] for s in covered}
    return {"symbols": tuple(covered), "full": tuple(full),
            "ltpc": tuple(ltpc), "instrument_keys": keys,
            "requested": len(master), "covered": len(covered),
            "excluded": max(0, len(master) - len(covered)),
            "paper_only": True, "orders_possible": False}


class HybridStreamSupervisor(ReadOnlyStreamSupervisor):
    """Reuse watchdog, quote normalization, reconnects and provider health.

    All SDK mode changes are serialized on the supervisor's run loop, never
    made from an unrelated scanner or UI thread.
    """

    def __init__(self, symbols, on_quote, on_status=None, *,
                 full_symbols=(), instrument_keys=None, **kwargs):
        super().__init__(symbols, on_quote, on_status, **kwargs)
        if len(self.symbols) > MAX_MIXED:
            raise DataError("Upstox mixed-mode connection exceeds 2,000 keys")
        self._keys = dict(instrument_keys or {})
        if set(self._keys) != set(self.symbols) or len(set(self._keys.values())) != len(self._keys):
            raise DataError("mixed-mode instrument mapping must be complete and unique")
        if any(not key.startswith("NSE_EQ|IN") for key in self._keys.values()):
            raise DataError("mixed-mode instruments must be NSE cash equities")
        self._mode_lock = Lock()
        self._desired_full = set()
        self._applied_full = set()
        self.set_full_symbols(full_symbols)

    def set_full_symbols(self, symbols):
        desired = set(symbols)
        if (len(desired) > MAX_FULL or not desired.issubset(self.symbols) or
                any(not isinstance(s, str) for s in desired)):
            raise DataError("invalid full-mode subscription priority")
        with self._mode_lock:
            changed = desired != self._desired_full
            self._desired_full = desired
        if changed and self._active_provider == "FYERS":
            # Rebuild only the fallback small socket; never pretend it covers
            # the other LTPC-only instruments.
            self._disconnected.set()

    @staticmethod
    def _chunks(items):
        values = list(items)
        for start in range(0, len(values), MAX_UPSTOX_KEYS_PER_CHANGE):
            yield values[start:start + MAX_UPSTOX_KEYS_PER_CHANGE]

    def _sync_modes(self):
        if (self._active_provider != "UPSTOX" or not self._connected.is_set()
                or self._socket is None or self._disconnected.is_set()):
            return
        with self._mode_lock:
            lower = sorted(self._applied_full - self._desired_full)
            raise_keys = sorted(self._desired_full - self._applied_full)
            try:
                for batch in self._chunks(lower):
                    self._socket.change_mode([self._keys[s] for s in batch], "ltpc")
                    self._applied_full.difference_update(batch)
                for batch in self._chunks(raise_keys):
                    self._socket.change_mode([self._keys[s] for s in batch], "full")
                    self._applied_full.update(batch)
            except Exception:
                # Any uncertain mode state requires a fresh subscription;
                # a quote without executable depth remains non-executable.
                self._socket_error("UPSTOX", {"code": "MODE_CHANGE_FAILED"})
                self._disconnected.set()

    def _upstox_socket(self):
        token = self.credentials.get("UPSTOX_ANALYTICS_TOKEN", "").strip()
        if not token:
            raise DataError("Upstox analytics credential unavailable")
        import upstox_client
        cfg = upstox_client.Configuration()
        cfg.access_token = token
        identities = {key: ticker for ticker, key in self._keys.items()}
        with self._mode_lock:
            self._applied_full.clear()
        sock = upstox_client.MarketDataStreamerV3(
            upstox_client.ApiClient(cfg), instrumentKeys=list(identities),
            mode="ltpc")
        sock.auto_reconnect(False)
        sock.on("message", lambda msg: self._message("UPSTOX", msg, identities))
        sock.on("open", lambda: self._status("UPSTOX", "CONNECTED"))
        sock.on("error", lambda error=None, *_: self._socket_error("UPSTOX", error))
        sock.on("close", lambda *_: self._socket_closed("UPSTOX"))
        return sock

    def _fyers_socket(self):
        from fyers_apiv3.FyersWebsocket import data_ws
        with self._mode_lock:
            wanted = sorted(self._desired_full)
        if not wanted:
            raise DataError("FYERS fallback has no full-depth priority symbols")
        if len(wanted) > MAX_FULL:
            raise DataError("FYERS fallback symbol capacity exceeded")
        app_id = self.credentials.get("FYERS_APP_ID", "").strip()
        token = self.credentials.get("FYERS_ACCESS_TOKEN", "").strip()
        if not app_id or not token:
            raise DataError("FYERS market data token unavailable")
        identities = {"NSE:" + s[:-3] + "-EQ": s for s in wanted}
        socket = None

        def connected():
            self._status("FYERS", "CONNECTED")
            socket.subscribe(symbols=list(identities), data_type="SymbolUpdate")
            socket.keep_running()

        socket = data_ws.FyersDataSocket(
            access_token=app_id + ":" + token, log_path="", litemode=False,
            write_to_file=False, reconnect=False, on_connect=connected,
            on_message=lambda msg: self._message("FYERS", msg, identities),
            on_error=lambda error=None, *_: self._socket_error("FYERS", error),
            on_close=lambda *_: self._socket_closed("FYERS"))
        return socket
