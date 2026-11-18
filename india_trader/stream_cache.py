"""Bounded local handoff for read-only broker stream quotes.

The cache is advisory market data, never a candle or an order. A disconnected
stream clears its quotes; readers ignore stale, malformed and mismatched data.
"""
from __future__ import annotations

from datetime import datetime
import json
import errno
import math
import os
import time
from pathlib import Path
from threading import Lock
from uuid import uuid4

from .core import IST


DEFAULT_STREAM_CACHE = Path("trader/state/market-stream-quotes.json")
MAX_BYTES = 2_000_000


def _time(value):
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError("timezone required")
    return parsed.astimezone(IST)


def read_snapshot(path):
    path = Path(path)
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_BYTES:
            return None
        doc = json.loads(path.read_text(encoding="utf-8"))
        if (not isinstance(doc, dict) or doc.get("version") != 1 or
                doc.get("orders_possible") is not False or
                doc.get("provider") not in ("UPSTOX", "FYERS", None) or
                doc.get("status") not in ("CONNECTED", "CONNECTING", "DISCONNECTED",
                                          "UNAVAILABLE", "NO_CANDIDATES", "MARKET_CLOSED") or
                not isinstance(doc.get("symbols"), list) or len(doc["symbols"]) > 1200 or
                not isinstance(doc.get("quotes"), dict) or len(doc["quotes"]) > 1200 or
                not isinstance(doc.get("updated_at"), str)):
            return None
        _time(doc["updated_at"])
        return doc
    except (OSError, ValueError, TypeError, KeyError, UnicodeError):
        return None


def fresh_quote(path, ticker, now, max_age_seconds=30, *, snapshot=None):
    doc = snapshot if snapshot is not None else read_snapshot(path)
    if (not isinstance(doc, dict) or doc.get("version") != 1 or
            doc.get("orders_possible") is not False or
            doc.get("provider") not in ("UPSTOX", "FYERS") or
            doc.get("status") != "CONNECTED" or
            not isinstance(doc.get("symbols"), list) or
            not isinstance(doc.get("quotes"), dict) or
            ticker not in doc["symbols"]):
        return None
    row = doc["quotes"].get(ticker)
    if not isinstance(row, dict) or row.get("ticker") != ticker or \
            row.get("provider") != doc["provider"] or row.get("orders_possible") is not False:
        return None
    try:
        if not 0 <= (now - _time(doc["updated_at"])).total_seconds() <= max_age_seconds:
            return None
        if not 0 <= (now - _time(row["received_at"])).total_seconds() <= max_age_seconds:
            return None
        if not 0 <= (now - _time(row["time"])).total_seconds() <= max_age_seconds:
            return None
        if any(isinstance(row[key], bool) for key in ("price", "bid", "ask")):
            return None
        price, bid, ask = (float(row[key]) for key in ("price", "bid", "ask"))
        if not all(math.isfinite(x) and x > 0 for x in (price, bid, ask)) or \
                ask < bid or abs(price / ((ask + bid) / 2) - 1) > 0.02:
            return None
        bq, aq = row.get("bid_quantity"), row.get("ask_quantity")
        if any(value is not None and (type(value) is not int or value < 0)
               for value in (bq, aq)):
            return None
        return {"ticker": ticker, "provider": row["provider"], "source":
                row["provider"] + " read-only WebSocket", "price": price,
                "bid": bid, "ask": ask,
                "bid_quantity": bq, "ask_quantity": aq,
                "time": _time(row["time"]).isoformat(),
                "currency": "INR", "stream_received_at": row["received_at"],
                "orders_possible": False}
    except (ValueError, TypeError, KeyError, OverflowError):
        return None


