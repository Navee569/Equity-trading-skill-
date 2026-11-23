"""Validated, local UI settings. Never accepts or stores broker credentials."""
from __future__ import annotations

import json
import os
from decimal import InvalidOperation
from pathlib import Path
from uuid import uuid4

from .ai_committee import load_config as load_ai_config
from .market_engine import _settings as validate_market_settings
from .paper_lifecycle import load_config as load_paper_config


FILES = {"ai": "ai_committee.json", "paper": "paper_lifecycle.json",
         "market": "market_engine.json", "notifications": "notifications.json",
         "overnight": "overnight_automation.json", "strategies": "strategies.json"}
DEFAULTS = {"ai": Path("examples/ai_committee_config.json"),
            "paper": Path("examples/paper_lifecycle_config.json")}
NOTIFICATION_DEFAULT = {"browser_events": False, "show_feed_warnings": True}


class SettingsError(ValueError):
    pass


def setting_path(root, kind):
    if kind not in FILES:
        raise SettingsError("unknown settings section")
    return Path(root) / "trader" / "settings" / FILES[kind]


def effective_path(root, kind):
    custom = setting_path(root, kind)
    if custom.is_file():
        return custom
    if kind in DEFAULTS:
        local = Path(root) / DEFAULTS[kind]
        # F11 data roots contain account data, not a second source tree.
        # Use the installed source defaults without creating owner settings.
        return local if local.is_file() else Path(__file__).resolve().parents[1] / DEFAULTS[kind]
    return None


def _read(path, max_bytes=64_000):
    if not path or not path.is_file() or path.stat().st_size > max_bytes:
        raise SettingsError("settings file missing or too large")
    try:
        result = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError) as exc:
        raise SettingsError("settings JSON invalid") from exc
    if not isinstance(result, dict):
        raise SettingsError("settings must be a JSON object")
    return result


def load_settings(root, kind):
    if kind == "strategies":
        from .strategy_controls import load
        return load(root)
    if kind == "overnight":
        from .overnight_settings import load
        result=load(root)
        from .strategy_controls import explicit
        preferences=explicit(root)
        if preferences is not None:
            result["automation_enabled"]=True
            for horizon in ("swing","positional"):
                result[horizon]={**result[horizon],"enabled":preferences[horizon]["enabled"]}
        return result
    if kind == "ai":
        return load_ai_config(effective_path(root, kind))
    if kind == "paper":
        source = effective_path(root, kind)
        validated = load_paper_config(source)
        from .strategy_controls import explicit
        from .strategy_contracts import CANDIDATES
        preferences=explicit(root)
        if preferences is not None:
            validated["intraday_strategy_version"]=preferences["intraday"]["strategy_version"]
            if validated["intraday_strategy_version"]==CANDIDATES["intraday"]:
                validated["ai_debate_enabled"]=False
        return {key: value for key, value in validated.items() if key != "_risk"}
    custom = effective_path(root, kind)
    if kind == "market":
        values=_read(custom) if custom else {}
        from .strategy_controls import explicit
        preferences=explicit(root)
        if preferences is not None:
            values["intraday_strategy_version"]=preferences["intraday"]["strategy_version"]
        return validate_market_settings(**values)
    if kind == "notifications":
        return _read(custom) if custom else dict(NOTIFICATION_DEFAULT)
    raise SettingsError("unknown settings section")


def _validate(kind, payload, temporary):
    if not isinstance(payload, dict):
        raise SettingsError("settings must be a JSON object")
    if kind == "strategies":
        from .strategy_controls import validate
        validate(payload)
    elif kind == "overnight":
        from .overnight_settings import validate
        validate(payload)
    elif kind == "ai":
        load_ai_config(temporary)
    elif kind == "paper":
        load_paper_config(temporary)
    elif kind == "market":
        if set(payload) != set(validate_market_settings()):
            raise SettingsError("all market settings fields are required")
        validate_market_settings(**payload)
    elif kind == "notifications":
        if set(payload) != set(NOTIFICATION_DEFAULT) or \
                any(type(value) is not bool for value in payload.values()):
            raise SettingsError("invalid notification preferences")
    else:
        raise SettingsError("unknown settings section")


def save_settings(root, kind, payload):
    target = setting_path(root, kind)
    previous = load_settings(root, "paper") if kind == "paper" else None
    if kind == "paper" and target.parent.parent.joinpath("state", "paper-lifecycle.json").is_file():
        current = _read(target.parent.parent / "state" / "paper-lifecycle.json", 5_000_000)
        if current.get("initial_capital_inr") != payload.get("initial_capital_inr"):
            raise SettingsError("starting capital is locked once the paper ledger exists")
    target.parent.mkdir(parents=True, exist_ok=True)
    # Each request owns an exclusive temporary file. A predictable shared
    # .json.tmp allowed concurrent UI updates to overwrite each other's
    # validation payload; a preexisting symlink could redirect the write.
    temporary = target.with_name(target.name + "." + uuid4().hex + ".tmp")
    try:
        raw = json.dumps(payload, indent=2, sort_keys=True, allow_nan=False) + "\n"
        if len(raw) > 64_000:
            raise SettingsError("settings too large")
        with temporary.open("x", encoding="utf-8") as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            _validate(kind, payload, temporary)
        except InvalidOperation as exc:
            raise SettingsError("invalid numeric settings") from exc
        except ValueError as exc:
            # The paper-only Decimal helper now normalizes malformed
            # numeric text into ValueError rather than allowing the raw
            # decimal.InvalidOperation to escape. Preserve the UI's
            # established, stable error message for this one case.
            if str(exc) == "invalid decimal money value":
                raise SettingsError("invalid numeric settings") from exc
            raise
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    only_live_ai_switch = previous is not None and all(
        previous.get(key) == payload.get(key)
        for key in set(previous) | set(payload) if key != "ai_debate_enabled")
    return {"section": kind, "saved": True, "restart_workers":
            kind in ("ai", "paper", "market") and not only_live_ai_switch,
            "settings": payload}
