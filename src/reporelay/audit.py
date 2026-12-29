"""Private, append-only operation metadata. No prompts, tool bodies or arbitrary strings."""

import fcntl
import hashlib
import json
import os
import re
import stat
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock
from uuid import uuid4

from .limits import Stopped

_COMMANDS = frozenset(
    "chat plan team ask split jobs tree read search outline edit undo shell serve mcp session "
    "clear-session doctor remember get forget history explain restore memories link unlink links "
    "brief discover compose handoff retire catalog scan accept section symbol skill skill_save runtime".split()
)
_EVENTS = frozenset(
    "command_start command_end approval effect_start effect_end request usage tool receipt "
    "start_step end_step edit_verified review_decision review_rejected rework subplan summary".split()
)
_LABELS = {
    "name": frozenset(
        "tree read read_file find_text outline read_receipt replace shell remote consult "
        "edit undo mcp mcp_start mcp_invoke mcp_read runtime_submit runtime_cancel runtime_read skill skill_save runtime".split()
    ),
    "role": frozenset("research review edit developer".split()),
    "status": frozenset(
        "ok failed partial cancelled denied uncertain blocked finished checked stopped timeout "
        "abstained stale missing expired dropped delivered succeeded".split()
    ),
}
_COUNTS = (
    "elapsed_ms",
    "index",
    "chars",
    "files",
    "steps",
    "output_limit",
    "calls",
    "tools",
    "counts",
    "known_input",
    "known_output",
    "unknown_usage",
)
_LOG = "audit.jsonl"


class AuditError(Stopped):
    """A mandatory audit record could not be safely persisted."""


def _count(value):
    return type(value) is int and 0 <= value < 2**63


def _label(value, allowed):
    return value if type(value) is str and value in allowed else "other"


class Audit:
    def __init__(self, folder: Path, command: str):
        self.folder = folder
        self.command = _label(command, _COMMANDS)
        self.audit_id = uuid4().hex
        self._key = os.urandom(32)
        self._lock = Lock()
        self._failed = False

    def _record(self, event: dict) -> bytes:
        row = {
            "timestamp": datetime.now(UTC).isoformat(timespec="milliseconds"),
            "audit_id": self.audit_id,
            "command": self.command,
            "event": _label(event.get("event"), _EVENTS),
        }
        for key, allowed in _LABELS.items():
            if key in event:
                row[key] = _label(event[key], allowed)
        for key in _COUNTS:
            if _count(event.get(key)):
                row[key] = event[key]
        if type(event.get("ok")) is bool:
            row["ok"] = event["ok"]
        if type(event.get("command")) is bool:
            row["has_check_command"] = event["command"]
        run = event.get("run")
        if type(run) is str and re.fullmatch(r"[a-f0-9]{12}4[a-f0-9]{3}[89ab][a-f0-9]{15}", run):
            row["run"] = run
        step = event.get("step")
        if type(step) is str and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}", step):
            row["step_hash"] = hashlib.blake2s(
                step.encode(), key=self._key, digest_size=16
            ).hexdigest()
        usage = event.get("tokens")
        if (
            row["event"] == "usage"
            and type(usage) in (tuple, list)
            and len(usage) == 2
            and all(_count(n) for n in usage)
        ):
            row["input_count"], row["output_count"] = usage
        return (json.dumps(row, separators=(",", ":")) + "\n").encode("ascii")

    def emit(self, event: dict) -> None:
        # Serialize the health check too. A worker may catch our exception, but it
        # must not be able to continue an invocation with a gap in its audit trail.
        with self._lock:
            if self._failed:
                raise AuditError("audit_write_failed")
            self._failed = True
            self._write(self._record(event))
            self._failed = False

    def _write(self, data: bytes) -> None:
        try:
            folder = os.open(self.folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                meta = os.fstat(folder)
                if meta.st_uid != os.getuid() or stat.S_IMODE(meta.st_mode) != 0o700:
                    raise AuditError("audit_write_failed")
                # Lock the existing inode before O_CREAT. A lock on the file alone
                # comes too late when multiple workers create it concurrently.
                fcntl.flock(folder, fcntl.LOCK_EX)
                self._append(folder, data)
            finally:
                os.close(folder)
        except OSError:
            # Never forward OS errors, which may contain local paths or other sensitive values.
            raise AuditError("audit_write_failed") from None

    @staticmethod
    def _append(folder: int, data: bytes) -> None:
        flags = os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK
        fd = os.open(_LOG, flags, 0o600, dir_fd=folder)
        try:
            meta = os.fstat(fd)
            if (
                not stat.S_ISREG(meta.st_mode)
                or meta.st_uid != os.getuid()
                or meta.st_nlink != 1
                or stat.S_IMODE(meta.st_mode) != 0o600
                or not os.path.samestat(meta, os.stat(_LOG, dir_fd=folder, follow_symlinks=False))
                or (meta.st_size and os.pread(fd, 1, meta.st_size - 1) != b"\n")
            ):
                raise AuditError("audit_write_failed")
            if os.write(fd, data) != len(data):
                raise AuditError("audit_write_failed")
            os.fsync(fd)
            if not meta.st_size:
                os.fsync(folder)
        finally:
            os.close(fd)
