"""Persistent emergency stop for new simulated BUY orders."""
from __future__ import annotations

from datetime import datetime
import json
import os
from pathlib import Path
from uuid import uuid4

from .core import IST


class EntryControlError(ValueError):
    pass


def control_path(state_path):
    return Path(state_path).with_name("entry-control.json")


def read_control(path, strict=False):
    path = Path(path)
    # A dangling or redirected halt file is not equivalent to 'no halt'.
    if path.is_symlink():
        if strict:
            raise EntryControlError("entry control path must not be a symlink")
        return {"halted": True, "reason": "ENTRY_CONTROL_INVALID",
                "changed_at": None}
    if not path.exists():
        return {"halted": False, "reason": "", "changed_at": None}
    try:
        if not path.is_file():
            raise EntryControlError("control file is not regular")
        if path.stat().st_size > 4096:
            raise EntryControlError("control file oversized")
        doc = json.loads(path.read_text(encoding="utf-8"))
        if (not isinstance(doc, dict) or set(doc) != {"version", "halted", "reason",
                "changed_at", "orders_possible"} or doc["version"] != 1 or
                type(doc["halted"]) is not bool or doc["orders_possible"] is not False or
                not isinstance(doc["reason"], str) or len(doc["reason"]) > 200 or
                not isinstance(doc["changed_at"], str) or
                datetime.fromisoformat(doc["changed_at"]).tzinfo is None):
            raise EntryControlError("control file invalid")
        return {"halted": doc["halted"], "reason": doc["reason"],
                "changed_at": doc["changed_at"]}
    except (OSError, ValueError, TypeError, KeyError, UnicodeError):
        if strict:
            raise EntryControlError("entry control schema invalid")
        # A damaged control file must never silently re-enable entries.
        return {"halted": True, "reason": "ENTRY_CONTROL_INVALID",
                "changed_at": None}


def set_control(path, halted, reason="", now=None):
    if type(halted) is not bool or not isinstance(reason, str) or len(reason) > 200:
        raise EntryControlError("invalid entry control request")
    path = Path(path)
    if path.is_symlink():
        raise EntryControlError("entry control path must not be a symlink")
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = {"version": 1, "halted": halted, "reason": reason.strip(),
           "changed_at": (now or datetime.now(IST)).astimezone(IST).isoformat(),
           "orders_possible": False}
    temporary = path.with_name(path.name + "." + uuid4().hex + ".tmp")
    try:
        with temporary.open("x", encoding="utf-8") as handle:
            handle.write(json.dumps(doc, sort_keys=True) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        if path.is_symlink():
            raise EntryControlError("entry control path changed to a symlink")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return read_control(path)
