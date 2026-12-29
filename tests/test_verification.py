"""Exercise the edit contract against real temporary files and approved local commands."""

import asyncio
import json
from hashlib import sha256
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError
from test_coding_guardrails import Script

from reporelay.coding import Assistant
from reporelay.dispatch import Plan, Step
from reporelay.limits import Run, Stopped
from reporelay.project import Project
from reporelay.provider import Action
from reporelay.team import team, validate_plan
from reporelay.verification import verify_edit

PATCH = Action("write", "replace", {"path": "demo.txt", "before": "old", "after": "new"})
CHECK = Action("test", "shell", {"command": "test -s demo.txt"})


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "source"
    root.mkdir()
    (root / "demo.txt").write_text("old")
    return Project(root, state=tmp_path / "state")


def plan(**criteria):
    return Plan(
        steps=[
            Step(id="edit", role="edit", task="Update the note", **criteria),
            Step(id="review", role="review", task="Check the note", needs=["edit"]),
        ]
    )


def execute(project, goals, *messages, checkpoint=None, retry=False, approve=None):
    agent = Assistant(
        project, Script(*messages), Run(), approve=approve or AsyncMock(return_value=True)
    )
    return asyncio.run(team(agent, goals, checkpoint=checkpoint, retry=retry))


@pytest.mark.parametrize(
    "fields",
    [
        {"role": "review", "changed_files": ["file"]},
        {"role": "research", "check_command": "test -s file"},
        {"changed_files": []},
        {"changed_files": ["file", "file"]},
        {"changed_files": ["../file"]},
        {"changed_files": ["/file"]},
        {"changed_files": ["dir//file"]},
        {"changed_files": [".env"]},
        {"changed_files": [""]},
        {"changed_files": ["a\0b"]},
        {"check_command": "   "},
        {"check_command": "oops\x00"},
    ],
)
def test_invalid_plan_before_execution(fields):
    with pytest.raises(ValidationError):
        validate_plan(
            json.dumps({"steps": [{"id": "e", "task": "test", "role": "edit", **fields}]})
        )


def test_text_only_does_not_finish_step(project):
    result = execute(project, plan(), "File written and all tests passed.")
    assert result["edit"].status == "uncertain"
    assert "no_edit_effect" in result["edit"].error
    assert result["review"].status == "blocked"
    assert project.workspace.source("demo.txt") == b"old"


def test_file_and_explicit_check_with_two_approvals(project):
    approve = AsyncMock(return_value=True)
    result = execute(
        project,
        plan(changed_files=["demo.txt"], check_command=CHECK.arguments["command"]),
        PATCH,
        CHECK,
        "Updated",
        "Checked",
        approve=approve,
    )
    assert [item.status for item in result.values()] == ["ok", "ok"]
    evidence = result["edit"].verification
    assert evidence.files == {"demo.txt": sha256(b"new").hexdigest()}
    assert evidence.command_sha256 == sha256(CHECK.arguments["command"].encode()).hexdigest()
    assert approve.await_count == 2
    assert result["review"].verification is None


def test_create_with_legacy_plan(project):
    create = Action("new", "replace", {"path": "guide.txt", "before": "", "after": "guide"})
    result = execute(project, plan(), create)
    assert result["edit"].verification.files == {"guide.txt": sha256(b"guide").hexdigest()}


@pytest.mark.parametrize(
    ("criteria", "actions", "reason"),
    [
        ({"changed_files": ["required.txt"]}, [PATCH], "missing_file_changes"),
        ({"check_command": "test -s demo.txt"}, [CHECK, PATCH], "missing_final_check"),
        ({"check_command": "test -s demo.txt"}, [PATCH], "missing_final_check"),
        ({"check_command": "test -f demo.txt"}, [PATCH, CHECK], "missing_final_check"),
        (
            {"changed_files": [], "check_command": "test -s demo.txt"},
            [PATCH, CHECK],
            "command_only_edit",
        ),
        ({}, [CHECK], "missing_file_changes"),
        (
            {},
            [
                PATCH,
                Action("undo", "replace", {"path": "demo.txt", "before": "new", "after": "old"}),
            ],
            "missing_file_changes",
        ),
    ],
)
def test_reject_incomplete_or_stale_proof(project, criteria, actions, reason):
    result = execute(project, plan(**criteria), *actions)
    assert result["edit"].status == "uncertain"
    assert reason in result["edit"].error
    assert result["review"].status == "blocked"


def test_command_only_requires_actual_success(project):
    goals = plan(changed_files=[], check_command=CHECK.arguments["command"])
    assert execute(project, goals, CHECK)["edit"].status == "ok"
    fail = Action("exit", "shell", {"command": "exit 7"})
    result = execute(project, plan(changed_files=[], check_command="exit 7"), fail, "Passed")
    assert result["edit"].status == "uncertain"
    assert result["review"].status == "blocked"


def test_nonzero_even_if_receipt_claims_ok(project):
    effect = {
        "tool": "shell",
        "ok": True,
        "command_sha256": sha256(b"exit 1").hexdigest(),
        "exit_code": 1,
    }
    with pytest.raises(Stopped, match="command_failed"):
        verify_edit(
            project.workspace, plan(changed_files=[], check_command="exit 1").steps[0], [effect]
        )


