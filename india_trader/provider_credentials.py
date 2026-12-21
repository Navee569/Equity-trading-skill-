"""Private market-data credentials. No order API uses this store."""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta
from pathlib import Path
import re
import secrets

from .core import IST


FIELDS = {"upstox": ("UPSTOX_ANALYTICS_TOKEN",),
          "fyers": ("FYERS_APP_ID", "FYERS_ACCESS_TOKEN")}
UI_FIELDS = {"upstox": ("analytics_token",),
             "fyers": ("app_id", "access_token")}
COMPOSE_FILES = {"UPSTOX_ANALYTICS_TOKEN": "upstox_analytics_token",
                 "FYERS_APP_ID": "fyers_app_id", "FYERS_ACCESS_TOKEN": "fyers_access_token"}
EXPIRY_FIELDS = {"upstox": "UPSTOX_ANALYTICS_EXPIRES_AT",
                 "fyers": "FYERS_ACCESS_EXPIRES_AT"}
EXPIRY_FILES = {"upstox": "upstox_analytics_expires_at",
                "fyers": "fyers_access_expires_at"}
WARNING_WINDOW = {"upstox": timedelta(days=7), "fyers": timedelta(hours=2)}


class CredentialError(ValueError):
    pass


def _expiry(value):
    if not isinstance(value, str) or len(value) > 40 or not value.strip():
        raise CredentialError("credential expiry must be an offset-aware ISO timestamp")
    try:
        result = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError as exc:
        raise CredentialError("credential expiry must be an offset-aware ISO timestamp") from exc
    if result.tzinfo is None:
        raise CredentialError("credential expiry must be an offset-aware ISO timestamp")
    return result.astimezone(IST)


def _validate(provider, payload):
    if provider not in FIELDS or not isinstance(payload, dict) or \
            not set(UI_FIELDS[provider]) <= set(payload) or \
            set(payload) - set(UI_FIELDS[provider]) - {"expires_at"}:
        raise CredentialError("invalid provider credential fields")
    if "expires_at" in payload:
        _expiry(payload["expires_at"])
    for field in UI_FIELDS[provider]:
        value = payload[field]
        upper = 30 if field == "app_id" else 4096
        lower = 4 if field == "app_id" else 16
        if not isinstance(value, str) or not lower <= len(value) <= upper or \
                any(ord(char) < 33 or ord(char) > 126 for char in value) or \
                field == "app_id" and not re.fullmatch(r"[A-Za-z0-9-]{4,30}", value):
            raise CredentialError("credential value is missing or malformed")


def _path(root, provider):
    if provider not in FIELDS:
        raise CredentialError("unknown market-data provider")
    base = Path(root).resolve()
    target = base / "trader/secrets" / (provider + ".json")
    if target.is_symlink() or not target.parent.resolve().is_relative_to(base):
        raise CredentialError("credential path is unsafe")
    return target


def _read_ui(root, provider):
    path = _path(root, provider)
    if not path.is_file():
        return None
    try:
        if path.stat().st_size > 8192:
            raise CredentialError("credential file is oversized")
        doc = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(doc, dict) or doc.get("version") != 1 or \
                doc.get("provider") != provider or \
                not {"version", "provider", *UI_FIELDS[provider]} <= set(doc) or \
                set(doc) - {"version", "provider", *UI_FIELDS[provider], "expires_at"}:
            raise CredentialError("credential file is invalid")
        payload = {field: doc[field] for field in UI_FIELDS[provider]}
        if "expires_at" in doc:
            payload["expires_at"] = doc["expires_at"]
        _validate(provider, payload)
        values = {name: payload[field] for name, field in zip(FIELDS[provider], UI_FIELDS[provider])}
        if "expires_at" in payload:
            values[EXPIRY_FIELDS[provider]] = payload["expires_at"]
        return values
    except (OSError, ValueError, TypeError, UnicodeError) as exc:
        raise CredentialError("credential file is invalid") from exc


def _read_compose(directory, provider):
    if directory is None:
        return None
    paths = [Path(directory) / COMPOSE_FILES[name] for name in FIELDS[provider]]
    if not any(path.is_file() for path in paths):
        return None
    values = {}
    for name, path in zip(FIELDS[provider], paths):
        try:
            if not path.is_file() or path.stat().st_size > 4096:
                raise CredentialError("external credential is incomplete")
            value = path.read_text(encoding="utf-8").strip()
            if not value or any(ord(char) < 33 or ord(char) > 126 for char in value):
                raise CredentialError("external credential is invalid")
            values[name] = value
        except (OSError, UnicodeError) as exc:
            raise CredentialError("external credential is unavailable") from exc
    expiry_path = Path(directory) / EXPIRY_FILES[provider]
    if expiry_path.is_file():
        try:
            if expiry_path.stat().st_size > 80:
                raise CredentialError("external credential expiry is invalid")
            raw_expiry = expiry_path.read_text(encoding="utf-8").strip()
            values[EXPIRY_FIELDS[provider]] = _expiry(raw_expiry).isoformat()
        except (OSError, UnicodeError) as exc:
            raise CredentialError("external credential expiry is unavailable") from exc
    return values


