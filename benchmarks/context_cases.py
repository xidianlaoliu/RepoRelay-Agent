"""Fixed handoffs on fresh application ledgers. No replacement model or HTTP client."""

import json
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from reporelay.project import Project


def fixture(name, count):
    path = Path(__file__).with_name("data") / f"{name}_cases.json"
    raw = path.read_bytes()
    source = json.loads(raw)
    cases = source["cases"]
    if len(cases) != count or len({c["id"] for c in cases}) != count:
        raise ValueError(f"unexpected case count for {name}")
    return {
        "fixture": f"data/{path.name}",
        "sha256": sha256(raw).hexdigest(),
        "seed": source["seed"],
        "source": source["provenance"],
    }, cases


@contextmanager
def ledger(case):
    with TemporaryDirectory(prefix="relay-context-") as tmp:
        root = Path(tmp) / "project"
        root.mkdir()
        project = Project(root, state=Path(tmp) / "private")
        book = project.book
        for key, text in case["facts"].items():
            book.put(key, text, expected=0)
        for key in case["groups"]:
            for required in case["shared"]:
                book.connect(key, required)
            book.publish(key, [key], token=book.prepare([key])["token"], expected=0)
        yield project, {key: 1 for key in case["groups"]}


def ref(brief, group, key):
    return next(r for r, value in brief.catalog[group].items() if value == key)
