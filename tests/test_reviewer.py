"""Controlled review decisions, real files and approvals, no external requests."""

import asyncio
import json
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

import pytest
from test_coding_guardrails import Script, data

from reporelay import cli
from reporelay.coding import Assistant
from reporelay.dispatch import Plan, Step
from reporelay.limits import Limits, Run
from reporelay.project import Project
from reporelay.provider import Action
from reporelay.team import team

YES = '{"approved":true,"feedback":"verified"}'
NO = '{"approved":false,"feedback":"inspect the definition again"}'


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    (root / "a").write_text("old")
    return Project(root, state=tmp_path / "state")


def patch(old="old", new="new"):
    return Action("change", "replace", {"path": "a", "before": old, "after": new})


def run(p, script, *, role="research", retries=1, calls=12, **extra):
    approve = AsyncMock(return_value=True)
    agent = Assistant(p, Script(*script), Run(Limits(calls=calls)), approve=approve)
    plan = Plan(steps=[Step(id="job", task="inspect", role=role, **extra)])
    result = asyncio.run(team(agent, plan, review=True, rework=retries))
    return result["job"], agent, approve


def test_review_isolated_and_feedback_untrusted(project):
    row, a, _ = run(project, ["first", NO, "second", YES])
    assert row.text == "second" and a.run.calls == 4
    reviewer = a.model.requests[1]
    assert data(reviewer)["materials"]["role"] == "review"
    assert not {"shell", "replace", "consult", "remote"} & {t["name"] for t in reviewer.tools}
    again = a.model.requests[2]
    assert "inspect the definition again" not in again.instructions
    inputs = data(again)["materials"]["prerequisite_reports"]
    assert inputs["review_feedback"] == "inspect the definition again"
    assert inputs["previous_report"] == "first"


@pytest.mark.parametrize(
    "invalid",
    [
        "approved",
        "{}",
        '{"approved":"yes","feedback":"ok"}',
        '{"approved":true,"feedback":""}',
        '{"approved":true,"approved":false,"feedback":"ok"}',
    ],
)
def test_bad_verdict_is_not_a_retry(project, invalid):
    row, a, _ = run(project, ["report", invalid])
    assert row.status == "failed" and "invalid_review" in row.error and a.run.calls == 2


def test_review_cannot_approve_its_own_write(project):
    row, _, approve = run(project, ["work", patch()])
    assert row.status == "failed" and "invalid_action" in row.error
    approve.assert_not_called()
    assert project.workspace.source("a") == b"old"


def test_rework_budget_and_call_limit(project):
    row, a, _ = run(project, ["a", NO, "b", NO, "c", YES])
    assert row.status == "failed" and "review_rejected" in row.error and a.run.calls == 4
    row, a, _ = run(project, ["a", NO], calls=2)
    assert row.status == "failed" and "call_limit" in row.error and a.run.calls == 2


def test_edit_needs_new_approval_and_net_proof(project):
    row, a, approve = run(
        project, [patch(), "first", NO, patch("new", "better"), "second", YES], role="edit"
    )
    assert row.status == "ok" and row.verification and a.run.calls == 6
    assert approve.await_count == 2 and project.workspace.source("a") == b"better"


def test_rework_cannot_reuse_proof(project):
    row, a, _ = run(project, [patch(), "first", NO, "second", YES], role="edit")
    assert row.status == "uncertain" and a.run.calls == 4


def test_no_retry_of_command_only_step(project):
    cmd = Action("check", "shell", {"command": "test -f a"})
    row, a, approve = run(
        project, [cmd, "tested", NO], role="edit", changed_files=[], check_command="test -f a"
    )
    assert row.status == "uncertain" and approve.await_count == 1 and a.run.calls == 3


def test_no_review_of_explicit_reviewer(project):
    row, a, _ = run(project, ["verdict"], role="review")
    assert row.status == "ok" and a.run.calls == 1


def test_cli_subplan_and_review_share_one_budget(project, monkeypatch, capsys):
    model = Script(
        Action("p", "submit_research_plan", {"steps": [{"id": "child", "task": "inspect"}]}),
        "evidence",
        "report",
        YES,
    )

    @asynccontextmanager
    async def online(_):
        yield model

    monkeypatch.setattr(cli, "_online", online)
    root = project.workspace.root
    (root / "plan.json").write_text('{"steps":[{"id":"parent","task":"investigate"}]}')
    flags = [
        "--root",
        str(root),
        "--state",
        str(project.folder.parent),
        "team",
        "plan.json",
        "--run",
    ]
    assert cli.main([*flags, "--rework", "1"]) == 2
    assert cli.main([*flags, "--subplan", "--checkpoint", "x"]) == 2
    assert cli.main([*flags, "--review", "--checkpoint", "x"]) == 2
    assert not model.requests
    assert cli.main([*flags, "--subplan", "--review", "--calls", "4"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["usage"]["calls"] == 4 and report["steps"]["parent"]["text"] == "report"
    assert "evidence" in model.requests[2].content
