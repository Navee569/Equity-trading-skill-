"""Server-side AI API keys. Never return key material from status endpoints."""
from __future__ import annotations

import json
import os
import csv
from pathlib import Path
import re
import subprocess
import uuid
from datetime import datetime

from .core import IST

PROVIDERS = {"gemini": "GEMINI_API_KEY", "groq": "GROQ_API_KEY",
             "openrouter": "OPENROUTER_API_KEY", "mistral": "MISTRAL_API_KEY"}


class AIKeyError(ValueError):
    pass


def _path(root, provider):
    if provider not in PROVIDERS:
        raise AIKeyError("unknown AI provider")
    base = Path(root).resolve()
    target = base / "trader" / "secrets" / "ai" / (provider + ".json")
    if target.is_symlink() or not target.parent.resolve().is_relative_to(base):
        raise AIKeyError("unsafe AI key path")
    return target


def _valid_key(value):
    return isinstance(value, str) and 16 <= len(value) <= 4096 and bool(
        re.fullmatch(r"[\x21-\x7e]+", value))


def _restrict_directory(path):
    if os.name != "nt":
        path.chmod(0o700)
        return
    try:
        identity = subprocess.run(["whoami", "/user", "/fo", "csv", "/nh"],
                                  check=True, capture_output=True, text=True, timeout=5)
        sid = next(csv.reader(identity.stdout.splitlines()))[-1]
        if not re.fullmatch(r"S-1-[0-9-]+", sid):
            raise AIKeyError("cannot identify Windows account for AI secrets")
        subprocess.run(["icacls", str(path), "/inheritance:r", "/grant:r",
                        f"*{sid}:(OI)(CI)(F)", "*S-1-5-18:(OI)(CI)(F)",
                        "*S-1-5-32-544:(OI)(CI)(F)"],
                       check=True, capture_output=True, timeout=10)
    except (OSError, ValueError, subprocess.SubprocessError, StopIteration) as exc:
        raise AIKeyError("could not restrict AI secrets directory") from exc


def get_key(root, provider, environ=None):
    path = _path(root, provider)
    environ = os.environ if environ is None else environ
    external = environ.get(PROVIDERS[provider], "")
    if external:
        if not _valid_key(external):
            raise AIKeyError("invalid external AI key")
        return external
    if not path.exists():
        return ""
    try:
        if path.stat().st_size > 8192:
            raise AIKeyError("invalid AI key file")
        data = json.loads(path.read_text(encoding="utf-8"))
        if set(data) != {"version", "provider", "key"} or data["version"] != 1 or \
                data["provider"] != provider or not _valid_key(data["key"]):
            raise AIKeyError("invalid AI key file")
        return data["key"]
    except (OSError, UnicodeError, ValueError, TypeError, KeyError) as exc:
        raise AIKeyError("invalid AI key file") from exc


def save_key(root, provider, payload):
    path = _path(root, provider)
    if not isinstance(payload, dict) or set(payload) != {"key"} or \
            not _valid_key(payload["key"]):
        raise AIKeyError("invalid AI key")
    path.parent.mkdir(parents=True, exist_ok=True)
    _restrict_directory(path.parent)
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        with temporary.open("w", encoding="utf-8") as handle:
            json.dump({"version": 1, "provider": provider, "key": payload["key"]}, handle)
        if os.name != "nt":
            temporary.chmod(0o600)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return status(root)[provider]


def remove_key(root, provider):
    _path(root, provider).unlink(missing_ok=True)
    return status(root)[provider]


def _health_path(root, provider):
    _path(root, provider)
    return Path(root) / "trader" / "state" / "ai-provider-health" / (provider + ".json")


def record_health(root, provider, category=None, success=False):
    path = _health_path(root, provider)
    path.parent.mkdir(parents=True, exist_ok=True)
    previous = {}
    if path.is_file():
        try:
            previous = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
    data = {"last_success_at": datetime.now(IST).isoformat() if success else
            previous.get("last_success_at"), "last_error_category": None if success else category}
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        temporary.write_text(json.dumps(data), encoding="utf-8")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def status(root, environ=None):
    environ = os.environ if environ is None else environ
    result = {}
    for provider, name in PROVIDERS.items():
        path = _path(root, provider)
        source = "environment" if environ.get(name) else "dashboard" if path.is_file() else "none"
        try:
            configured = bool(get_key(root, provider, environ))
        except AIKeyError:
            configured = False
        health = {}
        health_path = _health_path(root, provider)
        if health_path.is_file() and health_path.stat().st_size < 4096:
            try:
                health = json.loads(health_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                pass
        error = health.get("last_error_category")
        result[provider] = {"configured": configured, "source": source,
                            "ui_managed": path.is_file(),
                            "status": ("KEY_MISSING" if not configured else "RATE_LIMITED"
                                       if error in ("AI_RATE_LIMIT", "AI_USAGE_LIMIT") else
                                       "ERROR" if error else "READY"),
                            "last_success_at": health.get("last_success_at"),
                            "last_error_category": health.get("last_error_category")}
    return result
