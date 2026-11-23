"""Bounded read-only observations from rotating 2,000-key Upstox Full pages.

This is NOT a live 5,000-key feed. Unsubscribed marks remain historical;
the executable quote cache is a distinct, separately validated structure.
"""
from __future__ import annotations

from datetime import datetime
import json
import math
import os
from pathlib import Path
from threading import Lock
import time
from uuid import uuid4

from .core import IST

MAX_FILE_BYTES = 6_000_000
MAX_UNIVERSE = 20000
RESEARCH_QUOTE_MAX_AGE_SECONDS = 10


def _at(value):
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("offset-aware stream time required")
    return parsed.astimezone(IST)


def read_rotation_snapshot(path, *, now=None, max_age_seconds=90):
    path = Path(path)
    try:
        if (path.is_symlink() or not path.is_file() or
                path.stat().st_size > MAX_FILE_BYTES):
            return None
        doc = json.loads(path.read_text(encoding="utf-8"))
        if (not isinstance(doc, dict) or doc.get("version") != 1 or
                doc.get("orders_possible") is not False or
                doc.get("paper_only") is not True or
                doc.get("provider") not in (None, "UPSTOX") or
                doc.get("status") not in (
                    "CONNECTED", "CONNECTING", "DISCONNECTED", "MARKET_CLOSED",
                    "NO_UNIVERSE", "UNAVAILABLE", "DEGRADED") or
                not isinstance(doc.get("quotes"), dict) or
                len(doc["quotes"]) > MAX_UNIVERSE or
                not isinstance(doc.get("active"), list) or
                len(doc["active"]) > 2000 or
                type(doc.get("universe")) is not int or
                not 0 <= doc["universe"] <= MAX_UNIVERSE or
                not isinstance(doc.get("pinned"), list) or
                len(doc["pinned"]) > 1100 or
                any(not isinstance(s, str) or len(s) > 64
                    for s in doc["pinned"]) or
                type(doc.get("protected")) is not int or
                not 0 <= doc["protected"] <= 1000 or
                type(doc.get("protected_overflow")) is not int or
                not 0 <= doc["protected_overflow"] <= MAX_UNIVERSE or
                type(doc.get("unprotected_outside_index", 0)) is not int or
                not 0 <= doc.get("unprotected_outside_index", 0) <= MAX_UNIVERSE or
                type(doc.get("entry_watches")) is not int or
                not 0 <= doc["entry_watches"] <= 64 or
                type(doc.get("rotating_capacity")) is not int or
                not 0 <= doc["rotating_capacity"] <= 2000 or
                len(doc["pinned"]) < doc["protected"] or
                doc.get("last_switch_at") is not None and
                not isinstance(doc["last_switch_at"], str)):
            return None
        checked = _at(doc["updated_at"])
        # Live readers sample their clock after the atomic file read.
        now = now() if callable(now) else now
        if now is not None and not 0 <= (
                now.astimezone(IST) - checked).total_seconds() <= max_age_seconds:
            return None
        return doc
    except (OSError, ValueError, TypeError, KeyError, UnicodeError, OverflowError):
        return None


def fresh_research_quotes(doc, now, *, max_age_seconds=RESEARCH_QUOTE_MAX_AGE_SECONDS):
    """Count only current, same-day stream observations for research display."""
    if not doc or doc.get("status") != "CONNECTED" or doc.get("provider") != "UPSTOX":
        return set()
    active = set(doc.get("active", ()))
    fresh = set()
    for ticker, row in doc.get("quotes", {}).items():
        if ticker not in active or not isinstance(row, dict):
            continue
        try:
            source = _at(row["time"])
            received = _at(row["received_at"])
            if (source.date() == now.date() and
                    0 <= (now - source).total_seconds() <= max_age_seconds and
                    0 <= (now - received).total_seconds() <= max_age_seconds):
                fresh.add(ticker)
        except (ValueError, TypeError, KeyError, OverflowError):
            continue
    return fresh


