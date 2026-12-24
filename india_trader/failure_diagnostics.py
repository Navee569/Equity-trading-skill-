"""Credential-free failure details, separate from authoritative paper state."""
from __future__ import annotations

import ast
from functools import lru_cache
from datetime import datetime
from pathlib import Path
import hashlib
import json
import re
import traceback

from .quote_observation import TIMING_CODES, BOOK_CODES

MAX_RECORD_BYTES = 16_000
MAX_RECORDS = 10_000
RETENTION_DAYS = 30
CATEGORIES = frozenset(("AUTH", "RATE_LIMIT", "OUTAGE", "HTTP_ERROR", "INVALID_DATA",
    "UNAVAILABLE", "MARKET_STATUS_OR_FEED_UNAVAILABLE"))
ERRORS = frozenset(("ValueError", "TypeError", "KeyError", "IndexError", "AttributeError",
    "OSError", "PermissionError", "FileNotFoundError", "TimeoutError", "ConnectionError",
    "HTTPError", "URLError", "JSONDecodeError", "UnicodeDecodeError", "OverflowError",
    "FeedUnavailable", "DataError", "SnapshotError", "LifecycleError", "OvernightError",
    "DeploymentError", "EventEvidenceError", "EligibilityError", "DonchianError",
    "ORBGeminiError", "CommitteeError", "TimeoutExpired", "BrokenPipeError",
    "EvidenceRecoveryError", "PriceReportError", "ActionUnavailable", "MomentumError",
    "CorporateNormalizationError", "NSEActionError", "PrevCloseEvidenceError", "CredentialError"))
CODES = CATEGORIES | TIMING_CODES | BOOK_CODES | frozenset(("FAILED", "NOT_CONFIGURED", "NEEDS_OLDER_HISTORY",
    "NOT_SUPPORTED_FOR_BSE", "OVERLAP_UNVERIFIED", "INVALID_RESPONSE", "TIMEOUT",
    "PROCESS_FAILED", "STATE_MISSING", "STATE_OR_PROCESS_ERROR", "CHILD_PROCESS_FAILED",
    "OVERNIGHT_CYCLE_FAILED", "OVERNIGHT_ATTENTION_REQUIRED", "EXIT_DATA_UNAVAILABLE",
    "EOD_ERROR", "EOD_RISK_CHECK_FAILED", "MONITOR_DATA_BLOCKED", "SETTLEMENT_BLOCKED",
    "SCREEN_STALE_EOD", "SCREEN_NOT_ELIGIBLE", "ACCOUNT_NOT_INITIALIZED",
    "PROTECTIVE_EXIT_PENDING", "EOD_PROTECTIVE_RISK_UNRESOLVED",
    "EOD_RISK_EVIDENCE_UNAVAILABLE", "EXIT_EVIDENCE_INVALID", "FILL_EVIDENCE_INVALID",
    "TARGET_SPREAD_TOO_WIDE", "ORB_PROTECTIVE_QUOTE_UNAVAILABLE",
    "PROTECTIVE_EXIT_PERSISTED_CANDLE_UNAVAILABLE", "PROTECTIVE_QUOTE_UNVERIFIED",
    "FEED_UNAVAILABLE_PROTECTION_PENDING", "CANDLE_DATA_UNAVAILABLE_PROTECTION_PENDING",
    "INSUFFICIENT_PAPER_DEPTH", "STATE_VALIDATION", "CREDENTIAL_RESOLUTION",
    "CHILD_PROCESS", "CHILD_RESPONSE", "PROTECTIVE_SNAPSHOT", "PROTECTIVE_QUOTE_FALLBACK",
    "PROTECTIVE_FILL", "OVERNIGHT_CYCLE", "EOD_SCAN", "EOD_RISK_CHECK",
    "PROTECTIVE_FIVE_MINUTE_BARS", "PROTECTIVE_TRAILING", "PROTECTIVE_EXIT",
    "ORB_TIME_EXIT_SESSION_PROOF_CORRUPT", "ORB_TIME_EXIT_SESSION_WINDOW_UNVERIFIED",
    "ORB_TIME_EXIT_TOO_SHORT_FOR_VERIFIED_WINDOW", "ORB_TIME_EXIT_SPECIAL_SESSION_NOT_INDEPENDENTLY_VERIFIED",
    "SOURCE_VALIDATION_FAILED", "DIAGNOSTIC_HISTORY", "ORB_SOURCE_REVALIDATION", "DAILY_HISTORY_RECOVERY", "OVERNIGHT_HISTORY_COLLECTION", "SWING_PREOPEN_CORPORATE_AUDIT", "ORB_PRESELECTION", "QUOTE_VALIDATION", "MARKET_NOT_OPEN", "SESSION_PROOF_UNAVAILABLE", "BROKER_MARKET_NOT_OPEN"))