def _source(root, provider, environ, compose_dir):
    external = _read_compose(compose_dir, provider)
    if external is not None:
        return "compose_secret", external
    if any(name in environ for name in FIELDS[provider]):
        values = {name: environ.get(name, "") for name in FIELDS[provider]}
        if environ.get(EXPIRY_FIELDS[provider]):
            values[EXPIRY_FIELDS[provider]] = environ[EXPIRY_FIELDS[provider]]
        return "environment", values
    saved = _read_ui(root, provider)
    return ("dashboard", saved) if saved is not None else ("none", {})


def resolve_credentials(root=None, environ=None, compose_dir="/run/secrets", now=None):
    """Resolve complete provider pairs, including direct workers' mounted secrets.

    An explicit compose_dir=None disables mounted-secret lookup for callers
    that need an isolated environment/dashboard-only resolution.
    """
    root = Path.cwd() if root is None else Path(root)
    environ = os.environ if environ is None else environ
    now = (now or datetime.now(IST)).astimezone(IST)
    result = {}
    for provider in FIELDS:
        try:
            _, values = _source(root, provider, environ, compose_dir)
        except CredentialError:
            values = {}
        expiry_raw = values.get(EXPIRY_FIELDS[provider])
        try:
            expires = _expiry(expiry_raw) if expiry_raw else None
        except CredentialError:
            continue
        if all(values.get(name) for name in FIELDS[provider]) and \
                (expires is None or now < expires):
            result.update(values)
    return result


def get_credential(name, root=None, now=None):
    if name not in COMPOSE_FILES:
        raise CredentialError("unknown credential name")
    return resolve_credentials(root, now=now).get(name, "")


def credential_status(root=None, environ=None, compose_dir="/run/secrets", now=None):
    root = Path.cwd() if root is None else Path(root)
    environ = os.environ if environ is None else environ
    now = (now or datetime.now(IST)).astimezone(IST)
    result = {}
    for provider in FIELDS:
        try:
            source, values = _source(root, provider, environ, compose_dir)
            configured = all(bool(values.get(name)) for name in FIELDS[provider])
            expiry_raw = values.get(EXPIRY_FIELDS[provider])
            expiry = _expiry(expiry_raw) if expiry_raw else None
            if not configured:
                state = "INCOMPLETE" if source != "none" else "NOT_CONFIGURED"
            elif expiry is None:
                state = "EXPIRY_UNKNOWN"
            elif now >= expiry:
                state = "EXPIRED"
            elif expiry - now <= WARNING_WINDOW[provider]:
                state = "EXPIRING_SOON"
            else:
                state = "CONFIGURED"
            result[provider] = {"configured": configured, "source": source,
                                "ui_managed": _path(root, provider).is_file(),
                                "status": state, "expiry_at": expiry.isoformat() if expiry else None,
                                "expiry_known": expiry is not None,
                                "eligible_for_probe": configured and state != "EXPIRED",
                                "warning": state in ("EXPIRY_UNKNOWN", "EXPIRING_SOON", "EXPIRED")}
        except CredentialError:
            result[provider] = {"configured": False, "source": "error",
                                "ui_managed": False, "status": "STORAGE_ERROR",
                                "expiry_at": None, "expiry_known": False,
                                "eligible_for_probe": False, "warning": True}
    return result


def save_credential(root, provider, payload):
    _validate(provider, payload)
    path = _path(root, provider)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + "." + secrets.token_hex(8) + ".tmp")
    try:
        raw = json.dumps({"version": 1, "provider": provider, **payload},
                         sort_keys=True, ensure_ascii=True) + "\n"
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        if os.name != "nt":
            path.chmod(0o600)
    finally:
        temporary.unlink(missing_ok=True)
    return {"saved": True, "provider": provider,
            "effective": credential_status(root)[provider], "paper_only": True}


def delete_credential(root, provider):
    path = _path(root, provider)
    path.unlink(missing_ok=True)
    return {"deleted": True, "provider": provider,
            "effective": credential_status(root)[provider], "paper_only": True}
