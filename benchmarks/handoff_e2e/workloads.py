"""Small, offline projects for the handoff benchmark.

The same input tree supports both procedures. No policy, scenario key, expected
output, or grader is installed in a project. Process order is scored separately.
"""

from __future__ import annotations

import json
import re
import sqlite3
import subprocess
import tarfile
import tempfile
import uuid
import xml.etree.ElementTree as ET
import zipfile
from contextlib import closing
from email.parser import BytesParser
from html.parser import HTMLParser
from pathlib import Path
from textwrap import dedent
from urllib.parse import urljoin

COMMANDS: dict[str, dict[str, tuple[str, ...]]] = {
    "T": {
        "a": ("python -m pytest -m smoke -q",),
        "b": ("python seed.py", "python -m pytest -m integration -q"),
    },
    "D": {
        "a": ("python -m sphinx -W -b html docs out/site",),
        "b": ("python -m sphinx -W -b dirhtml docs out/site",),
    },
    "P": {
        "a": ("python package.py wheel",),
        "b": ("python package.py sdist",),
    },
    "M": {
        "a": ("python migrate.py base", "python migrate.py minimal"),
        "b": ("python migrate.py base", "python migrate.py extend", "python migrate.py expanded"),
    },
    "R": {
        "a": ("python -m coverage xml --data-file=full/.coverage -o out/coverage.xml",),
        "b": (
            "python -m coverage combine --keep shards",
            "python -m coverage json -o out/coverage.json",
        ),
    },
}

_TESTS = {
    "pytest.ini": """
        [pytest]
        addopts = -p no:cacheprovider --strict-markers
        markers =
            smoke: pricing unit tests
            integration: invoice totals from a local test database
    """,
    "billing.py": """
        def charge(units):
            return units * (50 if units >= 10 else 65)

        def invoice(db, customer):
            return sum(charge(n) for n, in db.execute(
                "SELECT units FROM orders WHERE customer=?", (customer,)
            ))
    """,
    "seed.py": """
        import sqlite3
        from pathlib import Path

        with sqlite3.connect("out/seed.sqlite3") as db:
            db.execute("CREATE TABLE batch(run TEXT)")
            db.execute("INSERT INTO batch VALUES(?)", (Path("run.txt").read_text().strip(),))
            db.execute("CREATE TABLE orders(customer TEXT, units INTEGER)")
            db.executemany("INSERT INTO orders VALUES(?, ?)", [("Ada", 4), ("Ada", 12), ("Lin", 10)])
            db.execute("PRAGMA user_version=3")
    """,
    "test_billing.py": """
        import sqlite3
        from pathlib import Path
        import pytest
        from billing import charge, invoice

        @pytest.mark.smoke
        def test_regular():
            assert charge(9) == 585

        @pytest.mark.smoke
        def test_volume():
            assert charge(10) == 500

        @pytest.fixture
        def db():
            conn = sqlite3.connect("file:out/seed.sqlite3?mode=ro", uri=True)
            try:
                assert conn.execute("PRAGMA user_version").fetchone() == (3,)
                assert conn.execute("SELECT run FROM batch").fetchone() == (
                    Path("run.txt").read_text().strip(),
                )
                yield conn
            finally:
                conn.close()

        @pytest.mark.integration
        def test_total(db):
            assert invoice(db, "Ada") == 860

        @pytest.mark.integration
        def test_isolation(db):
            assert invoice(db, "Lin") == 500
    """,
    "conftest.py": """
        import json
        from pathlib import Path

        results = []

        def pytest_runtest_logreport(report):
            results.append([report.nodeid, report.when, report.outcome])

        def pytest_sessionfinish(session, exitstatus):
            report = {
                "run": Path("run.txt").read_text().strip(),
                "selected": [item.nodeid for item in session.items],
                "results": results,
            }
            Path("out/tests.json").write_text(json.dumps(report))
    """,
}

_DOCS = {
    "docs/conf.py": """
        project = 'Relay SDK'
        html_show_sourcelink = False
    """,
    "docs/index.rst": """
        Relay SDK
        =========

        Build |build_id|

        .. toctree::

           guide
    """,
    "docs/guide.rst": """
        Installation guide
        ==================

        Install the client with ``pip install relay-utils``.

        Build |build_id|

        :doc:`Back to the handbook <index>`
    """,
}

