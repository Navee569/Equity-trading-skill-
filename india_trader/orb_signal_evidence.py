"""Reproducible completed-bar ORB handoffs; diagnostics never authorize trades."""
from __future__ import annotations

from datetime import datetime, timedelta
import hashlib
import json
import os
from pathlib import Path
import re

from .auto_paper_broker import dec
from .core import IST, symbol, completed_bar_age_limit
from .orb_gemini import ORBGeminiError, PROFILE, _minutes, _time, first_signal

FIELDS = {
    "trigger_at": "trigger_at", "or_high": "opening_range_high",
    "or_low": "opening_range_low", "session_open_price": "session_open_price",
    "stop_inr": "initial_stop_inr",
}
MAX_BYTES = 64_000
MAX_PER_DAY = 1_024
RETENTION_DAYS = 30


def _bytes(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _folder(root, day):
    base = Path(root).resolve()
    folder = base / "trader/state/orb-signal-evidence" / day.isoformat()
    # Resolve before creating/writing: redirected parents must never escape root.
    if not folder.resolve().is_relative_to(base) or any(
            p.is_symlink() for p in (folder, *list(folder.parents)[:3])):
        raise ORBGeminiError("ORB_EVIDENCE_PATH_UNSAFE")
    return folder


def _prune(root, day):
    """Only this module's expired, regular content-addressed files may expire."""
    parent = _folder(root, day).parent
    if not parent.exists():
        return
    for folder in parent.iterdir():
        if (folder.is_symlink() or not folder.is_dir() or
                not folder.resolve().is_relative_to(parent.resolve())):
            continue
        try:
            stamp = datetime.strptime(folder.name, "%Y-%m-%d").date()
        except ValueError:
            continue
        if stamp >= day - timedelta(days=RETENTION_DAYS):
            continue
        for path in folder.iterdir():
            if (not path.is_symlink() and path.is_file() and
                    re.fullmatch(r"[a-f0-9]{64}[.]json", path.name)):
                path.unlink()
        try:
            folder.rmdir()
        except OSError:
            pass  # Never remove unrelated files or directories recursively.


def snapshot(ticker, source, clock, *, signal=None, error_code=None):
    if symbol(ticker, "NSE") != ticker:
        raise ORBGeminiError("ORB_EVIDENCE_TICKER_INVALID")
    if source.get("provider") not in ("UPSTOX", "FYERS") or source.get("entry_ready") is not True:
        raise ORBGeminiError("ORB_ATR_PROVIDER_NOT_VERIFIED")
    completed = _minutes(source["bars"], clock)
    prior = [row for row in completed if row["at"].date() < clock.date()][-15:]
    today = [row for row in completed if row["at"].date() == clock.date()]
    rows = [{"timestamp": row["at"].isoformat(), **{
        key: format(row[key].normalize(), "f") for key in ("open", "high", "low", "close", "volume")}}
        for row in (*prior, *today)]
    if len(rows) > 100:
        raise ORBGeminiError("ORB_EVIDENCE_TOO_MANY_BARS")
    return {"schema": 1, "ticker": ticker, "strategy_version": PROFILE,
            "provider": source["provider"], "observed_at": clock.isoformat(),
            "bars": rows, "bars_sha256": hashlib.sha256(_bytes(rows)).hexdigest(),
            "signal": ({key: signal[key] for key in (
                "at", "trigger_at", "or_high", "or_low", "session_open_price", "signal_close",
                "atr14_5m", "stop_inr", "volume_multiple", "expires_at", "strategy_version")}
                if signal is not None else None),
            "error_code": error_code,
            "paper_only": True, "orders_possible": False}


def save(root, evidence):
    raw = _bytes(evidence)
    if len(raw) > MAX_BYTES:
        raise ORBGeminiError("ORB_EVIDENCE_TOO_LARGE")
    day = _time(evidence["observed_at"]).date()
    _prune(root, day)
    folder = _folder(root, day)
    folder.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(raw).hexdigest()
    path = folder / (digest + ".json")
    if path.is_symlink():
        raise ORBGeminiError("ORB_EVIDENCE_PATH_UNSAFE")
    if path.exists():
        if path.read_bytes() != raw:
            raise ORBGeminiError("ORB_EVIDENCE_HASH_MISMATCH")
        return digest
    if sum(1 for p in folder.iterdir() if p.is_file()) >= MAX_PER_DAY:
        raise ORBGeminiError("ORB_EVIDENCE_DAILY_LIMIT")
    # Exclusive content-addressed writes never overwrite an earlier observation.
    try:
        with path.open("xb") as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
    except FileExistsError:
        if path.is_symlink() or path.read_bytes() != raw:
            raise ORBGeminiError("ORB_EVIDENCE_HASH_MISMATCH")
    return digest


def load(root, day, digest):
    if not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest):
        raise ORBGeminiError("ORB_EVIDENCE_REFERENCE_INVALID")
    path = _folder(root, day) / (digest + ".json")
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_BYTES:
        raise ORBGeminiError("ORB_EVIDENCE_UNAVAILABLE")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ORBGeminiError("ORB_EVIDENCE_HASH_MISMATCH")
    doc = json.loads(raw)
    if (not isinstance(doc, dict) or doc.get("schema") != 1 or
            doc.get("strategy_version") != PROFILE or doc.get("paper_only") is not True or
            doc.get("orders_possible") is not False or doc.get("provider") not in ("UPSTOX", "FYERS") or
            _time(doc["observed_at"]).date() != day or
            hashlib.sha256(_bytes(doc["bars"])).hexdigest() != doc.get("bars_sha256")):
        raise ORBGeminiError("ORB_EVIDENCE_INVALID")
    return doc