COLLECTIONS = ("exit_data_unavailable", "exit_unfilled", "exit_risk_blocked", "entry_blocked",
               "protection_data_gaps", "orb_revalidation")
PROVIDERS = frozenset(("UPSTOX", "FYERS", "NSE", "YAHOO", "NSE+YAHOO"))


def _owned_source(module):
    if not isinstance(module, str) or len(module) > 80 or not re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*[.]py", module):
        return frozenset(), frozenset()
    return _parsed_owned_source(module)


@lru_cache(maxsize=256)
def _parsed_owned_source(module):
    """Trust literal raise codes and function names from this package only."""
    if not isinstance(module, str) or len(module) > 80 or not re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*[.]py", module):
        return frozenset(), frozenset()
    path = Path(__file__).parent / module
    try:
        if path.is_symlink() or not path.is_file():
            return frozenset(), frozenset()
        tree = ast.parse(path.read_text(encoding="utf-8-sig"))
    except (OSError, SyntaxError, UnicodeError):
        return frozenset(), frozenset()
    messages, names = set(), set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            names.add(node.name)
        if isinstance(node, ast.Raise) and isinstance(node.exc, ast.Call) and node.exc.args:
            first = node.exc.args[0]
            if isinstance(first, ast.Constant) and isinstance(first.value, str) and len(first.value) <= 160:
                messages.add(first.value)
    return frozenset(messages), frozenset(names)


def _source_owned_reason(message, locations):
    return isinstance(message, str) and isinstance(locations, list) and any(
        isinstance(row, dict) and message in _owned_source(row.get("module"))[0]
        for row in locations[:5])


def exception_details(exc, stage, *, _depth=0):
    """Retain only source-owned literal reasons, never arbitrary exception text or payloads."""
    from .market_data_manager import _category
    category = _category(exc)
    category = category if category in CATEGORIES else "UNAVAILABLE"
    code = exc.args[0] if exc.args and isinstance(exc.args[0], str) else None
    result = {"stage": stage if stage in CODES else "SOURCE_VALIDATION_FAILED",
              "error_category": type(exc).__name__ if type(exc).__name__ in ERRORS else "Error",
              "reason": code if code in CODES else category,
              "locations": [{"module": Path(f.filename).name, "function": f.name,
                             "line": f.lineno}
                            for f in traceback.extract_tb(exc.__traceback__)[-5:]]}
    if _source_owned_reason(code, result["locations"]):
        result["reason"] = code
    if type(getattr(exc, "errno", None)) is int:
        result["errno"] = exc.errno
    if type(getattr(exc, "code", None)) is int and 100 <= exc.code <= 599:
        result["http_status"] = exc.code
    attempts = getattr(exc, "attempts", None)
    if isinstance(attempts, list):
        result["provider_attempts"] = [
            {**{k: v for k, v in row.items() if isinstance(v, str) and
                (k == "source" and v in PROVIDERS or k in ("reason", "status", "validation_code") and v in CODES)},
             **({"failure": _safe(row["failure"])} if isinstance(row.get("failure"), dict) else {})}
            for row in attempts[:6] if isinstance(row, dict)]
    cause = exc.__cause__ if exc.__cause__ is not None else exc.__context__
    if _depth < 2 and cause is not None and cause is not exc:
        result["cause"] = exception_details(cause, stage, _depth=_depth+1)
    return result