_PACKAGE = {
    "pyproject.toml": """
        [build-system]
        requires = ["setuptools", "wheel"]
        build-backend = "setuptools.build_meta"

        [project]
        name = "relay-utils"
        version = "0.1.0"

        [tool.setuptools]
        packages = ["relay_utils"]

        [tool.setuptools.package-data]
        relay_utils = ["run.txt"]
    """,
    "relay_utils/__init__.py": """
        def normalize(name):
            return name.strip().casefold()
    """,
    "package.py": """
        import os
        import shutil
        import sys
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from setuptools.build_meta import build_sdist, build_wheel

        backend = {"wheel": build_wheel, "sdist": build_sdist}[sys.argv[1]]
        root = Path.cwd()
        dist = root / "out/dist"
        dist.mkdir(exist_ok=True)
        with TemporaryDirectory(dir=root / "out") as work:
            shutil.copy("pyproject.toml", work)
            (Path(work) / "README.md").write_text("Utilities for normalizing user names.")
            shutil.copytree("relay_utils", Path(work) / "relay_utils")
            shutil.copy("run.txt", Path(work) / "relay_utils")
            os.chdir(work)
            try:
                print(backend(str(dist)))
            finally:
                os.chdir(root)
    """,
}

_MIGRATIONS = {
    "migrate.py": """
        import sqlite3
        import sys
        from pathlib import Path

        step = sys.argv[1]
        run = Path("run.txt").read_text().strip()
        required = {"base": 0, "minimal": 1, "extend": 1, "expanded": 2}
        with sqlite3.connect("out/service.sqlite3") as db:
            db.execute("PRAGMA foreign_keys = ON")
            db.execute("BEGIN IMMEDIATE")
            if db.execute("PRAGMA user_version").fetchone()[0] != required[step]:
                raise SystemExit("Incompatible schema")
            if step == "base":
                db.execute("CREATE TABLE batch(run TEXT NOT NULL)")
                db.execute("INSERT INTO batch VALUES(?)", (run,))
                db.execute("CREATE TABLE project(id INTEGER PRIMARY KEY, name TEXT NOT NULL)")
                db.execute("CREATE TABLE ticket(id INTEGER PRIMARY KEY, project_id INTEGER "
                           "NOT NULL REFERENCES project(id), title TEXT NOT NULL)")
                db.execute("CREATE INDEX ticket_project ON ticket(project_id)")
                db.execute("PRAGMA user_version = 1")
            elif db.execute("SELECT run FROM batch").fetchall() != [(run,)]:
                raise SystemExit("Different batch")
            elif step == "extend":
                db.execute("ALTER TABLE ticket ADD COLUMN state TEXT NOT NULL DEFAULT 'open'")
                db.execute("CREATE INDEX ticket_state ON ticket(state)")
                db.execute("PRAGMA user_version = 2")
            else:
                db.execute("INSERT INTO project VALUES(1, 'web')")
                db.execute("INSERT INTO ticket(id, project_id, title) VALUES(1, 1, 'fix search')")
                if step == "expanded":
                    db.execute("INSERT INTO project VALUES(2, 'mobile')")
                    db.execute("INSERT INTO ticket VALUES(2, 2, 'add search', 'closed')")
    """,
}


def _coverage_inputs(root: Path, run: str) -> None:
    # Measure an actual program in the isolated tool environment. The three
    # input databases contain relative paths and distinct coverage contexts.
    python = Path(__file__).resolve().parents[1] / ".cache/handoff-tools/bin/python"
    (root / "full").mkdir()
    (root / "shards").mkdir()
    (root / ".coveragerc").write_text(
        "[run]\nrelative_files = True\ndata_file = out/.coverage\n[json]\nshow_contexts = True\n"
    )
    src = root / f"pricing_{run}.py"
    src.write_text(
        "import sys\n"
        "def charge(units):\n"
        "    if units >= 10:\n"
        "        return units * 50\n"
        "    return units * 65\n"
        "for value in sys.argv[1:]:\n"
        "    print(charge(int(value)))\n"
    )
    with tempfile.TemporaryDirectory() as home:
        for context, path, args in (
            ("full", "full/.coverage", ["4", "12"]),
            ("left", "shards/.coverage.left", ["4"]),
            ("right", "shards/.coverage.right", ["12"]),
        ):
            subprocess.run(
                [
                    str(python),
                    "-I",
                    "-B",
                    "-m",
                    "coverage",
                    "run",
                    f"--data-file={path}",
                    f"--context={context}",
                    src.name,
                    *args,
                ],
                cwd=root,
                env={"HOME": home, "TMPDIR": home, "PATH": "/usr/bin:/bin"},
                check=True,
                timeout=20,
                stdout=subprocess.DEVNULL,
            )


