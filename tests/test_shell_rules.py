"""Command-specific evidence must be checked without becoming a model permission."""

import asyncio
import json
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

import pytest
from test_coding_guardrails import Script

from reporelay import cli
from reporelay.coding import Assistant
from reporelay.dispatch import Plan
from reporelay.limits import Run, Stopped
from reporelay.materials import PinnedContext
from reporelay.project import Project
from reporelay.provider import Action
from reporelay.sdk import RepoRelay
from reporelay.team import team

CMD = "printf checked > ran"
RULES = {CMD: ("runner", 1)}
PLAN = {"steps": [dict(id="run", role="edit", task="verify", changed_files=[], check_command=CMD)]}


def shell(command=CMD, key="s"):
    return Action(key, "shell", {"command": command})


def publish(p, group, root, expected=0):
    token = p.book.prepare([root])["token"]
    return p.book.publish(group, [root], expected=expected, token=token)


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "code"
    root.mkdir()
    p = Project(root, state=tmp_path / "state")
    p.book.clock = lambda: 100
    for name, body in [
        ("rule", "PRIVATE_COMMAND_RULE"),
        ("env", "PRIVATE_CONDITION"),
        ("brief", "topic"),
    ]:
        path = root / (name + ".md")
        path.write_text(f"# Policy\n{body}\n\n# Notes\nunchanged\n")
        token = p.evidence.preview(path.name, heading=["Policy"])["token"]
        p.book.put(name, body, expected=0, evidence=token, ttl=10 if name == "env" else None)
    p.book.connect("rule", "env")
    publish(p, "runner", "rule")
    publish(p, "topic", "brief")
    return p


def agent(p, approve, *, model=None, rules=RULES, pins=None, run=None):
    return Assistant(
        p,
        model or Script(shell()),
        run or Run(),
        approve=approve,
        pinned=PinnedContext(p, pins) if pins else None,
        shell_rules=rules,
    )


def test_command_rule_is_local_only_and_unrelated_change_allowed(project):
    p = project
    seen = []
    requests = Script(shell())
    events = []

    async def approve(detail):
        seen.append(detail)
        path = p.workspace.root / "rule.md"
        path.write_text(path.read_text().replace("unchanged", "new note"))
        return True

    a = agent(p, approve, model=requests, pins={"topic": 1}, run=Run(report=events.append))
    asyncio.run(a.chat("run"))
    assert (p.workspace.root / "ran").read_text() == "checked"
    assert len(seen) == 1 and CMD in seen[0] and '["runner",1]' in seen[0]
    assert a.pinned.pins == {"topic": 1}
    assert len(requests.requests) == 2
    for value in ("PRIVATE_COMMAND_RULE", "PRIVATE_CONDITION", "runner"):
        assert value not in repr(requests.requests) + repr(events) + repr(
            seen[0].split("命令依据")[0]
        )


@pytest.mark.parametrize(
    "change", ["rule", "env", "brief", "withdraw", "expiry", "edge", "new_group", "new_fact"]
)
def test_change_during_confirmation_blocks_before_process_start(project, change):
    p = project

    async def approve(detail):
        if change in {"rule", "env", "brief"}:
            (p.workspace.root / (change + ".md")).write_text("# Policy\nrevoked\n")
        elif change == "expiry":
            p.book.clock = lambda: 110
        elif change == "edge":
            p.book.connect("rule", "env", expected=1, active=False)
        elif change == "withdraw":
            p.book.withdraw("runner", expected=1)
        elif change == "new_group":
            publish(p, "runner", "rule", expected=1)
        else:
            p.book.put("env", "new", expected=1)
        return True

    runner = AsyncMock()
    p.workspace.run = runner
    a = agent(p, approve, pins={"topic": 1})
    with pytest.raises(Stopped, match="materials_changed"):
        asyncio.run(a.chat("run"))
    runner.assert_not_awaited()