def _safe(value, depth=0):
    if depth > 8 or not isinstance(value, dict):
        return {}
    result = {}
    for key, item in value.items():
        if not isinstance(key, str):
            continue
        if key in ("failure", "fallback_failure", "cause", "issue_counts") and isinstance(item, dict):
            result[key] = _safe(item, depth+1)
        elif key in ("provider_attempts", "locations", "strategies", *COLLECTIONS) and isinstance(item, list):
            result[key] = [_safe(row, depth+1) if isinstance(row, dict) else
                           {"ticker": row} for row in item[:16]
                           if isinstance(row, dict) or isinstance(row, str) and
                           re.fullmatch(r"[A-Z0-9][A-Z0-9&._-]{0,31}[.](NS|BO)", row)]
        elif key in ("reason", "status", "stage", "screen_status", "validation_code"):
            result[key] = item if isinstance(item, str) and (item in CODES or
                key == "reason" and _source_owned_reason(item, value.get("locations"))) else "UNCLASSIFIED"
        elif key == "orb_mismatch_fields" and isinstance(item, list):
            allowed = {"trigger_at", "opening_range_high", "opening_range_low", "session_open_price", "initial_stop_inr"}
            result[key] = [field for field in item[:5] if isinstance(field, str) and field in allowed]
        elif key == "error_category":
            result[key] = item if isinstance(item, str) and item in ERRORS else "Error"
        elif key == "source" and isinstance(item, str) and item in PROVIDERS:
            result[key] = item
        elif key in ("strategy", "role") and item in ("intraday", "swing", "positional", "scanner", "paper", "overnight", "committee"):
            result[key] = item
        elif key == "ticker" and isinstance(item, str) and (item == "*" or
                re.fullmatch(r"[A-Z0-9][A-Z0-9&._-]{0,31}[.](NS|BO)", item)):
            result[key] = item
        elif key in ("at", "quote_at", "source_at", "completed_at") and isinstance(item, str):
            try:
                stamp = datetime.fromisoformat(item)
                if stamp.tzinfo is not None and stamp.utcoffset() is not None:
                    result[key] = stamp.isoformat()
            except ValueError:
                pass
        elif key == "module" and isinstance(item, str):
            result[key] = item if any(_owned_source(item)) else "external.py"
        elif key == "function" and isinstance(item, str):
            result[key] = item if item in _owned_source(value.get("module"))[1] else "external"
        elif key.endswith("sha256") and isinstance(item, str) and re.fullmatch(r"[a-f0-9]{64}", item):
            result[key] = item
        elif key in ("line", "errno", "http_status", "remaining_quantity", "stdout_bytes", "stderr_bytes", *COLLECTIONS) and type(item) is int:
            result[key] = max(-1, min(item, 1_000_000_000))
        elif key in ("verified", "exit_intent_persisted", "time_exit_session_proof_missing", "truncated") and type(item) is bool:
            result[key] = item
    return result


def _stderr_stack(stderr):
    """Extract traceback locations only; never retain stderr text or code lines."""
    frames = []
    for line in (stderr or "")[-64_000:].splitlines():
        match = re.fullmatch(r'\s*File "[^"]*[/\\]([A-Za-z_][A-Za-z_0-9]*[.]py)", line ([0-9]{1,8}), in ([A-Za-z_][A-Za-z_0-9]*)\s*', line)
        if match:
            frames.append({"module": match[1], "line": int(match[2]), "function": match[3]})
    return frames[-5:]


def cycle_details(result, stdout="", stderr="", *, failure=None):
    result = result if isinstance(result, dict) else {}
    selected = {key: result[key] for key in (*COLLECTIONS, "failure", "strategies", "at", "completed_at") if key in result}
    if failure is not None:
        selected["failure"] = failure
    if not selected.get("failure") and stderr:
        frames = _stderr_stack(stderr)
        if frames:
            selected["failure"] = {"stage": "CHILD_PROCESS", "locations": frames,
                                   "reason": "CHILD_PROCESS_FAILED"}
    selected["issue_counts"] = {key: len(result[key]) for key in COLLECTIONS if isinstance(result.get(key), list)}
    for name, raw in (("stdout", stdout), ("stderr", stderr)):
        data = raw.encode("utf-8", errors="replace") if isinstance(raw, str) else b""
        selected[name+"_bytes"] = len(data)
        selected[name+"_sha256"] = hashlib.sha256(data).hexdigest()
    return _safe(selected)


def encode(details):
    clean = _safe(details)
    payload = json.dumps(clean, sort_keys=True, allow_nan=False)
    if len(payload.encode("utf-8")) > MAX_RECORD_BYTES:
        clean["truncated"] = True
        for key in ("strategies", *COLLECTIONS):
            if isinstance(clean.get(key), list):
                clean[key] = clean[key][:1]
        payload = json.dumps(clean, sort_keys=True, allow_nan=False)
        if len(payload.encode("utf-8")) > MAX_RECORD_BYTES:
            payload = json.dumps({"truncated": True, "issue_counts": clean.get("issue_counts", {}),
                                  "stdout_sha256": clean.get("stdout_sha256"),
                                  "stderr_sha256": clean.get("stderr_sha256")}, sort_keys=True)
    return payload