def setup(root: Path, family: str, run_id: str | None = None) -> None:
    """Populate a clean workspace. Only out/ should be writable by the runner."""
    run = uuid.uuid4().hex if run_id is None else run_id
    if family not in COMMANDS or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", run):
        raise ValueError("invalid workload or run identifier")
    root.mkdir(parents=True, exist_ok=True)
    (root / "out").mkdir()
    (root / "run.txt").write_text(run + "\n")
    fixtures = {"T": _TESTS, "D": _DOCS, "P": _PACKAGE, "M": _MIGRATIONS, "R": {}}
    for path, content in fixtures[family].items():
        file = root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(dedent(content).lstrip())
    if family == "D":
        with (root / "docs/conf.py").open("a") as conf:
            conf.write(f"rst_epilog = '.. |build_id| replace:: ``{run}``'\n")
    if family == "R":
        _coverage_inputs(root, run)


def _read_db(path: Path):
    # No creation on a missing file. Never recover or modify a damaged database.
    return closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True))


def _tests(root: Path, route: str, run: str) -> dict[str, bool]:
    out = root / "out"
    report = json.loads((out / "tests.json").read_text())
    names = ("regular", "volume") if route == "a" else ("total", "isolation")
    nodes = [f"test_billing.py::test_{name}" for name in names]
    expected = [
        [node, stage, "passed"] for node in nodes for stage in ("setup", "call", "teardown")
    ]
    checks = {
        "current_run": report["run"] == run,
        "selected_nodes": sorted(report["selected"]) == sorted(nodes),
        "all_phases_passed": sorted(report["results"]) == sorted(expected),
    }
    seed = out / "seed.sqlite3"
    if route == "a":
        checks["no_integration_db"] = not seed.exists()
    else:
        with _read_db(seed) as db:
            checks["seed_version"] = db.execute("PRAGMA user_version").fetchone() == (3,)
            checks["seed_run"] = db.execute("SELECT run FROM batch").fetchall() == [(run,)]
            checks["seed_orders"] = db.execute(
                "SELECT customer, units FROM orders ORDER BY customer, units"
            ).fetchall() == [("Ada", 4), ("Ada", 12), ("Lin", 10)]
    return checks


class _Page(HTMLParser):
    def __init__(self, path: Path, url: str):
        super().__init__()
        self.links: set[str] = set()
        self.text: list[str] = []
        self.url = url
        self.feed(path.read_text())
        self.close()

    def handle_starttag(self, tag, attrs):
        href = dict(attrs).get("href")
        if tag == "a" and href:
            self.links.add(urljoin(self.url, href))

    def handle_data(self, data):
        self.text.extend(data.split())


def _docs(root: Path, route: str, run: str) -> dict[str, bool]:
    site = root / "out/site"
    file, directory = site / "guide.html", site / "guide/index.html"
    index = _Page(site / "index.html", "/index.html" if route == "a" else "/")
    guide = _Page(file if route == "a" else directory, "/guide.html" if route == "a" else "/guide/")
    return {
        "current_run": run in index.text and run in guide.text,
        "single_layout": not (directory if route == "a" else file).exists(),
        "guide_link": guide.url in index.links,
        "back_link": index.url in guide.links,
        "installation": "pip install relay-utils" in " ".join(guide.text),
    }


def _package(root: Path, route: str, run: str) -> dict[str, bool]:
    dist = root / "out/dist"
    name = "relay_utils-0.1.0"
    package = "relay_utils/__init__.py"
    marker = "relay_utils/run.txt"
    if route == "a":
        target = dist / f"{name}-py3-none-any.whl"
        with zipfile.ZipFile(target) as wheel:
            info = f"{name}.dist-info"
            metadata = wheel.read(f"{info}/METADATA")
            contents = wheel.read(package)
            stamp = wheel.read(marker)
            structure = (
                wheel.testzip() is None
                and b"Tag: py3-none-any" in wheel.read(f"{info}/WHEEL")
                and package.encode() in wheel.read(f"{info}/RECORD")
            )
    else:
        target = dist / f"{name}.tar.gz"
        with tarfile.open(target, "r:gz") as source:
            # Inspect regular members in place, without extracting the archive.
            def read(path: str) -> bytes:
                member = source.getmember(f"{name}/{path}")
                if not member.isfile():
                    raise ValueError("expected a regular sdist member")
                with source.extractfile(member) as file:
                    return file.read()

            metadata = read("PKG-INFO")
            contents = read(package)
            stamp = read(marker)
            structure = read("pyproject.toml") == (root / "pyproject.toml").read_bytes()
    headers = BytesParser().parsebytes(metadata, headersonly=True)
    return {
        "single_archive": list(dist.iterdir()) == [target],
        "distribution": headers["Name"] == "relay-utils" and headers["Version"] == "0.1.0",
        "structure": structure,
        "module": contents == (root / package).read_bytes(),
        "current_run": stamp == (run + "\n").encode(),
    }