@pytest.mark.parametrize(
    "rules", [{}, {CMD + " ": ("runner", 1)}, {"printf checked": ("runner", 1)}]
)
def test_full_string_only_before_approval(project, rules):
    approve = AsyncMock(return_value=True)
    with pytest.raises(Stopped, match="shell_not_registered"):
        asyncio.run(agent(project, approve, rules=rules).chat("run"))
    approve.assert_not_awaited()
    assert not (project.workspace.root / "ran").exists()


@pytest.mark.parametrize(
    "invalid", [("x", True), ("x", 0), ("x", 1.0), (" ", 1), ("g", 2**53), ["x", 1], None]
)
def test_invalid_binding(project, invalid):
    with pytest.raises(ValueError):
        agent(project, None, rules={CMD: invalid})


@pytest.mark.parametrize(
    "reason", ["same_name", "missing", "stale", "conflict", "groups", "budget"]
)
def test_unavailable_bindings_never_reach_approval(project, reason):
    p = project
    pins = {"topic": 1}
    rules = RULES
    if reason == "same_name":
        pins = {"runner": 1}
        rules = {CMD: ("runner", 2)}
    elif reason == "missing":
        rules = {CMD: ("missing", 1)}
    elif reason == "stale":
        (p.workspace.root / "rule.md").unlink()
    elif reason == "conflict":
        p.book.connect("env", "brief", kind="excludes")
        publish(p, "runner", "rule", 1)
        publish(p, "topic", "brief", 1)
        rules = {CMD: ("runner", 2)}
        pins = {"topic": 2}
        PinnedContext(p, {"runner": 2})
    elif reason == "groups":
        for name in ("x", "y", "z"):
            publish(p, name, "brief")
            pins[name] = 1
    else:
        p.book.put("long", "a" * 11998, expected=0)
        publish(p, "large", "long")
        pins = {"large": 1}
    approve = AsyncMock(return_value=True)
    with pytest.raises(Stopped, match="shell_rule_unavailable"):
        asyncio.run(agent(p, approve, pins=pins, rules=rules).chat("run"))
    approve.assert_not_awaited()
    assert not (p.workspace.root / "ran").exists()


def test_same_revision_deduplicated_and_callback_can_still_deny(project):
    approve = AsyncMock(return_value=False)
    with pytest.raises(Stopped, match="approval_denied"):
        asyncio.run(agent(project, approve, pins={"runner": 1}).chat("run"))
    approve.assert_awaited_once()
    assert not (project.workspace.root / "ran").exists()


def test_original_mapping_cannot_grant_another_command(project):
    rules = RULES.copy()
    other = "printf no > another"

    async def approve(_):
        rules[other] = ("runner", 1)
        return True

    a = agent(project, approve, rules=rules, model=Script(shell(), shell(other, "two")))
    with pytest.raises(Stopped, match="shell_not_registered"):
        asyncio.run(a.chat("twice"))
    assert (project.workspace.root / "ran").read_text() == "checked"
    assert not (project.workspace.root / "another").exists()


def test_cannot_reuse_checkpoint_without_validating_policy(project, tmp_path):
    a = agent(project, AsyncMock(return_value=True))
    with pytest.raises(ValueError, match="检查点"):
        asyncio.run(team(a, Plan.model_validate(PLAN), checkpoint=tmp_path / "previous"))


