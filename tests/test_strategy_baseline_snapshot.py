"""Stage 1 private baseline snapshot safety tests."""
import hashlib
import subprocess
from types import SimpleNamespace

import pytest

import india_trader.strategy_baseline_snapshot as snapshots


def _git(root, *args):
    if args == ("rev-parse", "HEAD"):
        return "a" * 40
    if args == ("status", "--porcelain", "--untracked-files=no"):
        return ""
    if args == ("rev-parse", "--abbrev-ref", "HEAD"):
        return "test-stage1"
    return None


def test_snapshot_is_private_and_cannot_overwrite_existing_destination(tmp_path, monkeypatch):
    root = tmp_path / "checkout"
    (root / "examples").mkdir(parents=True)
    config = b'{"mode":"PAPER_ONLY"}\n'
    (root / "examples" / "paper_lifecycle_config.json").write_bytes(config)
    destination = tmp_path / "private-snapshot"
    monkeypatch.setattr(snapshots, "_git", _git)

    manifest = snapshots.snapshot(root, destination)
    copied = [item for item in manifest["files"] if item["status"] == "COPIED"]
    assert [item["path"] for item in copied] == ["examples/paper_lifecycle_config.json"]
    assert copied[0]["sha256"] == hashlib.sha256(config).hexdigest()
    before = (destination / "manifest.json").read_bytes()
    with pytest.raises(snapshots.SnapshotError, match="DESTINATION_MUST_BE_NEW"):
        snapshots.snapshot(root, destination)
    assert (destination / "manifest.json").read_bytes() == before


def test_windows_acl_uses_only_owner_system_and_administrators(tmp_path, monkeypatch):
    calls = []

    def fake_run(command, **kwargs):
        calls.append(command)
        if command[0] == "whoami":
            return SimpleNamespace(stdout='"HOST\\owner","S-1-5-21-1-2-3-1000"\n')
        return SimpleNamespace(stdout="Successfully processed 1 files")

    monkeypatch.setattr(snapshots.subprocess, "run", fake_run)
    snapshots._restrict_windows_acl(tmp_path)
    assert calls[0][:2] == ["whoami", "/user"]
    assert calls[1][0] == "icacls"
    assert "/inheritance:r" in calls[1]
    assert "*S-1-5-21-1-2-3-1000:(OI)(CI)(F)" in calls[1]
    assert "*S-1-5-18:(OI)(CI)(F)" in calls[1]
    assert "*S-1-5-32-544:(OI)(CI)(F)" in calls[1]
    assert len(calls[1]) == 7


def test_acl_failure_removes_partial_snapshot(tmp_path, monkeypatch):
    root = tmp_path / "checkout"
    (root / "examples").mkdir(parents=True)
    (root / "examples" / "paper_lifecycle_config.json").write_text("{}\n")
    destination = tmp_path / "private-snapshot"
    monkeypatch.setattr(snapshots, "_git", _git)

    def reject(path):
        raise snapshots.SnapshotError("SNAPSHOT_PRIVATE_ACL_RESTRICTION_FAILED")

    monkeypatch.setattr(snapshots, "_restrict_private_directory", reject)
    with pytest.raises(snapshots.SnapshotError, match="ACL_RESTRICTION_FAILED"):
        snapshots.snapshot(root, destination)
    assert not destination.exists()
