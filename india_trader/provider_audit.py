"""Single-writer provider diagnostics with bounded legacy-compatible reads.

The original JSONL is read-only history. Each process appends to its own hourly
segment: Windows-backed Docker mounts need no cross-process append semantics.
These records are diagnostics, never financial ledger or fill authority.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import stat
import threading
import time
from uuid import uuid4
from weakref import WeakValueDictionary

_WRITER = uuid4().hex
_STARTED = time.time_ns()
_LOCKS = WeakValueDictionary()
_REGISTRY_LOCK = threading.Lock()
_SEGMENT = re.compile(r"[0-9]{20}-[a-f0-9]{32}-[0-9]+[.]jsonl")
_BUCKET = re.compile(r"[0-9]{8}T[0-9]{2}")


def _after_fork():
    global _WRITER, _STARTED, _LOCKS, _REGISTRY_LOCK
    _WRITER = uuid4().hex
    _STARTED = time.time_ns()
    _LOCKS = WeakValueDictionary()
    _REGISTRY_LOCK = threading.Lock()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_after_fork)


def segments_path(path):
    return Path(str(path) + ".parts")


def _safe(path):
    if any(p.is_symlink() for p in (path, *path.parents)):
        raise OSError("provider audit path is redirected")


def append(path, event):
    """Fsync one event without a shared-file lock or admission timeout."""
    base = Path(path).absolute()
    _safe(base)
    parts = segments_path(base)
    _safe(parts)
    folder = parts / datetime.now(timezone.utc).strftime("%Y%m%dT%H")
    _safe(folder)
    folder.mkdir(parents=True, exist_ok=True)
    segment = folder / (f"{_STARTED:020d}-{_WRITER}-{os.getpid()}.jsonl")
    payload = (json.dumps(event, sort_keys=True, allow_nan=False) + chr(10)).encode("utf-8")
    key = os.path.normcase(str(segment))
    with _REGISTRY_LOCK:
        lock = _LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _LOCKS[key] = lock
    with lock:
        _safe(segment)
        with segment.open("a+b") as stream:
            stream.seek(0, os.SEEK_END)
            if stream.tell():
                stream.seek(-1, os.SEEK_END)
                if stream.read(1) != bytes([10]):
                    # Preserve an interrupted tail; do not consume the next event.
                    stream.write(bytes([10]))
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())


@dataclass(frozen=True)
class AuditRead:
    events: list
    sources: tuple
    files_omitted: bool = False
    history_truncated: bool = False
    invalid_lines: int = 0


def _tail(path, budget):
    if path.is_symlink():
        raise OSError("provider audit source is redirected")
    try:
        with path.open("rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode):
                raise OSError("provider audit source is not regular")
            offset = max(0, info.st_size - budget)
            stream.seek(offset)
            raw = stream.read(budget)
            if offset:
                raw = raw.partition(bytes([10]))[2]
    except FileNotFoundError:
        return [], False, 0
    rows, invalid = [], 0
    for line in raw.splitlines():
        if not line:
            continue
        try:
            row = json.loads(line)
            if not isinstance(row, dict):
                raise ValueError("not an event")
            rows.append(row)
        except (ValueError, UnicodeError, TypeError):
            invalid += 1
    return rows, bool(offset), invalid


def _event_time(row):
    try:
        at = datetime.fromisoformat(row["at"])
        return at.timestamp() if at.tzinfo and at.utcoffset() is not None else float("-inf")
    except (KeyError, ValueError, TypeError, OverflowError, OSError):
        return float("-inf")


def read(path, *, max_bytes=4 * 1024 * 1024, max_files=128):
    """Merge legacy history and recent segments; disclose omitted sources.

    Active processes roll their file into each new UTC hour. Bound reads to the
    two latest populated hours and at most max_files segments. Keep early
    persistent processes as well as recent short-lived jobs when capped.
    """
    if type(max_bytes) is not int or max_bytes < 1024 or type(max_files) is not int or max_files < 2:
        raise ValueError("invalid provider audit read budget")
    base = Path(path).absolute()
    _safe(base)
    parts = segments_path(base)
    _safe(parts)
    selected, omitted, older_hours = [], False, False
    if parts.exists():
        buckets = sorted(p for p in parts.iterdir() if _BUCKET.fullmatch(p.name))
        older_hours = len(buckets) > 2
        for bucket in buckets[-2:]:
            _safe(bucket)
            selected.extend(p for p in bucket.iterdir() if _SEGMENT.fullmatch(p.name))
        selected.sort(key=lambda p: (p.parent.name, p.name))
        if len(selected) > max_files:
            early = min(16, max_files // 2)
            selected = selected[:early] + selected[-(max_files - early):]
            omitted = True
    sources, events, invalid, truncated = [], [], 0, older_hours
    legacy_budget = max_bytes if not selected else max_bytes // 4
    if base.exists():
        rows, cut, bad = _tail(base, legacy_budget)
        events.extend(rows)
        sources.append(str(base))
        invalid += bad
        truncated |= cut
    remaining = max_bytes - (legacy_budget if base.exists() else 0)
    budget = max(1, remaining // max(1, len(selected)))
    for segment in selected:
        rows, cut, bad = _tail(segment, budget)
        events.extend(rows)
        sources.append(str(segment))
        invalid += bad
        truncated |= cut
    events.sort(key=_event_time)
    return AuditRead(events, tuple(sources), omitted, truncated, invalid)
