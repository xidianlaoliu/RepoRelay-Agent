import asyncio
import json
import stat
from unittest.mock import AsyncMock

import pytest
from test_coding_guardrails import Script, data

from reporelay import cli
from reporelay.coding import Assistant
from reporelay.limits import Run
from reporelay.project import Project


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    p = Project(root, state=tmp_path / "private")
    p.sessions.chat(
        "draft", p.sessions.read("chat", "draft"), "pytest configuration", "check tests"
    )
    return p, ["--root", str(root), "--state", str(p.folder.parent)]


def test_skill_preview_create_and_enable(project, monkeypatch, capsys):
    p, flags = project
    save = [*flags, "--audit", "skill", "save", "pytest-run", "--session", "draft"]
    prompt = AsyncMock(return_value=True)
    monkeypatch.setattr(cli.console, "approve", prompt)
    path = p.workspace.root / "skills/pytest-run/SKILL.md"
    assert cli.main(save) == 0
    draft = json.loads(capsys.readouterr().out)["draft"]
    assert not path.exists() and not prompt.called
    assert cli.main([*save, "--apply"]) == 0
    assert draft in prompt.await_args.args[0] and path.read_text() == draft
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    capsys.readouterr()
    match = [*flags, "skill", "match", "pytest configuration"]
    assert cli.main(match) == 0 and json.loads(capsys.readouterr().out)["skill"] is None
    path.write_text("# pytest configuration\n\nCheck test suites.")
    assert cli.main(match) == 0 and json.loads(capsys.readouterr().out)["skill"] == "pytest-run"
    model = Script("result")
    asyncio.run(Assistant(p, model, Run()).chat("pytest configuration", auto_skill=True))
    request = model.requests[0]
    assert "Check test suites" not in request.instructions
    assert "Check test suites" in data(request)["materials"]["skill"]["text"]
    log = (p.folder / "audit.jsonl").read_text()
    assert "skill_save" in log and "check tests" not in log


def test_session_drift_blocks_draft(project, monkeypatch):
    p, flags = project

    async def approve(_):
        p.sessions.chat("draft", p.sessions.read("chat", "draft"), "next", "different")
        return True

    monkeypatch.setattr(cli.console, "approve", approve)
    assert cli.main([*flags, "skill", "save", "test", "--session", "draft", "--apply"]) == 2
    assert not (p.workspace.root / "skills").exists()


def test_manual_and_automatic_are_exclusive():
    with pytest.raises(SystemExit):
        cli.parser().parse_args(["chat", "check", "--skill", "test", "--auto-skill"])
