"""Bounded LTPC universe snapshot for preliminary paper-only market screening.

Never use this price-only cache as executable book depth or a completed candle.
The existing detailed StreamQuoteCache remains limited to 100 full-mode symbols.
"""
from __future__ import annotations

from datetime import datetime
import json
import math
import os
from pathlib import Path
from threading import Lock
import time

from .core import IST

MAX_UNIVERSE = 2000
MAX_FILE_BYTES = 2_000_000


def _stamp(raw):
    at = datetime.fromisoformat(raw)
    if at.tzinfo is None or at.utcoffset() is None:
        raise ValueError("LTPC timestamp missing timezone")
    return at.astimezone(IST)


def read_ltpc_snapshot(path, *, now=None, max_age=30):
    """Return a validated advisory snapshot, never an order-eligible quote."""
    path = Path(path)
    try:
        if not path.is_file() or path.is_symlink() or path.stat().st_size > MAX_FILE_BYTES:
            return None
        doc = json.loads(path.read_text(encoding="utf-8"))
        if (not isinstance(doc, dict) or doc.get("version") != 1 or
                doc.get("paper_only") is not True or
                doc.get("orders_possible") is not False or
                doc.get("provider") not in ("UPSTOX", None) or
                doc.get("status") not in ("CONNECTED", "CONNECTING", "MARKET_CLOSED",
                                           "DISCONNECTED", "UNAVAILABLE", "NO_UNIVERSE") or
                not isinstance(doc.get("symbols"), list) or
                len(doc["symbols"]) > MAX_UNIVERSE or
                not isinstance(doc.get("quotes"), dict) or
                len(doc["quotes"]) > MAX_UNIVERSE):
            return None
        update = _stamp(doc["updated_at"])
        if now is not None and not 0 <= (now.astimezone(IST) - update).total_seconds() <= max_age:
            return None
        return doc
    except (OSError, ValueError, TypeError, KeyError, UnicodeError, OverflowError):
        return None


def top_movers(path, now, eligible, *, limit=20, max_age=30):
    """Advisory ordering ONLY; downstream ORB/candle/risk filters still apply."""
    doc = read_ltpc_snapshot(path, now=now, max_age=max_age)
    if not doc or doc["status"] != "CONNECTED" or doc["provider"] != "UPSTOX":
        return []
    candidates = []
    allowed = set(eligible)
    for ticker, row in doc["quotes"].items():
        if ticker not in allowed or not isinstance(row, dict) or (
                row.get("provider") != "UPSTOX" or row.get("ticker") != ticker):
            continue
        try:
            px, prev = float(row["price"]), float(row["prev_close"])
            at, received = _stamp(row["time"]), _stamp(row["received_at"])
            if (not all(math.isfinite(x) and x > 0 for x in (px, prev)) or
                    at.date() != now.date() or
                    not 0 <= (now - at).total_seconds() <= max_age or
                    not 0 <= (now - received).total_seconds() <= max_age):
                continue
            change = abs(px / prev - 1.0)
            if change <= .001 or change > .40:
                continue
            candidates.append((change, ticker))
        except (ValueError, TypeError, KeyError, OverflowError):
            continue
    return [ticker for _, ticker in sorted(candidates,
            key=lambda x: (-x[0], x[1]))[:limit]]


class UniverseLtpcCache:
    """One writer in the dedicated streaming service; no credential persistence."""

    def __init__(self, path, *, now=None, persist_seconds=1.0):
        self.path = Path(path)
        self.now = now or (lambda: datetime.now(IST))
        self.doc = {"version": 1, "status": "NO_UNIVERSE", "provider": None,
                    "symbols": [], "quotes": {}, "updated_at": self.now().isoformat(),
                    "paper_only": True, "orders_possible": False}
        self.lock = Lock()
        self._symbol_set = set()
        self.last_write = 0.0
        self.persist_seconds = persist_seconds

    def _write(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.is_symlink():
            raise OSError("LTPC snapshot symlink refused")
        self.doc["updated_at"] = self.now().isoformat()
        data = json.dumps(self.doc, separators=(",", ":"), sort_keys=True,
                          allow_nan=False).encode() + b"\n"
        if len(data) > MAX_FILE_BYTES:
            raise ValueError("LTPC cache exceeds bounded capacity")
        temp = self.path.with_name(self.path.name + ".tmp")
        try:
            with temp.open("wb") as handle:
                handle.write(data)
            os.replace(temp, self.path)
        finally:
            temp.unlink(missing_ok=True)

    def reset(self, symbols=(), status="NO_UNIVERSE"):
        unique = list(dict.fromkeys(symbols))
        if len(unique) > MAX_UNIVERSE:
            raise ValueError("LTPC subscriptions exceed mixed-mode limit")
        with self.lock:
            self.doc.update(status=status, provider=None,
                            symbols=unique, quotes={})
            self._symbol_set = set(unique)
            self._write()

    def on_status(self, event):
        with self.lock:
            provider, status = event.get("provider"), event.get("status")
            if provider == "UPSTOX" and status in ("CONNECTING", "CONNECTED"):
                self.doc["provider"] = "UPSTOX"
                self.doc["status"] = status
                if status == "CONNECTING":
                    self.doc["quotes"] = {}
            elif provider in ("UPSTOX", "FYERS", "ALL") and status in (
                    "DISCONNECTED", "INVALID_DATA", "UNAVAILABLE", "NO_LIVE_STREAM",
                    "CONNECTING", "CONNECTED"):
                # FYERS fallback protects the priority small set; it never
                # establishes 2,000-key Upstox LTPC coverage.
                self.doc["quotes"] = {}
                self.doc["provider"] = None
                self.doc["status"] = "UNAVAILABLE"
            self._write()

    def on_quote(self, quote):
        if quote.get("provider") != "UPSTOX":
            return
        with self.lock:
            ticker = quote.get("ticker")
            if (self.doc["status"] != "CONNECTED" or
                    ticker not in self._symbol_set):
                return
            received = self.now()
            try:
                stamp = _stamp(quote["time"])
                px = float(quote["price"])
                cp = quote.get("prev_close")
                previous = float(cp) if cp is not None else None
                if (stamp.date() != received.date() or
                        not 0 <= (received - stamp).total_seconds() <= 30 or
                        not math.isfinite(px) or px <= 0 or
                        previous is not None and (
                            not math.isfinite(previous) or previous <= 0)):
                    return
            except (ValueError, TypeError, KeyError, OverflowError):
                return
            self.doc["quotes"][ticker] = {
                "ticker": ticker, "provider": "UPSTOX",
                "price": px, "prev_close": previous,
                "time": stamp.isoformat(), "received_at": received.isoformat()}
            at = time.monotonic()
            if at - self.last_write >= self.persist_seconds:
                self._write()
                self.last_write = at
