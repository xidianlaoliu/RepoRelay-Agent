"""Audit is an allowlisted, private append stream. Exercise real process-level contention."""

import json
import os
import stat
import subprocess
import sys
from datetime import datetime
from uuid import UUID

import pytest

from reporelay.audit import Audit, AuditError
from reporelay.limits import Run


def rows(directory):
    return [json.loads(line) for line in (directory / "audit.jsonl").read_bytes().splitlines()]


def test_run_metadata_and_invocation_scope(tmp_path):
    audit = Audit(tmp_path, "team")
    run = Run(report=audit.emit)
    run.log("start_step", step="project.private.topic", role="edit")
    run.use_tool("replace")
    run.log("edit_verified", step="project.private.topic", files=2, command=True)
    run.log("usage", index=1, tokens=(42, 6))
    run.log("summary", calls=2, tools=4, counts=3, known_input=42, known_output=6)
    Audit(tmp_path, "team").emit(
        {"event": "review_decision", "step": "project.private.topic", "index": 2, "ok": False}
    )
    calls = rows(tmp_path)
    path = tmp_path / "audit.jsonl"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert "project.private.topic" not in path.read_text()
    start, tool, verified, usage, summary, review = calls
    assert UUID(start["audit_id"]).version == 4
    assert all(
        datetime.fromisoformat(r["timestamp"]).utcoffset().total_seconds() == 0 for r in calls
    )
    assert {r["run"] for r in calls[:-1]} == {run.id}
    assert {r["command"] for r in calls} == {"team"}
    assert start["step_hash"] == verified["step_hash"] != review["step_hash"]
    assert start["audit_id"] == summary["audit_id"] != review["audit_id"]
    assert start["role"] == "edit" and verified["files"] == 2 and verified["has_check_command"]
    assert tool["name"] == "replace" and tool["index"] == 1
    assert usage["input_count"] == 42 and usage["output_count"] == 6 and "tokens" not in usage
    assert summary["known_input"] == 42 and summary["calls"] == 2
    assert review["ok"] is False and review["event"] == "review_decision"


def test_untrusted_fields_and_wrong_types_never_serialized(tmp_path):
    secret = "private marker\n\x1b[2J"
    audit = Audit(tmp_path, secret)
    audit.emit(
        {
            "event": secret,
            "run": secret,
            "audit_id": secret,
            "timestamp": secret,
            "command": secret,
            "step": secret,
            "name": [secret],
            "status": {"x": secret},
            "role": secret,
            "ok": 1,
            "tokens": secret,
            "calls": True,
            "index": -1,
            "chars": float("nan"),
            "input_count": secret,
            "steps": 2**64,
            "files": "3",
            "elapsed_ms": secret,
            "message": secret,
            "output": secret,
            "error": secret,
            "path": secret,
            "arguments": {"body": secret},
        }
    )
    assert "private" not in (tmp_path / "audit.jsonl").read_text()
    (row,) = rows(tmp_path)
    assert row.keys() == {"timestamp", "audit_id", "event", "command", "role", "status", "name"}
    assert {row[k] for k in ("command", "event", "role", "status", "name")} == {"other"}


@pytest.mark.parametrize("bad", [None, ["hidden", 2], [1, False], [1, -1], [3, 4, 5], "hidden"])
def test_malformed_usage(tmp_path, bad):
    Audit(tmp_path, "chat").emit({"event": "usage", "tokens": bad})
    assert set(rows(tmp_path)[0]) == {"timestamp", "audit_id", "command", "event"}


@pytest.mark.parametrize(
    "kind",
    ["directory_mode", "directory_link", "file_link", "hard_link", "mode", "fifo", "incomplete"],
)
def test_unsafe_target_rejected(tmp_path, kind):
    folder = tmp_path / "logs"
    folder.mkdir(mode=0o700)
    path = folder / "audit.jsonl"
    other = tmp_path / "other"
    other.write_bytes(b"protected\n")
    other.chmod(0o600)
    if kind == "directory_mode":
        folder.chmod(0o750)
    if kind == "directory_link":
        alias = tmp_path / "link"
        alias.symlink_to(folder, target_is_directory=True)
        folder = alias
    if kind == "file_link":
        path.symlink_to(other)
    if kind == "hard_link":
        path.hardlink_to(other)
    if kind == "mode":
        path.touch()
        path.chmod(0o640)
    if kind == "fifo":
        os.mkfifo(path, mode=0o600)
    if kind == "incomplete":
        path.write_bytes(b'{"incomplete"')
        path.chmod(0o600)
    with pytest.raises(AuditError, match="^audit_write_failed$"):
        Audit(folder, "shell").emit({"event": "command_start"})
    assert other.read_bytes() == b"protected\n"
    if kind == "incomplete":
        assert path.read_bytes() == b'{"incomplete"'


@pytest.mark.parametrize("operation", ["write", "fsync", "short"])
def test_write_failures_surface_no_private_path(tmp_path, monkeypatch, operation):
    audit = Audit(tmp_path, "shell")

    def fail(*args):
        raise OSError("sensitive path")

    if operation == "short":
        monkeypatch.setattr(os, "write", lambda fd, data: len(data) - 1)
    else:
        monkeypatch.setattr(os, operation, fail)
    with pytest.raises(AuditError, match="^audit_write_failed$"):
        audit.emit({"event": "effect_start", "name": "shell"})


def test_processes_append_without_corrupting_json(tmp_path):
    code = """
import sys
from pathlib import Path
from reporelay.audit import Audit
log=Audit(Path(sys.argv[1]), "team")
for i in range(8):
    log.emit({"event":"receipt","name":"tree","ok":True,"index":i})
"""
    writers = [
        subprocess.Popen([sys.executable, "-B", "-c", code, str(tmp_path)]) for _ in range(3)
    ]
    assert [p.wait(timeout=20) for p in writers] == [0, 0, 0]
    entries = rows(tmp_path)
    groups = {r["audit_id"] for r in entries}
    assert len(groups) == 3 and len(entries) == 24
    for group in groups:
        assert [e["index"] for e in entries if e["audit_id"] == group] == list(range(8))


@pytest.mark.parametrize("operation", ["skill", "skill_save", "runtime"])
def test_additional_operation_categories(tmp_path, operation):
    Audit(tmp_path, operation).emit({"event": "effect_start", "name": operation})
    (row,) = rows(tmp_path)
    assert row["command"] == row["name"] == operation


def test_persistence_error_disables_only_failing_instance(tmp_path):
    audit = Audit(tmp_path, "team")
    audit.emit({"event": "command_start"})
    path = tmp_path / "audit.jsonl"
    path.chmod(0o644)
    with pytest.raises(AuditError):
        audit.emit({"event": "start_step"})
    path.chmod(0o600)
    with pytest.raises(AuditError):
        audit.emit({"event": "effect_start", "name": "shell"})
    Audit(tmp_path, "team").emit({"event": "command_start"})
    entries = rows(tmp_path)
    assert [entry["event"] for entry in entries] == ["command_start", "command_start"]
    assert entries[0]["audit_id"] != entries[1]["audit_id"]