def recent_movers(path, now, eligible, *, limit=20,
                  max_quote_age=RESEARCH_QUOTE_MAX_AGE_SECONDS):
    """Advisory order for historical candle screening, never a BUY signal."""
    doc = read_rotation_snapshot(path, now=now)
    if not doc or doc["provider"] != "UPSTOX" or doc["status"] != "CONNECTED":
        return []
    universe = set(eligible)
    # Prior observations from the previous slice are useful as a research
    # queue, not as live execution quotes. Validate every source timestamp.
    hits = []
    fresh = fresh_research_quotes(doc, now, max_age_seconds=max_quote_age)
    for ticker, row in doc["quotes"].items():
        if ticker not in universe or ticker not in fresh or not isinstance(row, dict):
            continue
        try:
            price = float(row["price"])
            close = float(row["previous_close"])
            stamp = _at(row["time"])
            received = _at(row["received_at"])
            age = (now - stamp).total_seconds()
            if (stamp.date() != now.date() or
                    not 0 <= age <= max_quote_age or
                    not 0 <= (now - received).total_seconds() <= max_quote_age or
                    not all(math.isfinite(x) and x > 0 for x in (price, close))):
                continue
            move = abs(price / close - 1)
            if 0.001 <= move <= 0.40:
                hits.append((move, ticker))
        except (ValueError, TypeError, KeyError, OverflowError):
            continue
    return [ticker for _, ticker in sorted(hits, key=lambda x: (-x[0], x[1]))[:limit]]