def differences(signal, raw):
    changed = []
    for expected_key, raw_key in FIELDS.items():
        if expected_key == "trigger_at":
            different = _time(signal[expected_key]) != _time(raw[raw_key])
        elif expected_key == "stop_inr":
            # Preserve the original one-paise stop comparison tolerance.
            different = abs(dec(signal[expected_key])-dec(raw[raw_key])) > dec(".01")
        else:
            different = dec(signal[expected_key]) != dec(raw[raw_key])
        if different:
            changed.append(raw_key)
    return changed


def verify_scanner(root, raw):
    digest = raw.get("orb_scanner_evidence_sha256")
    if digest is None:
        return None  # Pre-fix signals remain subject to all original entry gates.
    clock = _time(raw["recorded_at"])
    doc = load(root, clock.date(), digest)
    if (doc.get("ticker") != raw.get("ticker") or doc["provider"] != raw.get("source_5m") or
            _time(doc["observed_at"]) > clock or doc.get("signal") is None):
        raise ORBGeminiError("ORB_SCANNER_EVIDENCE_IDENTITY_MISMATCH")
    replayed = first_signal(doc["bars"], _time(doc["observed_at"]), session_normal=True)
    if replayed != doc["signal"] or differences(replayed, raw):
        raise ORBGeminiError("ORB_SCANNER_EVIDENCE_SIGNAL_MISMATCH")
    if (any(dec(replayed[key]) != dec(raw[key]) for key in (
            "signal_close", "atr14_5m", "volume_multiple")) or
            _time(replayed["expires_at"]) != _time(raw["expires_at"]) or
            raw.get("strategy_version") != PROFILE):
        raise ORBGeminiError("ORB_SCANNER_EVIDENCE_SIGNAL_MISMATCH")
    return doc


def fresh_source(source, now):
    completed = _minutes(source["bars"], now)
    if not completed or completed[-1]["at"].date() != now.date() or not (
            0 <= (now - completed[-1]["at"] - timedelta(minutes=5)).total_seconds()
            <= completed_bar_age_limit(5)):
        raise ORBGeminiError("ORB_FINAL_FIVE_MINUTE_BAR_STALE")