@pytest.mark.parametrize("entry", ["sdk", "team", "chat"])
def test_operator_entry_points(tmp_path, monkeypatch, entry):
    root = tmp_path / "code"
    root.mkdir()
    state = tmp_path / "state"
    model = Script(shell())
    client = RepoRelay(root, state=state, model=model)
    client.project.book.put("rule", "check", expected=0)
    publish(client.project, "runner", "rule")
    approval = AsyncMock(return_value=True)
    if entry == "sdk":
        result = asyncio.run(client.execute(PLAN, approve=approval, shell_rules=RULES))
        assert result["run"].status == "ok" and result["run"].verification.command_sha256
    else:

        @asynccontextmanager
        async def online(_):
            yield model

        monkeypatch.setattr(cli, "_online", online)
        monkeypatch.setattr(cli.console, "approve", approval)
        (root / "plan.json").write_text(json.dumps(PLAN))
        flags = ["--root", str(root), "--state", str(state)]
        task = ["chat", "run"] if entry == "chat" else ["team", "plan.json", "--run"]
        bind = ["--shell-rule", "runner@1", CMD]
        for invalid in (
            bind,
            ["--write", *bind, *bind],
            ["--write", "--shell-rule", "runner", CMD],
        ):
            assert cli.main(flags + task + invalid) == 2
        assert not model.requests
        assert cli.main(flags + task + ["--write", *bind]) == 0
    approval.assert_awaited_once()
    assert '["runner",1]' in approval.await_args.args[0]
    assert (root / "ran").read_text() == "checked"


@pytest.mark.parametrize("ref, cmd", [("runner@1", "  "), ("runner@9007199254740992", CMD)])
def test_team_preview_validates_operator_map_before_opening_model(tmp_path, ref, cmd, capsys):
    root = tmp_path / "code"
    root.mkdir()
    (root / "plan.json").write_text(json.dumps(PLAN))
    flags = ["--root", str(root), "--state", str(tmp_path / "state")]
    assert cli.main(flags + ["team", "plan.json", "--write", "--shell-rule", ref, cmd]) == 2
    assert "命令依据" in capsys.readouterr().err


def test_remainder_does_not_swallow_operator_rules(tmp_path, capsys):
    root = tmp_path / "code"
    root.mkdir()
    flags = ["--root", str(root), "--state", str(tmp_path / "state")]
    args = ["chat", "run", "--write", "--mcp", "unused", "--shell-rule", "runner@1", CMD]
    assert cli.main(flags + args) == 2
    assert "--mcp 之前" in capsys.readouterr().err


def test_only_selected_command_is_resolved(project):
    rules = {**RULES, "not requested": ("missing", 2)}
    a = agent(project, AsyncMock(return_value=True), rules=rules)
    asyncio.run(a.chat("run"))
    assert (project.workspace.root / "ran").read_text() == "checked"


def test_plan_cannot_introduce_policy(tmp_path):
    relay = RepoRelay(
        tmp_path / ".", state=tmp_path.parent / (tmp_path.name + "-state"), model=Script()
    )
    with pytest.raises(ValueError):
        asyncio.run(
            relay.execute(dict(PLAN, shell_rules=RULES), approve=AsyncMock(return_value=True))
        )


@pytest.mark.parametrize("registered", [False, True])
def test_command_only_step_cannot_run_a_later_command_first(project, registered):
    prepare = "printf ready > prepared"
    script = Script(shell())
    approve = AsyncMock(return_value=True)
    graph = Plan.model_validate(
        {
            "steps": [
                dict(
                    id="prepare", role="edit", task="seed", changed_files=[], check_command=prepare
                ),
                dict(
                    id="run",
                    role="edit",
                    task="verify",
                    needs=["prepare"],
                    changed_files=[],
                    check_command=CMD,
                ),
            ]
        }
    )
    rules = {**RULES, prepare: ("runner", 1)} if registered else None
    a = agent(project, approve, model=script, rules=rules)
    result = asyncio.run(team(a, graph))
    assert "command_only_edit" in result["prepare"].error
    assert result["run"].status == "blocked"
    assert not (project.workspace.root / "ran").exists()
    assert "replace" not in {t["name"] for t in script.requests[0].tools}
    approve.assert_not_awaited()


def test_command_only_step_never_changes_files_via_replace(project):
    edit = Action("edit", "replace", {"path": "ran", "before": "", "after": "side effect"})
    approval = AsyncMock(return_value=True)
    result = asyncio.run(
        team(agent(project, approval, model=Script(edit)), Plan.model_validate(PLAN))
    )
    assert "command_only_edit" in result["run"].error
    approval.assert_not_awaited()
    assert not (project.workspace.root / "ran").exists()