class FullRotationCache:
    def __init__(self, path, *, now=None, write_interval=1):
        self.path = Path(path)
        self.now = now or (lambda: datetime.now(IST))
        self.write_interval = write_interval
        self.lock = Lock()
        self._active = set()
        self._first_observed = set()
        self._screen_day = self.now().date()
        self._screen_seen = set()
        self._screen_hits = set()
        self._written_at = time.monotonic()
        self.doc = {"version": 1, "paper_only": True, "orders_possible": False,
                    "status": "NO_UNIVERSE", "provider": None, "universe": 0,
                    "pages": 0, "page": 0, "active": [], "pinned": [],
                    "protected": 0, "protected_overflow": 0,
                    "unprotected_outside_index": 0,
                    "protection_degraded": False, "entry_watches": 0,
                    "rotating_capacity": 0, "received_this_page": 0,
                    "last_switch_at": None, "quotes": {},
                    "screen": {"day": self._screen_day.isoformat(),
                               "events_checked": 0, "unique_tickers_checked": 0,
                               "preliminary_price_hints": 0,
                               "paper_only": True, "strategy_confirmed": False},
                    "updated_at": self.now().isoformat()}

    def _write(self):
        if self.path.is_symlink():
            raise OSError("rotating stream snapshot cannot be a symlink")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.doc["updated_at"] = self.now().isoformat()
        encoded = (json.dumps(self.doc, sort_keys=True,
                              separators=(",", ":"), allow_nan=False) + "\n").encode()
        if len(encoded) > MAX_FILE_BYTES:
            raise ValueError("rotating stream snapshot exceeds file limit")
        target = self.path.with_name(self.path.name + "." + uuid4().hex + ".tmp")
        try:
            with target.open("xb") as fh:
                fh.write(encoded)
            if self.path.is_symlink():
                raise OSError("rotating stream snapshot path changed to a symlink")
            os.replace(target, self.path)
        finally:
            target.unlink(missing_ok=True)

    def set_protection(self, selection):
        """Publish FIFO allocation without disclosing account balances."""
        with self.lock:
            info = (len(selection["protected"]), len(selection["overflow"]),
                    len(selection["entry_watches"]),
                    2000 - len(selection["pins"]),
                    selection.get("unprotected_outside_index", 0))
            pins = list(selection["pins"])
            if info == (self.doc["protected"], self.doc["protected_overflow"],
                        self.doc["entry_watches"], self.doc["rotating_capacity"],
                        self.doc["unprotected_outside_index"]) and self.doc["pinned"] == pins:
                return
            # Publish pin identities with the protection count atomically.
            # A snapshot with protected > len(pinned) is invalid and would
            # otherwise hide read-only protection health during startup.
            self.doc["pinned"] = pins
            self.doc["protected"], self.doc["protected_overflow"], \
                self.doc["entry_watches"], self.doc["rotating_capacity"], \
                self.doc["unprotected_outside_index"] = info
            self.doc["protection_degraded"] = info[1] > 0 or info[4] > 0
            self._write()

    def _new_screen_day(self, day):
        self._screen_day = day
        self._screen_seen.clear()
        self._screen_hits.clear()
        self.doc["screen"] = {
            "day": day.isoformat(), "events_checked": 0,
            "unique_tickers_checked": 0, "preliminary_price_hints": 0,
            "paper_only": True, "strategy_confirmed": False}

    def set_status(self, status, *, universe=None, provider=None):
        with self.lock:
            if universe is not None:
                self.doc["universe"] = universe
            self.doc["status"] = status
            self.doc["provider"] = provider
            self.doc["active"] = []
            self.doc["received_this_page"] = 0
            self._active.clear()
            self._first_observed.clear()
            if self._screen_day != self.now().date():
                self._new_screen_day(self.now().date())
            self._write()

    def on_stream_status(self, event):
        provider, status = event.get("provider"), event.get("status")
        if provider == "UPSTOX" and status == "CONNECTED":
            with self.lock:
                self.doc["status"] = "CONNECTED"
                self.doc["provider"] = "UPSTOX"
                self._write()
        elif provider == "UPSTOX" and status == "CONNECTING":
            self.set_status("CONNECTING", provider="UPSTOX")
        elif (provider in ("UPSTOX", "ALL") and
              status in ("UNAVAILABLE", "DISCONNECTED",
                         "INVALID_DATA", "NO_LIVE_STREAM")):
            self.set_status("UNAVAILABLE", provider=None)

    def on_rotation(self, info):
        with self.lock:
            self._active = set(info.get("active", ()))
            self._first_observed.clear()
            self.doc["active"] = sorted(self._active)
            self.doc["page"] = info.get("page", 0)
            self.doc["pages"] = info.get("pages", 0)
            self.doc["universe"] = info.get("universe", 0)
            self.doc["pinned"] = list(info.get("pinned", ()))
            self.doc["received_this_page"] = 0
            self.doc["last_switch_at"] = self.now().isoformat()
            self.doc["status"] = ("CONNECTED" if
                                  info.get("status") == "SUBSCRIPTION_REQUESTED"
                                  else "DEGRADED")
            self.doc["provider"] = ("UPSTOX" if
                                    self.doc["status"] == "CONNECTED" else None)
            self._write()

    def on_quote(self, row):
        if row.get("provider") != "UPSTOX":
            return
        with self.lock:
            ticker = row.get("ticker")
            if (ticker not in self._active or
                    self.doc["status"] != "CONNECTED"):
                return
            try:
                now = self.now()
                at = _at(row["time"])
                price = float(row["price"])
                prev = (float(row["prev_close"])
                        if row.get("prev_close") is not None else None)
                if (at.date() != now.date() or
                    not 0 <= (now - at).total_seconds() <=
                        RESEARCH_QUOTE_MAX_AGE_SECONDS or
                    not math.isfinite(price) or price <= 0 or
                    prev is not None and (
                        not math.isfinite(prev) or prev <= 0)):
                    return
            except (KeyError, TypeError, ValueError, OverflowError):
                return
            if self._screen_day != now.date():
                self._new_screen_day(now.date())
                # Never let yesterday's last price appear as a same-session
                # preliminary opportunity during a new NSE cash session.
                self.doc["quotes"] = {}
            self.doc["screen"]["events_checked"] += 1
            self._screen_seen.add(ticker)
            self.doc["screen"]["unique_tickers_checked"] = len(self._screen_seen)
            if prev is not None:
                # Cheap per-tick Intraday prefilter for every observed equity.
                # This NEVER substitutes for completed ORB candles, quantity,
                # risk, AI selection or executable paper depth validation.
                relative = abs(price / prev - 1.0)
                bid, ask = row.get("bid"), row.get("ask")
                spread_ok = True
                if bid is not None and ask is not None:
                    try:
                        bid, ask = float(bid), float(ask)
                        mid = (bid + ask) / 2
                        spread_ok = (all(math.isfinite(x) and x > 0
                                         for x in (bid, ask, mid)) and
                                     0 <= (ask-bid)/mid <= .01)
                    except (TypeError, ValueError, OverflowError):
                        spread_ok = False
                if math.isfinite(relative) and .001 <= relative <= .40 and spread_ok:
                    self._screen_hits.add(ticker)
            self.doc["screen"]["preliminary_price_hints"] = len(self._screen_hits)
            if ticker not in self._first_observed:
                self._first_observed.add(ticker)
                self.doc["received_this_page"] = len(self._first_observed)
            self.doc["quotes"][ticker] = {
                "price": price, "previous_close": prev,
                "time": at.isoformat(), "received_at": now.isoformat()}
            clock = time.monotonic()
            if clock - self._written_at >= self.write_interval:
                self._write()
                self._written_at = clock
