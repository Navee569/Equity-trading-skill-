"""Archive a flat paper ledger and start a separately identified paper portfolio."""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal, InvalidOperation
import base64
import hashlib
import json
import os
import time
from pathlib import Path
import re
import uuid

from .core import IST
from .entry_control import control_path, read_control, set_control
from .paper_lifecycle import _blank, _state, _state_lock, load_config
from .paper_accounting import report
from .web_settings import load_settings, save_settings


class PortfolioError(ValueError):
    pass


def _journal_path(root):
    return Path(root).resolve() / "trader/state/portfolio-transition.json"


def _atomic_bytes(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        with temporary.open("xb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        for attempt in range(4):
            try:
                os.replace(temporary, path)
                break
            except PermissionError:
                if os.name != "nt" or attempt == 3:
                    raise
                time.sleep((0.01, 0.03, 0.06)[attempt])
    finally:
        temporary.unlink(missing_ok=True)


def _recover_locked(root):
    journal_path = _journal_path(root)
    if not journal_path.is_file():
        return False
    if journal_path.stat().st_size > 16_000_000:
        raise PortfolioError("portfolio transition journal is oversized; entries remain halted")
    try:
        item = json.loads(journal_path.read_text(encoding="utf-8"))
        if not isinstance(item, dict) or set(item) != {"version", "old_state", "old_settings",
                "old_id", "new_id", "new_capital", "request_id"} or item["version"] != 1 or \
                not re.fullmatch(r"paper-[a-f0-9]{16}", item["new_id"]) or \
                item["old_id"] is not None and not re.fullmatch(r"[A-Za-z0-9-]{1,80}", item["old_id"]):
            raise ValueError("invalid transition journal")
        old_state = (base64.b64decode(item["old_state"], validate=True)
                     if item["old_state"] is not None else None)
        old_settings = (base64.b64decode(item["old_settings"], validate=True)
                        if item["old_settings"] is not None else None)
        if any(data is not None and len(data) > 5_000_000 for data in (old_state, old_settings)):
            raise ValueError("transition backup too large")
    except (OSError, ValueError, TypeError, KeyError, base64.binascii.Error) as exc:
        raise PortfolioError("portfolio transition journal invalid; entries remain halted") from exc
    state_path, settings_path, archive_root = _paths(root)
    archive_folder = archive_root / item["old_id"] if item["old_id"] else None
    completed = False
    try:
        if state_path.is_file() and settings_path.is_file():
            current_state = json.loads(state_path.read_text(encoding="utf-8"))
            current_settings = json.loads(settings_path.read_text(encoding="utf-8"))
            completed = (current_state.get("portfolio_id") == item["new_id"] and
                         current_state.get("creation_request_id") == item["request_id"] and
                         current_settings.get("initial_capital_inr") == item["new_capital"] and
                         (archive_folder is None or (archive_folder / "manifest.json").is_file()))
    except (OSError, ValueError, TypeError, AttributeError):
        completed = False
    if not completed:
        if old_settings is None:
            settings_path.unlink(missing_ok=True)
        else:
            _atomic_bytes(settings_path, old_settings)
        if old_state is None:
            state_path.unlink(missing_ok=True)
        else:
            _atomic_bytes(state_path, old_state)
        if archive_folder and archive_folder.is_dir() and not archive_folder.is_symlink():
            manifest = archive_folder / "manifest.json"
            if manifest.is_file():
                try:
                    ownership = json.loads(manifest.read_text(encoding="utf-8"))
                except (OSError, ValueError) as exc:
                    raise PortfolioError("archive ownership unknown; entries remain halted") from exc
                if ownership.get("request_id") != item["request_id"]:
                    raise PortfolioError("archive belongs to another request; entries remain halted")
            for child in archive_folder.iterdir():
                if child.name not in {"ledger.json", "settings.json", "report.json", "manifest.json"} or \
                        not child.is_file() or child.is_symlink():
                    raise PortfolioError("unexpected archive content; entries remain halted")
                child.unlink()
            archive_folder.rmdir()
    journal_path.unlink()
    return completed


def recover_transition(root):
    """Finish or roll back an interrupted transition before reading paper state."""
    if not _journal_path(root).is_file():
        return False
    state_path, _, _ = _paths(root)
    set_control(control_path(state_path), True, "Recovering paper portfolio transition")
    with _state_lock(state_path):
        return _recover_locked(root)


def _paths(root):
    root = Path(root).resolve()
    return root / "trader/state/paper-lifecycle.json", root / "trader/settings/paper_lifecycle.json", \
        root / "trader/archive/paper-portfolios"


def list_portfolios(root):
    state_path, _, archive_root = _paths(root)
    active = None
    if state_path.is_file():
        cfg = load_config(Path(root) / "trader/settings/paper_lifecycle.json" if
                          (Path(root) / "trader/settings/paper_lifecycle.json").is_file() else
                          Path(root) / "examples/paper_lifecycle_config.json")
        state = _state(state_path, cfg)
        active = {"id": state.get("portfolio_id", "legacy"),
                  "initial_capital_inr": state["initial_capital_inr"], "active": True}
    archived = []
    if archive_root.is_dir():
        for item in sorted(archive_root.iterdir(), reverse=True):
            path = item / "manifest.json"
            if item.is_dir() and path.is_file() and path.stat().st_size < 8192:
                doc = json.loads(path.read_text(encoding="utf-8"))
                archived.append({key: doc[key] for key in
                                 ("id", "archived_at", "initial_capital_inr", "order_count", "trade_count")})
    return {"active": active, "archived": archived, "paper_only": True}


def archived_portfolio(root, portfolio_id):
    if not re.fullmatch(r"[A-Za-z0-9-]{1,80}", portfolio_id):
        raise PortfolioError("invalid portfolio ID")
    _, _, archive_root = _paths(root)
    folder = archive_root / portfolio_id
    if not folder.is_dir():
        raise PortfolioError("archived portfolio not found")
    return {"manifest": json.loads((folder / "manifest.json").read_text(encoding="utf-8")),
            "report": json.loads((folder / "report.json").read_text(encoding="utf-8")),
            "paper_only": True}


def start_new(root, payload):
    if not isinstance(payload, dict) or set(payload) != {"initial_capital_inr", "confirmation", "request_id"} or \
            payload["confirmation"] != "START NEW PAPER PORTFOLIO" or \
            not isinstance(payload["request_id"], str) or not re.fullmatch(
                r"[a-f0-9-]{36}", payload["request_id"]):
        raise PortfolioError("explicit confirmation and request ID required")
    try:
        amount = Decimal(str(payload["initial_capital_inr"]))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise PortfolioError("invalid starting capital") from exc
    if not amount.is_finite() or amount < 1000 or amount > 100_000_000 or \
            amount.as_tuple().exponent < -2:
        raise PortfolioError("starting capital must be ₹1,000–₹10 crore with paise precision")
    state_path, settings_path, archive_root = _paths(root)
    control = control_path(state_path)
    # Persist the halt before waiting for any in-flight cycle. Protective exits remain active.
    set_control(control, True, "New paper portfolio transition")
    with _state_lock(state_path):
        _recover_locked(root)
        current = load_settings(root, "paper")
        previous_state = state_path.read_bytes() if state_path.is_file() else None
        previous_settings = settings_path.read_bytes() if settings_path.is_file() else None
        if previous_state:
            state = _state(state_path, load_config(settings_path if settings_path.is_file() else
                                                   Path(root) / "examples/paper_lifecycle_config.json"))
            if state.get("creation_request_id") == payload["request_id"]:
                if state.get("initial_capital_inr") != float(amount):
                    raise PortfolioError("request ID was already used with different capital")
                return {"id": state.get("portfolio_id"), "already_created": True,
                        "paper_only": True}
            if state["positions"] or any(o.get("status") in ("PENDING", "PARTIAL")
                                          for o in state["orders"]):
                raise PortfolioError("close open paper positions and pending orders before archiving")
            old_id = state.get("portfolio_id") or "legacy-" + hashlib.sha256(previous_state).hexdigest()[:16]
            if not isinstance(old_id, str) or not re.fullmatch(r"[A-Za-z0-9-]{1,80}", old_id):
                raise PortfolioError("invalid existing portfolio ID")
            if (archive_root / old_id).exists():
                raise PortfolioError("archive ID already exists; no reset performed")
        else:
            state, old_id = None, None
        new_id = "paper-" + uuid.uuid4().hex[:16]
        updated = {**current, "initial_capital_inr": float(amount)}
        # Validate the complete new configuration before touching the old state.
        preview = settings_path.with_name("paper_lifecycle.preview.json")
        try:
            preview.parent.mkdir(parents=True, exist_ok=True)
            preview.write_text(json.dumps(updated), encoding="utf-8")
            validated = load_config(preview)
        finally:
            preview.unlink(missing_ok=True)
        fresh = _blank(validated)
        fresh["portfolio_id"] = new_id
        fresh["creation_request_id"] = payload["request_id"]
        fresh["created_at"] = datetime.now(IST).isoformat()
        fresh["blocked_signal_ids"] = (list(dict.fromkeys(
            state.get("blocked_signal_ids", []) + state.get("seen_signals", []))) if state else [])
        archive_folder = None
        journal = {"version": 1,
                   "old_state": base64.b64encode(previous_state).decode() if previous_state is not None else None,
                   "old_settings": base64.b64encode(previous_settings).decode() if previous_settings is not None else None,
                   "old_id": old_id, "new_id": new_id, "new_capital": float(amount),
                   "request_id": payload["request_id"]}
        try:
            _atomic_bytes(_journal_path(root), json.dumps(journal).encode("utf-8"))
            if state is not None:
                archive_root.mkdir(parents=True, exist_ok=True)
                archive_folder = archive_root / old_id
                if archive_folder.exists():
                    raise PortfolioError("archive ID already exists; no reset performed")
                archive_folder.mkdir()
                (archive_folder / "ledger.json").write_bytes(previous_state)
                (archive_folder / "settings.json").write_bytes(previous_settings or json.dumps(current).encode())
                (archive_folder / "report.json").write_text(json.dumps(report(state)), encoding="utf-8")
                manifest = {"id": old_id, "archived_at": datetime.now(IST).isoformat(),
                            "initial_capital_inr": state["initial_capital_inr"],
                            "order_count": len(state["orders"]), "trade_count": len(state["trades"]),
                            "next_portfolio_id": new_id, "request_id": payload["request_id"]}
                (archive_folder / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
            save_settings(root, "paper", updated) if state is None else _replace_settings(settings_path, updated)
            _atomic_bytes(state_path, json.dumps(fresh, allow_nan=False).encode("utf-8"))
            _journal_path(root).unlink()
        except Exception:
            _recover_locked(root)
            raise
        return {"id": new_id, "archived_id": old_id, "already_created": False,
                "entries_halted": read_control(control)["halted"], "paper_only": True}


def _replace_settings(path, payload):
    temporary = path.with_suffix(".new")
    temporary.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(temporary, path)
