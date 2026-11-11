"""Bounded read-only broker stream latency telemetry for the paper dashboard.

Measures exchange trade timestamp -> Python callback receipt (includes clock
skew, broker publishing and network; NOT pure network RTT), SDK mode-change
method duration (NOT an acknowledgement), and request -> first fresh full-depth
quote (NOT whole-batch completion). Does not invoke market or order APIs.
"""
from __future__ import annotations

from collections import deque
from datetime import datetime
import json
import math
import os
from pathlib import Path
from threading import RLock
import time

from .core import IST

MAX_BYTES = 16_384
MAX_SAMPLES = 256
METRICS = ("trade_to_callback_ms", "mode_command_ms", "switch_to_first_full_quote_ms")
STATUS = frozenset(("NO_SAMPLES", "WAITING_FOR_QUOTE", "OBSERVING",
                    "DISCONNECTED", "UNAVAILABLE", "STALE"))


def _aware(value):
    at = datetime.fromisoformat(value)
    if at.tzinfo is None or at.utcoffset() is None:
        raise ValueError("timezone-aware timestamp required")
    return at.astimezone(IST)


def _percentile(values, percent):
    if not values:
        return None
    sorted_values = sorted(values)
    index = max(0, math.ceil(percent * len(sorted_values)) - 1)
    return round(sorted_values[index], 1)


def read_latency(path, *, now=None, max_age_seconds=90):
    """Return validated, credential-free telemetry. Stale readings are blanked."""
    path = Path(path)
    try:
        if (path.is_symlink() or not path.is_file() or
                path.stat().st_size > MAX_BYTES):
            return None
        doc = json.loads(path.read_text(encoding="utf-8"))
        if (not isinstance(doc, dict) or doc.get("version") != 1 or
                doc.get("paper_only") is not True or doc.get("orders_possible") is not False
                or doc.get("provider") not in (None, "UPSTOX", "FYERS")
                or doc.get("status") not in STATUS):
            return None
        stamp = _aware(doc["updated_at"])
        readings = doc.get("metrics")
        if not isinstance(readings, dict) or set(readings) != set(METRICS):
            return None
        for key in METRICS:
            row = readings[key]
            if not isinstance(row, dict) or not set(("last_ms", "p50_ms", "p95_ms", "p99_ms", "samples")) <= set(row):
                return None
            count = row["samples"]
            if type(count) is not int or not 0 <= count <= MAX_SAMPLES:
                return None
            for field in ("last_ms", "p50_ms", "p95_ms", "p99_ms"):
                value = row[field]
                if value is not None and (
                        type(value) not in (float, int) or
                        not math.isfinite(value) or not 0 <= value <= 600_000):
                    return None
        if type(doc.get("pending_full", 0)) is not int or not 0 <= doc["pending_full"] <= 2000:
            return None
        if now is not None:
            seconds = (now.astimezone(IST) - stamp).total_seconds()
            if not 0 <= seconds <= max_age_seconds:
                return {**doc, "status": "STALE", "metrics": {
                    key: {"last_ms": None, "p50_ms": None, "p95_ms": None,
                          "p99_ms": None, "samples": 0} for key in METRICS},
                    "pending_full": 0}
        return doc
    except (OSError, ValueError, TypeError, KeyError, UnicodeError, OverflowError):
        return None