def test_changed_file_in_final_reply_stops_delivery(project):
    class Drifting(Script):
        async def generate(self, request, cap):
            if self.requests:
                (project.workspace.root / "demo.txt").write_text("external")
            return await super().generate(request, cap)

    agent = Assistant(project, Drifting(PATCH, "done"), Run(), approve=AsyncMock(return_value=True))
    result = asyncio.run(team(agent, plan()))
    assert "edit_changed" in result["edit"].error
    assert result["review"].status == "blocked"


def test_no_automatic_replay_when_evidence_missing(tmp_path, project):
    checkpoint = tmp_path / "state.json"
    goals = plan(check_command="test -s demo.txt")
    result = execute(project, goals, PATCH, checkpoint=checkpoint)
    assert result["edit"].status == "uncertain"
    approve = AsyncMock(return_value=True)
    resumed = execute(
        project, goals, PATCH, CHECK, checkpoint=checkpoint, retry=True, approve=approve
    )
    assert resumed == result
    approve.assert_not_awaited()


def test_checkpoint_revalidates_bytes_and_rejects_unverified_history(tmp_path, project):
    checkpoint = tmp_path / "state.json"
    goals = plan()
    original = execute(project, goals, PATCH, checkpoint=checkpoint)
    assert original["edit"].status == "ok"
    assert execute(project, goals, checkpoint=checkpoint) == original
    (project.workspace.root / "demo.txt").write_text("other")
    with pytest.raises(Stopped, match="edit_changed"):
        execute(project, goals, checkpoint=checkpoint)
    data = json.loads(checkpoint.read_text())
    del data["results"]["edit"]["verification"]
    checkpoint.write_text(json.dumps(data))
    with pytest.raises(Stopped, match="unverified_checkpoint"):
        execute(project, goals, checkpoint=checkpoint)


def test_restored_validation_uses_latest_write_in_dependency_order(tmp_path, project):
    checkpoint = tmp_path / "state.json"
    goals = Plan(
        steps=[
            Step(id="next", task="second", role="edit", needs=["first"]),
            Step(id="first", task="first", role="edit"),
        ]
    )
    second = Action("second", "replace", {"path": "demo.txt", "before": "new", "after": "last"})
    result = execute(project, goals, PATCH, "first", second, "second", checkpoint=checkpoint)
    assert all(v.status == "ok" for v in result.values())
    assert project.workspace.source("demo.txt") == b"last"
    assert execute(project, goals, checkpoint=checkpoint) == result


def test_failing_command_after_edit_blocks_report(project):
    command = "printf 'exit=0\\n'; exit 9"
    result = execute(
        project,
        plan(check_command=command),
        PATCH,
        Action("test", "shell", {"command": command}),
        "All tests passed",
    )
    assert result["edit"].status == "uncertain"
    assert "command_failed" in result["edit"].error
    assert result["review"].status == "blocked"
    assert project.workspace.source("demo.txt") == b"new"


def test_check_command_cannot_silently_change_tracked_file(project):
    command = "printf 'changed' > demo.txt"
    result = execute(
        project, plan(check_command=command), PATCH, Action("test", "shell", {"command": command})
    )
    assert "edit_changed" in result["edit"].error
    assert result["review"].status == "blocked"


def test_cli_reports_step_verification(project, monkeypatch, capsys):
    from contextlib import asynccontextmanager

    from reporelay import cli

    @asynccontextmanager
    async def channel(_):
        yield Script(PATCH, CHECK, "Edited", "Reviewed")

    monkeypatch.setattr(cli, "_online", channel)
    monkeypatch.setattr(cli.console, "approve", AsyncMock(return_value=True))
    path = project.workspace.root / "plan.json"
    path.write_text(
        plan(changed_files=["demo.txt"], check_command=CHECK.arguments["command"]).model_dump_json()
    )
    flags = ["--root", str(project.workspace.root), "--state", str(project.folder.parent)]
    assert cli.main([*flags, "team", "plan.json", "--run", "--write"]) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["status"] == "finished"
    assert output["steps"]["edit"]["verification"]["files"] == {
        "demo.txt": sha256(b"new").hexdigest()
    }


def test_review_time_drift_prevents_finished(project):
    class LateChange(Script):
        async def generate(self, request, cap):
            if len(self.requests) == 2:
                (project.workspace.root / "demo.txt").write_text("outside edit")
            return await super().generate(request, cap)

    agent = Assistant(
        project,
        LateChange(PATCH, "complete", "looks good"),
        Run(),
        approve=AsyncMock(return_value=True),
    )
    with pytest.raises(Stopped, match="edit_changed"):
        asyncio.run(team(agent, plan()))


def test_shell_cannot_fake_net_change_to_declared_target(project):
    shell = Action("cmd", "shell", {"command": "printf temporary > demo.txt"})
    restore = Action(
        "restore", "replace", {"path": "demo.txt", "before": "temporary", "after": "old"}
    )
    result = execute(project, plan(changed_files=["demo.txt"]), shell, restore, "done")
    assert "edit_changed" in result["edit"].error
    assert project.workspace.source("demo.txt") == b"old"
