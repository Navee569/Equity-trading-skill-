"""Read-only deployment baseline snapshot for Stage 1 strategy migration.

Run ON the deployment host before replacing a container or migrating a ledger.
This utility neither edits the live repository nor starts/stops any worker.
Keep the destination private and outside the Git checkout.
"""
from __future__ import annotations

import argparse
import csv
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess


class SnapshotError(ValueError):
    pass


MAX_FILE_BYTES = 12_000_000
STATE_FILES = (
    "trader/state/paper-lifecycle.json",
    "trader/state/overnight/swing/ledger.json",
    "trader/state/overnight/positional/ledger.json",
    "trader/state/overnight-automation.json",
    "trader/state/market-engine.json",
)
SETTINGS = Path("trader/settings")


def _git(root, *arguments):
    proc = subprocess.run(["git", "-C", str(root), *arguments],
                          capture_output=True, text=True, check=False, timeout=10)
    if proc.returncode:
        return None
    return proc.stdout.strip()


def _restrict_windows_acl(path):
    try:
        identity = subprocess.run(
            ["whoami", "/user", "/fo", "csv", "/nh"], check=True,
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=5)
        sid = next(csv.reader(identity.stdout.splitlines()))[-1]
        if not re.fullmatch(r"S-1-[0-9-]+", sid):
            raise SnapshotError("WINDOWS_ACCOUNT_ID_UNAVAILABLE")
        subprocess.run(
            ["icacls", str(path), "/inheritance:r", "/grant:r",
             f"*{sid}:(OI)(CI)(F)", "*S-1-5-18:(OI)(CI)(F)",
             "*S-1-5-32-544:(OI)(CI)(F)"], check=True, capture_output=True,
            text=True, encoding="utf-8", errors="replace", timeout=10)
    except (OSError, ValueError, subprocess.SubprocessError, StopIteration) as exc:
        raise SnapshotError("SNAPSHOT_PRIVATE_ACL_RESTRICTION_FAILED") from exc


def _restrict_private_directory(path):
    if os.name == "nt":
        _restrict_windows_acl(path)
    else:
        path.chmod(0o700)


def _copy(root, target, relative):
    source = root / relative
    if not source.exists():
        return {"path": relative.as_posix(), "status": "ABSENT"}
    ancestors = [source, *source.parents]
    if (any(item.is_symlink() for item in ancestors if item != root) or
            not source.is_file() or
            not source.resolve().is_relative_to(root) or
            source.stat().st_size > MAX_FILE_BYTES):
        raise SnapshotError("UNSAFE_SNAPSHOT_SOURCE: " + relative.as_posix())
    destination = target / relative
    destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if destination.exists() or destination.is_symlink():
        raise SnapshotError("SNAPSHOT_DESTINATION_ALREADY_OCCUPIED")
    digest = hashlib.sha256()
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
    handle = os.open(destination, flags, 0o600)
    try:
        with source.open("rb") as incoming, os.fdopen(handle, "wb") as outgoing:
            for chunk in iter(lambda: incoming.read(1024 * 1024), b""):
                digest.update(chunk)
                outgoing.write(chunk)
            outgoing.flush()
            os.fsync(outgoing.fileno())
    except Exception:
        destination.unlink(missing_ok=True)
        raise
    return {"path": relative.as_posix(), "status": "COPIED",
            "bytes": destination.stat().st_size, "sha256": digest.hexdigest()}


def snapshot(root, destination, *, expected_revision=None):
    """Copy only bounded paper ledger/settings JSON into a new private folder."""
    requested_root = Path(root).expanduser().absolute()
    if any(parent.is_symlink() for parent in
           (requested_root, *requested_root.parents)):
        raise SnapshotError("SNAPSHOT_ROOT_MUST_NOT_USE_SYMLINKS")
    root = requested_root.resolve(strict=True)
    destination = Path(destination).expanduser().absolute()
    if any(parent.is_symlink() for parent in (destination, *destination.parents)):
        raise SnapshotError("SNAPSHOT_DESTINATION_MUST_NOT_USE_SYMLINKS")
    destination = destination.resolve()
    if destination == root or destination.is_relative_to(root):
        raise SnapshotError("SNAPSHOT_MUST_BE_OUTSIDE_REPOSITORY")
    if destination.exists():
        raise SnapshotError("SNAPSHOT_DESTINATION_MUST_BE_NEW")
    head = _git(root, "rev-parse", "HEAD")
    if not head or len(head) != 40:
        raise SnapshotError("DEPLOYED_GIT_REVISION_UNAVAILABLE")
    if expected_revision and head != expected_revision:
        raise SnapshotError("DEPLOYED_REVISION_DOES_NOT_MATCH_EXPECTED")
    dirty = _git(root, "status", "--porcelain", "--untracked-files=no")
    branch = _git(root, "rev-parse", "--abbrev-ref", "HEAD")
    entries = [Path(p) for p in STATE_FILES]
    settings_root = root / SETTINGS
    if settings_root.exists():
        if settings_root.is_symlink() or not settings_root.is_dir():
            raise SnapshotError("INVALID_SETTINGS_DIRECTORY")
        entries.extend(path.relative_to(root) for path in settings_root.rglob("*.json"))
    # Snapshot the code's sample execution policy, but never clone .env, OAuth
    # tokens or arbitrary state directories. No network or broker calls.
    entries.append(Path("examples/paper_lifecycle_config.json"))
    destination.mkdir(mode=0o700, parents=True, exist_ok=False)
    try:
        _restrict_private_directory(destination)
        items = [_copy(root, destination, relative)
                 for relative in sorted(set(entries))]
        manifest = {
            "schema": 1, "captured_utc": datetime.now(timezone.utc).isoformat(),
            "repository_path": str(root), "git_head": head, "git_branch": branch,
            "tracked_worktree_dirty": bool(dirty),
            "deployed_container_revision_verified": False,
            "paper_trading_only": True,
            "codex_validation_performed": False,
            "files": items,
            "warning": ("Git checkout SHA is not proof of which Docker image is running. "
                        "Record running image/commit separately before deployment."),
        }
        content = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode()
        file = destination / "manifest.json"
        fd = os.open(file, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        return manifest
    except Exception:
        # A failed snapshot must never be mistaken for a complete backup.
        shutil.rmtree(destination)
        raise


def main(argv=None):
    parser = argparse.ArgumentParser(description="Read-only private strategy baseline snapshot")
    parser.add_argument("--root", required=True, help="Deployed Git checkout")
    parser.add_argument("--destination", required=True,
                        help="New private folder outside the checkout")
    parser.add_argument("--expected-revision", default=None)
    args = parser.parse_args(argv)
    doc = snapshot(args.root, args.destination,
                   expected_revision=args.expected_revision)
    print(json.dumps({"status": "CAPTURED", "git_head": doc["git_head"],
                      "tracked_worktree_dirty": doc["tracked_worktree_dirty"],
                      "files_copied": sum(x["status"] == "COPIED" for x in doc["files"]),
                      "manifest": str(Path(args.destination) / "manifest.json")},
                     indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
