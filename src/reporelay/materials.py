"""Shared validation of explicit handoff versions for evidence and coding paths."""

import hashlib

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
        except ValueError:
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