class StreamQuoteCache:
    def __init__(self, path=DEFAULT_STREAM_CACHE, now=None):
        self.path = Path(path)
        self.now = now or (lambda: datetime.now(IST))
        self.lock = Lock()
        self._last_quote_write = 0.0
        self.doc = {"version": 1, "provider": None, "status": "NO_CANDIDATES",
                    "symbols": [], "quotes": {}, "updated_at": self.now().isoformat(),
                    "orders_possible": False}

    def _write(self):
        if self.path.is_symlink():
            raise OSError("depth snapshot path must not be a symlink")
        self.doc["updated_at"] = self.now().isoformat()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # Never follow a predictable temporary-name symlink.
        temporary = self.path.with_name(self.path.name + "." + uuid4().hex + ".tmp")
        try:
            with temporary.open("x", encoding="utf-8") as handle:
                handle.write(json.dumps(self.doc, sort_keys=True, allow_nan=False) + "\n")
            if self.path.is_symlink():
                raise OSError("depth snapshot path changed to a symlink")
            # Windows readers and OneDrive can briefly hold the destination
            # open without delete sharing. Retry only the atomic replacement;
            # a persistent failure still propagates and disconnects the feed.
            for attempt in range(4):
                try:
                    os.replace(temporary, self.path)
                    break
                except PermissionError:
                    if os.name != "nt" or attempt == 3:
                        raise
                    time.sleep((0.01, 0.03, 0.06)[attempt])
        finally:
            temporary.unlink(missing_ok=True)

    def reset(self, symbols=(), status="NO_CANDIDATES"):
        with self.lock:
            self.doc.update(provider=None, status=status, symbols=list(symbols), quotes={})
            self._write()

    def configure_symbols(self, symbols):
        """Retain currently pinned or approved entry-watch quotes only."""
        wanted = list(dict.fromkeys(symbols))
        if len(wanted) > 1200:
            raise ValueError("depth-cache protected/entry watch limit exceeded")
        with self.lock:
            self.doc["symbols"] = wanted
            self.doc["quotes"] = {k: v for k, v in self.doc["quotes"].items()
                                  if k in wanted}
            self._write()

    def on_status(self, event):
        with self.lock:
            provider = event.get("provider")
            status = event.get("status")
            if provider in ("UPSTOX", "FYERS") and status in ("CONNECTING", "CONNECTED"):
                # A reconnect can occur without a preceding DISCONNECTED event.
                # Previous-session/same-provider quotes are never valid on a
                # newly opened socket until independently observed again.
                if (status == "CONNECTING" or provider != self.doc["provider"] or
                        self.doc["status"] != "CONNECTING"):
                    self.doc["quotes"] = {}
                self.doc["provider"] = provider
                self.doc["status"] = status
            elif status in ("DISCONNECTED", "INVALID_DATA", "UNAVAILABLE") and \
                    provider == self.doc["provider"]:
                self.doc["quotes"] = {}
                self.doc["status"] = "DISCONNECTED"
            elif provider == "ALL":
                self.doc["quotes"] = {}
                self.doc["status"] = "UNAVAILABLE"
                self.doc["provider"] = None
            self._write()

    def on_quote(self, quote):
        with self.lock:
            if (quote.get("ticker") not in self.doc["symbols"] or
                    quote.get("provider") != self.doc["provider"] or
                    self.doc["status"] != "CONNECTED"):
                return
            row = {key: quote.get(key) for key in ("ticker", "provider", "price",
                                                   "bid", "ask", "time",
                                                   "bid_quantity", "ask_quantity")}
            row["received_at"] = self.now().isoformat()
            row["orders_possible"] = False
            first = quote["ticker"] not in self.doc["quotes"]
            self.doc["quotes"][quote["ticker"]] = row
            # Store validated threshold crossings DURABLY before a later
            # 15s monitor poll can overwrite the latest-quote snapshot.
            from .overnight_trigger_journal import capture_crossings, JournalError
            received = _time(row["received_at"])
            eligible = fresh_quote(self.path, quote["ticker"], received, 30,
                                   snapshot={**self.doc, "updated_at": row["received_at"]})
            if eligible is None:
                # Partial LTPC/depth packets and stale trades are not durable
                # write failures. Keep them unusable for fills, and never let
                # them erase a prior real journal failure.
                self.doc["trigger_source_status"] = "UNUSABLE_QUOTE"
            else:
                self.doc["trigger_source_status"] = "VERIFIED_QUOTE"
                try:
                    for attempt in range(3):
                        try:
                            capture_crossings(self.path.parent, row, received)
                            break
                        except (OSError, JournalError) as exc:
                            cause = exc if isinstance(exc, OSError) else exc.__cause__
                            if attempt == 2 or not isinstance(cause, OSError) or cause.errno not in (errno.ENOENT, errno.EACCES, errno.EAGAIN):
                                raise
                            # Bind-backed Windows files can briefly disappear
                            # from a concurrent atomic replacement. Retry the
                            # same observed quote; never synthesize a new tick.
                            time.sleep((0.01, 0.03)[attempt])
                    # A prior failed durable append cannot be silently cleared
                    # just because a later quote required no journal write.
                    if self.doc.get("trigger_journal_status") != "DEGRADED":
                        self.doc["trigger_journal_status"] = "OK"
                except (JournalError, OSError, ValueError) as exc:
                    self.doc["trigger_journal_status"] = "DEGRADED"
                    self.doc["trigger_journal_error"] = {
                        "type": type(exc).__name__, "errno": getattr(exc, "errno", getattr(exc.__cause__, "errno", None)),
                        "cause_type": type(exc.__cause__).__name__ if exc.__cause__ is not None else None,
                        "reason": str(exc)[:120] if isinstance(exc, JournalError) else "DURABLE_JOURNAL_IO_OR_VALIDATION_FAILURE",
                        "at": row["received_at"],
                    }
            clock = time.monotonic()
            if (first or clock - self._last_quote_write >= 0.5 or
                    self.doc.get("trigger_journal_status") == "DEGRADED"):
                # Do not conceal a trigger-journal write failure behind
                # the normal high-frequency snapshot update throttle.
                self._write()
                self._last_quote_write = clock
