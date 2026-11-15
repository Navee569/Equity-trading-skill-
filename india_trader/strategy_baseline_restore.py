"""Dry-run-first rollback for Stage 1 paper-ledger snapshots.

A restore is limited to the same checkout path and files captured by
strategy_baseline_snapshot. Applying it always creates a fresh pre-restore
snapshot outside both the checkout and source snapshot first.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import sys
import tempfile

from .strategy_baseline_snapshot import (
    MAX_FILE_BYTES, STATE_FILES, SnapshotError, snapshot,
)

EXAMPLE_POLICY = "examples/paper_lifecycle_config.json"
REQUIRED_PATHS = set(STATE_FILES) | {EXAMPLE_POLICY}
MAX_MANIFEST_BYTES = 2_000_000


def _relative_path(value):
    if (not isinstance(value, str) or not value or "\\" in value or
            ":" in value):
        raise SnapshotError("INVALID_SNAPSHOT_PATH")
    path = PurePosixPath(value)
    if (path.is_absolute() or value != path.as_posix() or
            any(part in ("", ".", "..") for part in path.parts)):
        raise SnapshotError("INVALID_SNAPSHOT_PATH")
    allowed = (
        value in REQUIRED_PATHS or
        (len(path.parts) >= 3 and path.parts[:2] == ("trader", "settings")
         and path.suffix.lower() == ".json")
    )
    if not allowed:
        raise SnapshotError("SNAPSHOT_PATH_OUT_OF_SCOPE")
    return Path(*path.parts), value


def _absolute_without_symlinks(path, *, strict=False):
    candidate = Path(path).expanduser().absolute()
    current = Path(candidate.anchor)
    for part in candidate.parts[1:]:
        current = current / part
        if current.is_symlink():
            raise SnapshotError("REFUSE_SYMLINK_PATH_COMPONENT")
    try:
        return candidate.resolve(strict=strict)
    except (OSError, RuntimeError) as exc:
        raise SnapshotError("INVALID_FILESYSTEM_PATH") from exc


def _check_inside_no_symlink(root, relative, *, allow_missing=True):
    target = root.joinpath(*relative.parts)
    current = root
    for index, part in enumerate(relative.parts):
        current = current / part
        if current.is_symlink():
            raise SnapshotError("REFUSE_SYMLINK_RESTORE_TARGET")
        if current.exists():
            resolved = current.resolve(strict=True)
            if not resolved.is_relative_to(root):
                raise SnapshotError("RESTORE_TARGET_ESCAPES_ROOT")
            final = index == len(relative.parts) - 1
            if final and not current.is_file():
                raise SnapshotError("RESTORE_TARGET_NOT_REGULAR_FILE")
        elif not allow_missing and index == len(relative.parts) - 1:
            raise SnapshotError("RESTORE_TARGET_MISSING")
    return target


def _read_manifest(root, snapshot_dir):
    backup = _absolute_without_symlinks(snapshot_dir)
    if backup == root or backup.is_relative_to(root):
        raise SnapshotError("INVALID_OR_IN_ROOT_SNAPSHOT")
    backup = _absolute_without_symlinks(backup, strict=True)
    if not backup.is_dir():
        raise SnapshotError("INVALID_SNAPSHOT_DIRECTORY")
    manifest_path = backup / "manifest.json"
    if (manifest_path.is_symlink() or not manifest_path.is_file() or
            manifest_path.stat().st_size > MAX_MANIFEST_BYTES):
        raise SnapshotError("INVALID_SNAPSHOT_MANIFEST")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise SnapshotError("UNREADABLE_SNAPSHOT_MANIFEST") from exc
    if (not isinstance(manifest, dict) or
            type(manifest.get("schema")) is not int or manifest["schema"] != 1 or
            manifest.get("paper_trading_only") is not True or
            manifest.get("repository_path") != str(root)):
        raise SnapshotError("SNAPSHOT_IDENTITY_OR_SCHEMA_MISMATCH")
    records = manifest.get("files")
    if not isinstance(records, list):
        raise SnapshotError("INVALID_SNAPSHOT_FILE_LIST")
    items = {}
    for record in records:
        if not isinstance(record, dict):
            raise SnapshotError("INVALID_SNAPSHOT_FILE_RECORD")
        relative, name = _relative_path(record.get("path"))
        if name in items:
            raise SnapshotError("DUPLICATE_SNAPSHOT_PATH")
        status = record.get("status")
        payload = backup.joinpath(*relative.parts)
        if any(part.is_symlink() for part in (backup, *payload.parents, payload)):
            raise SnapshotError("REFUSE_SYMLINK_IN_SNAPSHOT")
        if status == "COPIED":
            size = record.get("bytes")
            digest = record.get("sha256")
            if (type(size) is not int or size < 0 or size > MAX_FILE_BYTES or
                    not isinstance(digest, str) or
                    re.fullmatch(r"[0-9a-f]{64}", digest) is None or
                    not payload.is_file() or payload.stat().st_size != size):
                raise SnapshotError("INVALID_SNAPSHOT_PAYLOAD_METADATA")
            sha = hashlib.sha256(payload.read_bytes()).hexdigest()
            if sha != digest:
                raise SnapshotError("SNAPSHOT_PAYLOAD_CHECKSUM_MISMATCH")
        elif status == "ABSENT":
            if payload.exists():
                raise SnapshotError("UNEXPECTED_ABSENT_SNAPSHOT_PAYLOAD")
            if "bytes" in record or "sha256" in record:
                raise SnapshotError("INVALID_ABSENT_SNAPSHOT_RECORD")
        else:
            raise SnapshotError("UNKNOWN_SNAPSHOT_FILE_STATUS")
        items[name] = (relative, status, payload)
    if not REQUIRED_PATHS.issubset(items):
        raise SnapshotError("INCOMPLETE_STAGE1_SNAPSHOT")
    return backup, manifest, items


def _actions(root, items):
    actions = []
    for name, (relative, status, _payload) in sorted(items.items()):
        target = _check_inside_no_symlink(root, relative)
        exists = target.exists()
        action = ("RESTORE" if status == "COPIED" else
                  "REMOVE" if exists else "NO_CHANGE")
        actions.append({"path": name, "action": action})
    return actions


def _write_atomically(target, payload):
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".stage1-restore-",
                                     suffix=".tmp", dir=target.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, target)
    except Exception:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise


def restore_snapshot(root, snapshot_dir, *, apply=False,
                     pre_restore_destination=None):
    """Preview a snapshot restore, or apply it after a separate fresh backup."""
    requested_root = Path(root).expanduser()
    if requested_root.is_symlink():
        raise SnapshotError("RESTORE_ROOT_MUST_NOT_BE_SYMLINK")
    root = requested_root.resolve(strict=True)
    if not root.is_dir():
        raise SnapshotError("RESTORE_ROOT_MUST_BE_DIRECTORY")
    backup, manifest, items = _read_manifest(root, snapshot_dir)
    actions = _actions(root, items)
    if not apply:
        if pre_restore_destination is not None:
            raise SnapshotError("PRE_RESTORE_BACKUP_ONLY_ALLOWED_WITH_APPLY")
        return {"status": "DRY_RUN", "root": str(root),
                "snapshot": str(backup), "actions": actions,
                "paper_trading_only": True}
    if pre_restore_destination is None:
        raise SnapshotError("PRE_RESTORE_BACKUP_REQUIRED")
    before_path = _absolute_without_symlinks(pre_restore_destination)
    if before_path == backup or before_path.is_relative_to(backup):
        raise SnapshotError("PRE_RESTORE_BACKUP_MUST_BE_SEPARATE")
    before = snapshot(root, before_path)
    try:
        records_by_path = {row["path"]: row for row in manifest["files"]}
        for name, (relative, status, payload) in sorted(items.items()):
            target = _check_inside_no_symlink(root, relative)
            if status == "COPIED":
                content = payload.read_bytes()
                if len(content) > MAX_FILE_BYTES:
                    raise SnapshotError("SNAPSHOT_PAYLOAD_TOO_LARGE")
                record = records_by_path[name]
                if (len(content) != record["bytes"] or
                        hashlib.sha256(content).hexdigest() != record["sha256"]):
                    raise SnapshotError("SNAPSHOT_PAYLOAD_CHANGED_DURING_RESTORE")
                _write_atomically(target, content)
            elif target.exists():
                target.unlink()
    except Exception as exc:
        raise SnapshotError(
            "RESTORE_FAILED_PRESTATE_SNAPSHOT_RETAINED_AT: " +
            str(before_path)
        ) from exc
    return {"status": "APPLIED", "root": str(root),
            "snapshot": str(backup), "pre_restore_snapshot": str(before_path),
            "actions": actions, "paper_trading_only": True,
            "restored_git_head": manifest.get("git_head")}


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Dry-run-first Stage 1 paper snapshot rollback")
    parser.add_argument("--root", required=True,
                        help="Exact checkout path recorded in the snapshot")
    parser.add_argument("--snapshot", required=True,
                        help="Private directory created by strategy_baseline_snapshot")
    parser.add_argument("--apply", action="store_true",
                        help="Apply the restore after making a fresh backup")
    parser.add_argument("--pre-restore-destination",
                        help="New private directory outside root and source snapshot")
    args = parser.parse_args(argv)
    try:
        result = restore_snapshot(
            args.root, args.snapshot, apply=args.apply,
            pre_restore_destination=args.pre_restore_destination)
    except SnapshotError as exc:
        print(json.dumps({"status": "REFUSED", "reason": str(exc)},
                         indent=2, sort_keys=True), file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