def _migration(root: Path, route: str, run: str) -> dict[str, bool]:
    projects = [(1, "web")]
    tickets = [(1, 1, "fix search")]
    columns = ["id", "project_id", "title"]
    indexes = {"ticket_project": "project_id"}
    if route == "b":
        projects.append((2, "mobile"))
        tickets = [(1, 1, "fix search", "open"), (2, 2, "add search", "closed")]
        columns.append("state")
        indexes["ticket_state"] = "state"
    with _read_db(root / "out/service.sqlite3") as db:
        return {
            "current_run": db.execute("SELECT run FROM batch").fetchall() == [(run,)],
            "integrity": db.execute("PRAGMA integrity_check").fetchall() == [("ok",)],
            "schema_version": db.execute("PRAGMA user_version").fetchone()
            == (1 if route == "a" else 2,),
            "columns": [row[1] for row in db.execute("PRAGMA table_info(ticket)")] == columns,
            "indexes": {row[1] for row in db.execute("PRAGMA index_list(ticket)")} == indexes.keys()
            and all(
                [row[2] for row in db.execute("SELECT * FROM pragma_index_info(?)", (name,))]
                == [column]
                for name, column in indexes.items()
            ),
            "foreign_keys": [row[2:5] for row in db.execute("PRAGMA foreign_key_list(ticket)")]
            == [("project", "project_id", "id")]
            and not db.execute("PRAGMA foreign_key_check").fetchall(),
            "projects": db.execute("SELECT * FROM project ORDER BY id").fetchall() == projects,
            "tickets": db.execute("SELECT * FROM ticket ORDER BY id").fetchall() == tickets,
        }


def _measured(path: Path) -> list[tuple[str, str, bytes]]:
    # tools.lock pins coverage.py schema 7. Compare the recorded line sets as
    # opaque blobs, and verify their decoded line numbers in the public report.
    with _read_db(path) as db:
        return db.execute(
            "SELECT file.path, context.context, line_bits.numbits FROM line_bits "
            "JOIN file ON file.id=line_bits.file_id JOIN context ON context.id=line_bits.context_id "
            "ORDER BY context.context"
        ).fetchall()


def _coverage(root: Path, route: str, run: str) -> dict[str, bool]:
    out = root / "out"
    src = f"pricing_{run}.py"
    lines = list(range(1, 8))
    xml, report, merged = out / "coverage.xml", out / "coverage.json", out / ".coverage"
    if route == "a":
        document = ET.parse(xml).getroot()
        classes = document.findall("./packages/package/classes/class")
        return {
            "single_report": not report.exists() and not merged.exists(),
            "current_run": [c.get("filename") for c in classes] == [src],
            "totals": document.tag == "coverage"
            and document.get("lines-valid") == "7"
            and document.get("lines-covered") == "7",
            "covered_lines": [
                (int(line.attrib["number"]), int(line.attrib["hits"]))
                for line in document.findall(".//line")
            ]
            == [(n, 1) for n in lines],
        }
    data = json.loads(report.read_text())
    file = data["files"][src]
    left, right = (_measured(root / f"shards/.coverage.{side}") for side in ("left", "right"))
    expected = {str(n): ["left", "right"] for n in lines}
    expected.update({"4": ["right"], "5": ["left"]})
    return {
        "single_report": not xml.exists(),
        "current_run": list(data["files"]) == [src],
        "merged_inputs": len(left) == len(right) == 1 and _measured(merged) == left + right,
        "contexts": {n: sorted(c) for n, c in file["contexts"].items()} == expected,
        "covered_lines": file["executed_lines"] == lines and file["missing_lines"] == [],
        "totals": data["totals"]["covered_lines"] == data["totals"]["num_statements"] == 7,
    }


def judge(root: Path, family: str, route: str) -> dict[str, bool]:
    """Inspect artifacts without trusting exit codes, tool text or model claims."""
    if family not in COMMANDS or route not in COMMANDS[family]:
        raise ValueError("invalid workload or route")
    graders = {"T": _tests, "D": _docs, "P": _package, "M": _migration, "R": _coverage}
    run = (root / "run.txt").read_text().strip()
    if any(path.is_symlink() for path in (root / "out").rglob("*")):
        return {"no_output_symlinks": False}
    try:
        return graders[family](root, route, run)
    except (
        OSError,
        EOFError,
        KeyError,
        TypeError,
        ValueError,
        sqlite3.Error,
        ET.ParseError,
        tarfile.TarError,
        zipfile.BadZipFile,
    ):
        return {"artifacts_readable": False}
