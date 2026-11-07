"""Follow the scanner shortlist with one read-only broker quote socket."""
from __future__ import annotations

from datetime import datetime
import hashlib
import json
from pathlib import Path
from threading import Thread

from .core import IST
from .market_engine import _read_state, EngineError
from .market_scanner import session as nse_session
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
        # Match the authenticated, date-specific cash execution window,
        # including independently verified future NSE special sessions.
        bounds = nse_session(now.date(), now=now, root=self.state_path.parents[2])
        active = bool(bounds and bounds[0] <= now.time() < bounds[1])
        protected = []
        try:
            state_file = self.state_path.with_name("paper-lifecycle.json")
            if state_file.is_file():
                paper = json.loads(state_file.read_text(encoding="utf-8"))
                if paper.get("mode") == "PAPER_ONLY" and paper.get("orders_possible") is False:
                    protected.extend(p["ticker"] for p in paper.get("positions", [])
                                     if isinstance(p, dict) and isinstance(p.get("ticker"), str))
                    protected.extend(o["ticker"] for o in paper.get("orders", [])
                                     if isinstance(o, dict) and o.get("side") == "SELL"
                                     and o.get("status") in ("PENDING", "PARTIAL")
                                     and isinstance(o.get("ticker"), str))
        except (OSError, ValueError, TypeError, KeyError, UnicodeError):
            protected = []
        # Shared read-only stream prioritizes held portfolios; each strategy
        # retains its own isolated paper account and order bookkeeping.
        overnight_entries = []
        for strategy in ("swing", "positional"):
            try:
                ledger = self.state_path.parent / "overnight" / strategy / "ledger.json"
                if (ledger.is_file() and not ledger.is_symlink() and
                        ledger.stat().st_size < 5_000_000):
                    paper = json.loads(ledger.read_text(encoding="utf-8"))
                    if (paper.get("portfolio_id") == "overnight-" + strategy and
                            paper.get("overnight_strategy") == strategy and
                            paper.get("account_kind") == "OVERNIGHT_PAPER" and
                            paper.get("mode") == "PAPER_ONLY" and
                            paper.get("orders_possible") is False):
                        protected.extend(p["ticker"] for p in paper.get("positions", [])
                                         if isinstance(p, dict) and
                                         isinstance(p.get("ticker"), str))
                        protected.extend(o["ticker"] for o in paper.get("orders", [])
                                         if isinstance(o, dict) and
                                         o.get("side") == "SELL" and
                                         o.get("status") in ("PENDING", "PARTIAL") and
                                         isinstance(o.get("ticker"), str))
                        for batch in paper.get("overnight_batches", []):
                            if (isinstance(batch, dict) and
                                    batch.get("status") == "STAGED" and
                                    batch.get("execution_model") == "NEXT_SESSION_INTRADAY_PAPER"):
                                overnight_entries.extend(
                                    item["ticker"] for item in batch.get("actions", [])
                                    if isinstance(item, dict) and
                                    item.get("side") == "BUY" and
                                    isinstance(item.get("ticker"), str))
            except (OSError, ValueError, TypeError, KeyError, UnicodeError):
                pass
        candidates = []
        if active:
            try:
                state = _read_state(self.state_path)
                if state.get("day") == now.date().isoformat():
                    candidates = sorted(state["candidates"])
            except (EngineError, OSError, ValueError, TypeError, KeyError):
                pass
        symbols = []
        for ticker in protected + overnight_entries + candidates:
            try:
                if ticker.endswith(".NS") and _valid_ticker(ticker) == "NSE" and ticker not in symbols:
                    symbols.append(ticker)
                    if len(symbols) == 100:
                        break
            except (AttributeError, ValueError, TypeError):
                continue
        symbols = tuple(symbols) if active else ()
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