class StreamLatencyTelemetry:
    def __init__(self, path, *, now=None, monotonic=None, write_interval=1.0):
        self.path = Path(path)
        self.now = now or (lambda: datetime.now(IST))
        self.monotonic = monotonic or time.monotonic
        self.write_interval = write_interval
        self._lock = RLock()
        self._last_write = float("-inf")
        self._samples = {key: deque(maxlen=MAX_SAMPLES) for key in METRICS}
        self._pending = {}
        self._command_started = {}
        self.doc = {
            "version": 1, "paper_only": True, "orders_possible": False,
            "status": "NO_SAMPLES", "provider": None,
            "updated_at": self.now().isoformat(), "last_quote_at": None,
            "last_switch_at": None, "pending_full": 0, "metrics": {}}
        self._summarize()
        self._write()

    def _summarize(self):
        self.doc["pending_full"] = len(self._pending)
        self.doc["metrics"] = {
            name: {"last_ms": round(samples[-1], 1) if samples else None,
                   "p50_ms": _percentile(samples, 0.50),
                   "p95_ms": _percentile(samples, 0.95),
                   "p99_ms": _percentile(samples, 0.99),
                   "samples": len(samples)}
            for name, samples in self._samples.items()}

    def _write(self):
        if self.path.is_symlink():
            raise OSError("latency telemetry path is a symlink")
        self.doc["updated_at"] = self.now().isoformat()
        self._summarize()
        payload = (json.dumps(self.doc, sort_keys=True,
                              separators=(",", ":"), allow_nan=False) + "\n").encode()
        if len(payload) > MAX_BYTES:
            raise ValueError("latency telemetry exceeds safety limit")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_name(self.path.name + ".tmp")
        if temporary.is_symlink():
            raise OSError("latency telemetry temporary path is a symlink")
        try:
            with temporary.open("wb") as handle:
                handle.write(payload)
            os.replace(temporary, self.path)
        finally:
            temporary.unlink(missing_ok=True)
        self._last_write = self.monotonic()

    def _maybe_write(self):
        if self.monotonic() - self._last_write >= self.write_interval:
            self._write()

    def on_status(self, event):
        status = event.get("status")
        provider = event.get("provider")
        with self._lock:
            if status in ("CONNECTED", "CONNECTING") and provider in ("UPSTOX", "FYERS"):
                self.doc["provider"] = provider
                self.doc["status"] = "WAITING_FOR_QUOTE"
                if status == "CONNECTING":
                    self._pending.clear()
                    self._command_started.clear()
                    # A new connection is a fresh measurement epoch. Never
                    # blend yesterday's or the previous socket's P95/P99.
                    for samples in self._samples.values():
                        samples.clear()
                    self.doc["last_quote_at"] = None
                    self.doc["last_switch_at"] = None
            elif status in ("DISCONNECTED", "INVALID_DATA", "UNAVAILABLE", "NO_LIVE_STREAM"):
                self.doc["status"] = "DISCONNECTED"
                self._pending.clear()
                self._command_started.clear()
            self._write()

    def mode_event(self, phase, symbols):
        """Invoked by the owning SDK loop; no broker acknowledgement assumed."""
        keys = tuple(symbols)
        if not keys:
            return
        with self._lock:
            tick = self.monotonic()
            if phase == "BEGIN":
                self._command_started[keys] = tick
                for ticker in keys:
                    self._pending[ticker] = tick
            elif phase == "SENT":
                started = self._command_started.pop(keys, None)
                if started is not None:
                    self._samples["mode_command_ms"].append(
                        max(0.0, (tick - started) * 1000))
                self.doc["last_switch_at"] = self.now().isoformat()
            elif phase == "REVOKE":
                # Removing an old page also invalidates any awaited first
                # quotes. Otherwise a fast 5,000-stock rotation leaves more
                # than 2,000 bogus pending Full measurements.
                for ticker in keys:
                    self._pending.pop(ticker, None)
            elif phase == "FAILED":
                self._command_started.pop(keys, None)
                for ticker in keys:
                    self._pending.pop(ticker, None)
                self.doc["status"] = "UNAVAILABLE"
            else:
                raise ValueError("invalid latency switch phase")
            self._write()

    def on_quote(self, quote, *, received=None, arrival_tick=None):
        with self._lock:
            if quote.get("provider") not in ("UPSTOX", "FYERS"):
                return
            try:
                at = _aware(quote["time"])
                received = (received or self.now()).astimezone(IST)
                age_ms = (received - at).total_seconds() * 1000
                if at.date() != received.date() or not 0 <= age_ms <= 30_000:
                    return
            except (ValueError, TypeError, KeyError, OverflowError):
                return
            self._samples["trade_to_callback_ms"].append(age_ms)
            self.doc["status"] = "OBSERVING"
            self.doc["provider"] = quote["provider"]
            self.doc["last_quote_at"] = received.isoformat()
            ticker = quote.get("ticker")
            if ticker in self._pending and (
                    quote.get("bid") is not None and quote.get("ask") is not None):
                started = self._pending.pop(ticker)
                elapsed = ((arrival_tick if arrival_tick is not None
                            else self.monotonic()) - started) * 1000
                if 0 <= elapsed <= 600_000:
                    self._samples["switch_to_first_full_quote_ms"].append(elapsed)
            self._maybe_write()
