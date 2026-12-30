"""Shared validation of explicit handoff versions for evidence and coding paths."""

import hashlib
import sqlite3

from .limits import Stopped
from .privacy import encode, require_safe
from .project import Project


def short_record(row):
    return {k: row[k] for k in ("group", "group_rev", "key", "rev", "expires", "text")}


def load_records(project, pins, budget):
    if not pins:
        raise ValueError("至少指定一个已确认的组名@修订")
    with project.evidence.batch():
        data = [short_record(row) for row in project.book.resolve(pins, budget=budget)]
    require_safe(data)
    return data


class PinnedContext:
    """Resolve once, then recheck without holding a transaction across I/O."""

    def __init__(self, project: Project, pins: dict[str, int]):
        self.project = project
        self.pins = dict(sorted(pins.items()))
        self.rows = load_records(project, self.pins, 12000)
        self.identity = hashlib.sha256(encode([project.book.scope, self.rows]).encode()).hexdigest()

    def check(self):
        try:
            current = load_records(self.project, self.pins, 12000)
        except (ValueError, OSError, sqlite3.Error):
            raise Stopped("materials_changed") from None
        if current != self.rows:
            raise Stopped("materials_changed")

    def material(self):
        facts = {}
        groups = {name: [] for name in self.pins}
        for row in self.rows:
            groups[row["group"]].append(row["key"])
            facts[row["key"]] = [row["rev"], row["expires"], row["text"]]
        return {"versions": self.pins.copy(), "members": groups, "facts": facts}


ShellRules = dict[str, tuple[str, int]]


def shell_bindings(rules: ShellRules | None) -> ShellRules | None:
    """Only the calling operator supplies this map. Never interpret command fragments."""
    if rules is None:
        return None
    if not isinstance(rules, dict):
        raise ValueError("命令依据必须是命令到交接组版本的映射")
    result = {}
    for command, pin in rules.items():
        if not (
            isinstance(command, str)
            and command.strip()
            and len(command) <= 8000
            and "\0" not in command
            and isinstance(pin, tuple)
            and len(pin) == 2
            and isinstance(pin[0], str)
            and pin[0].strip()
            and len(pin[0]) <= 512
            and "\0" not in pin[0]
            and type(pin[1]) is int
            and 1 <= pin[1] < 2**53
        ):
            raise ValueError("命令依据须指定完整命令、组名和正整数版本")
        require_safe([command, pin[0]])
        result[command] = pin
    return result


def bind_shell(
    project: Project, pinned: PinnedContext | None, binding: tuple[str, int]
) -> PinnedContext:
    """Resolve the command group jointly with all operator-pinned groups, host-side only."""
    name, rev = binding
    pins = pinned.pins.copy() if pinned else {}
    if pins.setdefault(name, rev) != rev:
        raise Stopped("shell_rule_unavailable")
    try:
        return PinnedContext(project, pins)
    except (ValueError, OSError, sqlite3.Error):
        raise Stopped("shell_rule_unavailable") from None
