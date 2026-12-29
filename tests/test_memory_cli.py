import argparse
import json

import pytest

from reporelay.evidence import Evidence
from reporelay.memory import Notebook
from reporelay.memory_cli import install
from reporelay.workspace import Workspace


@pytest.fixture
def cli(tmp_path):
    state = tmp_path / "private"
    state.mkdir()
    ev = Evidence(Workspace(tmp_path, state))
    now = [10]
    book = Notebook(state / "test.db", "test", verify=ev.verify, clock=lambda: now[0])
    parser = argparse.ArgumentParser()
    install(parser.add_subparsers(required=True))

    def run(*args):
        parsed = parser.parse_args(list(args))
        with ev.batch():
            result = parsed.memory_action(parsed, book, ev)
            json.dumps(result, allow_nan=False)
            return result

    run.time = now
    return run


def test_fact_lifecycle(cli):
    first = ("remember", "local", "pytest", "--expect", "0", "--request", "r1")
    assert cli(*first) == cli(*first) == {"key": "local", "rev": 1}
    cli("remember", "local", "quick", "--expect", "1", "--ttl", "5", "--temporary")
    cli.time[0] = 15
    assert cli("explain", "local", "--at", "12")["text"] == "quick"
    assert cli("get", "local")["status"] == "expired"
    cli("restore", "local", "--base", "1", "--expect", "2")
    assert cli("get", "local")["text"] == "pytest"
    assert "text" not in cli("memories")[0]
    cli("forget", "local", "--expect", "3")
    assert all("text" not in r for r in cli("history", "local"))


def test_review_file(cli, tmp_path):
    file = tmp_path / "rules.md"
    file.write_text("# Test\n## Local\npytest\n")
    args = (
        "remember",
        "test",
        "pytest",
        "--expect",
        "0",
        "--file",
        "rules.md",
        "--heading",
        "Test",
        "--heading",
        "Local",
    )
    preview = cli(*args)
    assert preview == cli("section", "rules.md", "Test", "Local")
    assert cli("memories") == []
    file.write_text("# Test\n## Local\nother\n")
    for option, key in [("--digest", "file_digest"), ("--token", "token")]:
        with pytest.raises(ValueError):
            cli(*args, option, preview[key])
    assert cli("memories") == []
    current = cli(*args)
    cli(*args, "--token", current["token"])
    assert cli("explain", "test")["source"] == current
    assert "evidence" not in cli("brief", "pytest")[0]
    file.write_text("# Test\n## Local\nchanged\n")
    assert cli("get", "test")["status"] == "stale"
    with pytest.raises(ValueError):
        cli("remember", "x", "v", "--expect", "0", "--token", current["token"])


def test_symbol_and_configuration(cli, tmp_path):
    (tmp_path / "demo.py").write_text("def f(): pass\n")
    preview = cli("symbol", "demo.py", "f")
    cli(
        "remember",
        "f",
        "noop",
        "--file",
        "demo.py",
        "--symbol",
        "f",
        "--expect",
        "0",
        "--digest",
        preview["file_digest"],
    )
    (tmp_path / "pyproject.toml").write_text('[project]\nrequires-python=">=3.12"')
    key = "project.requires-python"
    scan = cli("scan")
    cli("accept", key, "--expect", "0", "--digest", scan[key]["file_digest"])
    assert cli("get", key)["text"] == scan[key]["text"]


def test_handoff(cli):
    cli("remember", "local", "pytest", "--expect", "0")
    cli("remember", "ci", "db", "--expect", "0")
    cli("link", "ci", "local", "--kind", "requires", "--expect", "0")
    assert cli("links")[0]["rev"] == 1
    compose = ("compose", "tests", "ci", "--expect", "0")
    review = cli(*compose)
    assert review["members"] == {"ci": 1, "local": 1}
    assert cli("catalog") == {}
    cli(*compose, "--token", review["token"])
    assert cli("catalog") == {"tests": 1}
    assert cli("discover", "db", "pytest", "--literal") == [
        dict(group="tests", group_rev=1, hits={"0": ["ci"], "1": ["local"]})
    ]
    rows = cli("handoff", "tests@1")
    assert {row["text"] for row in rows} == {"db", "pytest"}
    assert all("evidence" not in row for row in rows)
    for pins in [("tests@1", "tests@1"), ("tests@0",), ("tests",), ("tests@1", "--budget", "1")]:
        with pytest.raises(ValueError):
            cli("handoff", *pins)
    cli("unlink", "ci", "local", "--expect", "1")
    with pytest.raises(ValueError):
        cli("handoff", "tests@1")
    cli("retire", "tests", "--expect", "1")
    assert cli("catalog") == {}


def test_private_path_stays_local(cli):
    name = "/home/example/project"
    cli("remember", "local", name, "--expect", "0")
    args = ("compose", name, "local", "--expect", "0")
    cli(*args, "--token", cli(*args)["token"])
    assert cli("get", "local")["text"] == name
    for command in [("brief", "example"), ("discover", "example"), ("handoff", name + "@1")]:
        with pytest.raises(ValueError) as exc:
            cli(*command)
        assert name not in str(exc.value)
