"""Create new owner-private local files on POSIX and Windows."""
from __future__ import annotations

import csv
import json
import os
from pathlib import Path
import re
import subprocess


class PrivateFileError(ValueError):
    pass


def _restrict_windows_file(path: Path) -> None:
    try:
        identity = subprocess.run(
            ["whoami", "/user", "/fo", "csv", "/nh"],
            check=True, capture_output=True, text=True, timeout=5)
        sid = next(csv.reader(identity.stdout.splitlines()))[-1]
        if not re.fullmatch(r"S-1-[0-9-]+", sid):
            raise PrivateFileError("WINDOWS_OWNER_IDENTITY_UNVERIFIED")
        subprocess.run(
            ["icacls", str(path), "/inheritance:r", "/grant:r",
             f"*{sid}:(F)", "*S-1-5-18:(F)", "*S-1-5-32-544:(F)"],
            check=True, capture_output=True, text=True, timeout=10)
    except PrivateFileError:
        raise
    except (OSError, ValueError, subprocess.SubprocessError,
            StopIteration) as exc:
        raise PrivateFileError("WINDOWS_PRIVATE_FILE_ACL_FAILED") from exc


def restrict_private_file(path) -> None:
    """Remove inherited Windows ACLs or apply 0600 on POSIX."""
    target = Path(path)
    if target.is_symlink() or not target.is_file():
        raise PrivateFileError("PRIVATE_FILE_PATH_UNSAFE")
    if os.name == "nt":
        _restrict_windows_file(target)
    else:
        target.chmod(0o600)


def restrict_private_directory(path) -> None:
    """Restrict a newly-created study root and its descendants."""
    target = Path(path)
    if target.is_symlink() or not target.is_dir():
        raise PrivateFileError("PRIVATE_DIRECTORY_PATH_UNSAFE")
    if os.name != "nt":
        target.chmod(0o700)
        return
    try:
        identity = subprocess.run(
            ["whoami", "/user", "/fo", "csv", "/nh"],
            check=True, capture_output=True, text=True, timeout=5)
        sid = next(csv.reader(identity.stdout.splitlines()))[-1]
        if not re.fullmatch(r"S-1-[0-9-]+", sid):
            raise PrivateFileError("WINDOWS_OWNER_IDENTITY_UNVERIFIED")
        subprocess.run(
            ["icacls", str(target), "/inheritance:r", "/grant:r",
             f"*{sid}:(OI)(CI)(F)", "*S-1-5-18:(OI)(CI)(F)",
             "*S-1-5-32-544:(OI)(CI)(F)"],
            check=True, capture_output=True, text=True, timeout=10)
    except PrivateFileError:
        raise
    except (OSError, ValueError, subprocess.SubprocessError,
            StopIteration) as exc:
        raise PrivateFileError("WINDOWS_PRIVATE_DIRECTORY_ACL_FAILED") from exc


def write_private_new(path, content: bytes) -> Path:
    """Exclusively create and owner-restrict one new file.

    The caller must create its parent directory. Existing paths, symlinks and
    outputs whose ACL cannot be restricted fail without leaving a file behind.
    """
    target = Path(path)
    if (not isinstance(content, bytes) or not target.parent.is_dir() or
            target.exists() or target.is_symlink()):
        raise PrivateFileError("PRIVATE_OUTPUT_MUST_BE_NEW_IN_EXISTING_DIRECTORY")
    descriptor = os.open(
        target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as output:
            output.write(content)
            output.flush()
            os.fsync(output.fileno())
        restrict_private_file(target)
    except Exception:
        target.unlink(missing_ok=True)
        raise
    return target


def write_private_json_new(path, document) -> Path:
    payload = (json.dumps(document, sort_keys=True, indent=2,
                           allow_nan=False) + "\n").encode("utf8")
    return write_private_new(path, payload)
