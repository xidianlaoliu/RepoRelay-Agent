"""A search hit is neither an authorization nor an irrevocable constraint."""

import asyncio
from unittest.mock import AsyncMock

import pytest
from test_coding_guardrails import Script, data

from reporelay.coding import Assistant
from reporelay.limits import Limits, Run, Stopped
from reporelay.materials import PinnedContext
from reporelay.project import Project
from reporelay.provider import Action
from reporelay.sdk import Recall, RepoRelay

COMMAND = "printf done > result"
RULES = {COMMAND: ("active", 1)}
OP = Action("action", "shell", {"command": COMMAND})
READ = Action("read", "read_file", {"path": "result"})


@pytest.fixture
def p(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    project = Project(root, state=tmp_path / "state")
    b = project.book
    b.put("alt", "historical export", expected=0)
    b.put("cmd", "current target", expected=0)
    b.put("env", "local only", expected=0)
    b.connect("cmd", "env")
    b.connect("alt", "cmd", kind="excludes")
    for name, key in [("active", "cmd"), ("manual", "alt")]:
        b.publish(name, [key], token=b.prepare([key])["token"], expected=0)
    return project


def test_candidate_does_not_block_a_different_authorized_action(p):
    before = p.book.catalog()
    script = Script(OP, "ok")
    a = Assistant(
        p,
        script,
        Run(),
        recall=Recall("historical", limit=1),
        shell_rules=RULES,
        approve=AsyncMock(return_value=True),
    )
    assert asyncio.run(a.chat("now")) == "ok"
    assert (p.workspace.root / "result").read_text() == "done"
    assert p.book.catalog() == before
    materials = data(script.requests[0])["materials"]
    assert "handoff" not in materials
    assert [r["key"] for r in materials["candidates"]] == ["alt"]
    assert "current target" not in str(materials)


def test_operator_conflict_stays_binding(p):
    approval = AsyncMock(return_value=True)
    a = Assistant(
        p,
        Script(OP),
        Run(),
        pinned=PinnedContext(p, {"manual": 1}),
        shell_rules=RULES,
        approve=approval,
    )
    with pytest.raises(Stopped, match="shell_rule_unavailable"):
        asyncio.run(a.chat("now"))
    approval.assert_not_awaited()
    assert not (p.workspace.root / "result").exists()


def test_recalled_command_cannot_authorize_itself(p):
    p.book.put("suggest", COMMAND, expected=0)
    approval = AsyncMock(return_value=True)
    a = Assistant(p, Script(OP), Run(), recall=True, approve=approval, shell_rules={})
    with pytest.raises(Stopped, match="shell_not_registered"):
        asyncio.run(a.chat("printf"))
    approval.assert_not_awaited()


def test_stale_first_proposal_discarded_once(p):
    class Updated(Script):
        async def generate(self, request, cap):
            if not self.requests:
                p.book.put("alt", "historical new", expected=1)
            return await super().generate(request, cap)

    script = Updated(OP, "changed")
    approval = AsyncMock(return_value=True)
    run = Run(Limits(calls=2))
    result = asyncio.run(
        Assistant(p, script, run, recall=True, approve=approval).chat("historical")
    )
    assert result == "changed" and run.calls == 2 and run.tools == 0
    assert [data(r)["materials"]["candidates"][0]["rev"] for r in script.requests] == [1, 2]
    approval.assert_not_awaited()


def test_repeated_change_never_loops(p):
    class Unstable(Script):
        async def generate(self, request, cap):
            p.book.put("alt", "historical unstable", expected=len(self.requests) + 1)
            return await super().generate(request, cap)

    script = Unstable(OP, OP)
    with pytest.raises(Stopped, match="memory_changed"):
        asyncio.run(Assistant(p, script, Run(), recall=True).chat("historical"))
    assert len(script.requests) == 2


def test_revoked_during_approval_cannot_refresh_or_launch(p):
    async def revoke(_):
        p.book.put("env", "local forbidden", expected=1)
        return True

    script = Script(OP)
    with pytest.raises(Stopped, match="materials_changed"):
        asyncio.run(
            Assistant(p, script, Run(), recall=True, shell_rules=RULES, approve=revoke).chat(
                "local"
            )
        )
    assert len(script.requests) == 1 and not (p.workspace.root / "result").exists()


@pytest.mark.parametrize("limits", [Limits(calls=2), Limits(tools=1)])
def test_final_turn_has_no_tools_but_contains_receipt(p, limits):
    script = Script(OP, "reported")
    run = Run(limits)
    assert (
        asyncio.run(Assistant(p, script, run, approve=AsyncMock(return_value=True)).chat("run"))
        == "reported"
    )
    req = script.requests[-1]
    assert req.tools == [] and not req.parallel and "Final response" in req.instructions
    assert data(req)["observations"][0]["ok"]
    assert run.calls == 2 and run.tools == 1


def test_final_response_refuses_even_a_valid_tool(p):
    run = Run(Limits(calls=2))
    script = Script(OP, READ)
    with pytest.raises(Stopped, match="final_response_only"):
        asyncio.run(Assistant(p, script, run, approve=AsyncMock(return_value=True)).chat("run"))
    assert run.tools == 1


def test_reported_success_is_not_a_verified_edit(p):
    script = Script(Action("s", "shell", {"command": "false"}), "success")
    client = RepoRelay(p.workspace.root, state=p.folder.parent, model=script)
    step = dict(id="run", role="edit", task="run", changed_files=[], check_command="false")
    result = asyncio.run(
        client.execute(
            {"steps": [step]},
            recall=Recall("historical"),
            approve=AsyncMock(return_value=True),
            run=Run(Limits(tools=1)),
        )
    )
    assert result["run"].status == "uncertain" and result["run"].verification is None


def test_recheck_after_closing_response_still_applies(p):
    class Stale(Script):
        async def generate(self, request, cap):
            if self.requests:
                p.book.put("alt", "historical replacement", expected=1)
            return await super().generate(request, cap)

    script = Stale(OP, "done")
    with pytest.raises(Stopped, match="memory_changed"):
        asyncio.run(
            Assistant(
                p, script, Run(Limits(calls=2)), approve=AsyncMock(return_value=True), recall=True
            ).chat("historical")
        )
    assert len(script.requests) == 2 and (p.workspace.root / "result").exists()
