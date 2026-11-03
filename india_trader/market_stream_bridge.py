"""Follow the scanner shortlist with one read-only broker quote socket."""
from __future__ import annotations

from datetime import datetime, time
import hashlib
import json
from pathlib import Path
from threading import Thread

from .core import IST
from .market_engine import _read_state, EngineError
from .market_scanner import trading_day
from .market_data_manager import _valid_ticker
from .market_streams import ReadOnlyStreamSupervisor
from .stream_cache import StreamQuoteCache
from .provider_credentials import resolve_credentials


class MarketStreamBridge:
    def __init__(self, state_path, cache_path=None, credentials=None,
                 now=None, supervisor_factory=ReadOnlyStreamSupervisor):
        self.state_path = Path(state_path)
        self.cache = StreamQuoteCache(
            cache_path or self.state_path.with_name("market-stream-quotes.json"), now=now)
        self.dynamic_credentials = credentials is None
        self.credentials = resolve_credentials() if credentials is None else dict(credentials)
        self.now = now or (lambda: datetime.now(IST))
        self.supervisor_factory = supervisor_factory
        self.supervisor = None
        self.thread = None
        self.symbols = ()
        self.last_idle = None
        self.credential_marker = None

    def _stop_socket(self):
        if self.supervisor is not None:
            self.supervisor.stop()
        if self.thread is not None:
            self.thread.join(timeout=3)
            if self.thread.is_alive():
                return False
        self.supervisor = self.thread = None
        self.symbols = ()
        return True

    def sync(self):
        if self.dynamic_credentials:
            self.credentials = resolve_credentials()
        current_marker = hashlib.sha256(json.dumps(
            {key: self.credentials.get(key, "") for key in
             ("UPSTOX_ANALYTICS_TOKEN", "FYERS_APP_ID", "FYERS_ACCESS_TOKEN")},
            sort_keys=True).encode("utf-8")).digest()
        now = self.now().astimezone(IST)
        try:
            eligible = trading_day(now.date())[0]
            active = eligible and time(9, 15) <= now.time() < time(15, 15)
            state = _read_state(self.state_path)
            symbols = []
            for ticker in sorted(state["candidates"]):
                try:
                    if ticker.endswith(".NS") and _valid_ticker(ticker) == "NSE":
                        symbols.append(ticker)
                except (AttributeError, ValueError, TypeError):
                    continue
            symbols = tuple(symbols[:100])
            if state.get("day") != now.date().isoformat():
                symbols = ()
        except (EngineError, OSError, ValueError, TypeError, KeyError):
            active, symbols = False, ()
        configured = bool(self.credentials.get("UPSTOX_ANALYTICS_TOKEN") or
                          self.credentials.get("FYERS_APP_ID") and
                          self.credentials.get("FYERS_ACCESS_TOKEN"))
        status = ("MARKET_CLOSED" if not active else "UNAVAILABLE" if not configured else
                  "NO_CANDIDATES" if not symbols else None)
        if status:
            if self.supervisor is not None and not self._stop_socket():
                self.cache.reset(status="UNAVAILABLE")
                return
            if self.last_idle != status:
                self.cache.reset(status=status)
                self.last_idle = status
            return
        self.last_idle = None
        if symbols == self.symbols and current_marker == self.credential_marker and \
                self.thread is not None and self.thread.is_alive():
            return
        if not self._stop_socket():
            self.cache.reset(status="UNAVAILABLE")
            return
        self.cache.reset(symbols, status="CONNECTING")
        self.supervisor = self.supervisor_factory(
            symbols, self.cache.on_quote, self.cache.on_status,
            credentials=self.credentials)
        self.symbols = symbols
        self.credential_marker = current_marker
        self.thread = Thread(target=self.supervisor.run, daemon=True)
        self.thread.start()

    def stop(self):
        self._stop_socket()
        self.cache.reset(status="UNAVAILABLE")
