"""Safety boundaries across planner, approved edits and subagents."""

import asyncio
import json
from contextlib import asynccontextmanager

import pytest
from test_coding_guardrails import EDIT, Script, data

from reporelay import cli
from reporelay.coding import Assistant
from reporelay.limits import Limits, Run, Stopped
from reporelay.materials import PinnedContext
from reporelay.project import Project
from reporelay.provider import Action
from reporelay.team import propose, team, validate_plan

PLAN = {"steps": [{"id": "inspect", "task": "read demo"}]}
SUBMIT = Action("p", "submit_plan", PLAN)


@pytest.fixture
def bound(tmp_path):
    root = tmp_path / "source"
    root.mkdir()
    (root / "demo").write_text("old")
    (root / "rule.md").write_text("local services only")
    p = Project(root, state=tmp_path / "state")
    note = p.evidence.preview("rule.md")
    b = p.book
    b.put("network", note["preview"], evidence=note["token"], expected=0)
    b.put("verify", "pytest", expected=0)
    b.put("unpublished", "UNPUBLISHED", expected=0)
    b.connect("verify", "network", expected=0)
    for group, key in [("build", "verify"), ("env", "network")]:
        b.publish(group, [key], token=b.prepare([key])["token"], expected=0)
    return PinnedContext(p, {"env": 1, "build": 1})


def test_planner_and_worker_share_whole_groups(bound):
    model = Script(SUBMIT, "result")
    run = Run()
    plan = asyncio.run(propose("plan", model, run, bound))
    assert run.calls == 1
    output = asyncio.run(team(Assistant(bound.project, model, run, pinned=bound), plan))
    assert output["inspect"].status == "ok" and run.calls == 2
    for request in model.requests:
        assert request.content.count("local services only") == 1
        assert "UNPUBLISHED" not in request.content
        assert "pytest" in request.content
    assert data(model.requests[1])["materials"]["handoff"] == bound.material()


def test_plan_file_cannot_authorize_its_own_memory(bound):
    text = json.dumps({**PLAN, "handoff_id": bound.identity})
    with pytest.raises(Stopped, match="plan_materials_mismatch"):
        validate_plan(text)
    with pytest.raises(Stopped, match="plan_materials_mismatch"):
        validate_plan(text, PinnedContext(bound.project, {"env": 1}))
    assert validate_plan(text, bound).steps[0].id == "inspect"


def test_change_during_approval_stops_before_edit(bound):
    p = bound.project

    async def approve(_):
        (p.workspace.root / "rule.md").write_text("revised")
        return True

    model = Script(EDIT)
    with pytest.raises(Stopped, match="materials_changed"):
        asyncio.run(Assistant(p, model, Run(), approve=approve, pinned=bound).chat("update"))
    assert (p.workspace.root / "demo").read_text() == "old"
    assert len(model.requests) == 1


def test_revoke_while_counting_stops_before_generation(bound):
    class Changing(Script):
        async def count(self, request):
            bound.project.book.withdraw("build", expected=1)
            return 15

    model = Changing(SUBMIT)
    with pytest.raises(Stopped, match="materials_changed"):
        asyncio.run(propose("build", model, Run(Limits(tokens=512)), bound))
    assert not model.requests


def test_refuse_memory_widening_and_partial_budget(bound):
    model = Script()
    with pytest.raises(ValueError):
        Assistant(bound.project, model, Run(), recall=True, pinned=bound)
    agent = Assistant(bound.project, model, Run(Limits(context=50)), pinned=bound)
    with pytest.raises(Stopped, match="context_limit"):
        asyncio.run(agent.chat("build"))
    with pytest.raises(ValueError):
        asyncio.run(agent.chat("build", session="chat"))
    assert not model.requests


def test_cli_roundtrip_without_planning_twice(bound, monkeypatch, capsys):
    p = bound.project
    model = Script(SUBMIT, "done")

    @asynccontextmanager
    async def channel(_):
        yield model

    monkeypatch.setattr(cli, "_online", channel)
    flags = ["--root", str(p.workspace.root), "--state", str(p.folder.parent)]
    groups = ["--group", "env@1", "--group", "build@1"]
    assert cli.main([*flags, "plan", "inspect", *groups]) == 0
    text = capsys.readouterr().out
    assert json.loads(text)["handoff_id"] == bound.identity
    (p.workspace.root / "plan.json").write_text(text)
    assert cli.main([*flags, "team", "plan.json"]) == 2
    assert cli.main([*flags, "team", "plan.json", *groups]) == 0
    assert len(model.requests) == 1
    assert cli.main([*flags, "team", "plan.json", *groups, "--run"]) == 0
    assert len(model.requests) == 2
    assert cli.main([*flags, "chat", "hello", *groups, "--recall"]) == 2
    assert cli.main([*flags, "team", "plan.json", *groups, "--checkpoint", "test"]) == 2
