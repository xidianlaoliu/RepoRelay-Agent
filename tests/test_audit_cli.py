"""Exercise opt-in audit at real CLI and tool boundaries, without a network transport."""

import json
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

import pytest
from test_coding_guardrails import Script

from reporelay import cli
from reporelay.audit import Audit, AuditError
from reporelay.project import Project
from reporelay.provider import Action


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    root = tmp_path / "project"
    root.mkdir()
    p = Project(root, state=tmp_path / "state")
    flags = ["--root", str(root), "--state", str(p.folder.parent)]
    monkeypatch.setattr(cli.console, "approve", AsyncMock(return_value=True))
    return flags, p.folder / "audit.jsonl", root


def script(monkeypatch, *responses):
    model = Script(*responses)

    @asynccontextmanager
    async def local(_):
        yield model

    monkeypatch.setattr(cli, "_online", local)
    return model


def records(path):
    return [json.loads(row) for row in path.read_text().splitlines()]


def test_explicit_only_and_local_entries_excluded(setup):
    flags, path, _ = setup
    assert cli.main([*flags, "tree"]) == 0
    assert cli.main([*flags, "--audit", "auth", "status"]) == 0
    assert cli.main([*flags, "--audit", "demo", "--handoff"]) == 0
    assert not path.exists()
    assert cli.main([*flags, "--audit", "tree"]) == 0
    rows = records(path)
    assert rows[0]["event"] == "command_start" and rows[-1]["event"] == "command_end"
    assert {row["command"] for row in rows} == {"tree"}
    assert len({row["audit_id"] for row in rows}) == 1


def test_denial_precedes_effects(setup, monkeypatch):
    flags, path, root = setup
    monkeypatch.setattr(cli.console, "approve", AsyncMock(return_value=False))
    assert cli.main([*flags, "--audit", "shell", "printf marker > proof.txt"]) != 0
    rows = records(path)
    assert any(r["event"] == "approval" and r["ok"] is False for r in rows)
    assert not any(r["event"] == "effect_start" for r in rows)
    assert rows[-1]["event"] == "command_end"
    assert not (root / "proof.txt").exists()
    assert "marker" not in path.read_text()


def test_edit_undo_and_shell_actions_do_not_log_arguments(setup, capsys):
    flags, path, root = setup
    flags += ["--audit"]
    assert (
        cli.main([*flags, "edit", "hidden-content.txt", "--after", "private-body", "--apply"]) == 0
    )
    ticket = capsys.readouterr().out.strip().split("ticket=")[-1]
    assert (root / "hidden-content.txt").read_text() == "private-body"
    assert cli.main([*flags, "undo", ticket]) == 0
    assert not (root / "hidden-content.txt").exists()
    assert cli.main([*flags, "shell", "printf secretmarker"]) == 0
    rows = records(path)
    for operation in ("edit", "undo", "shell"):
        hits = [r for r in rows if r["command"] == operation]
        events = [r["event"] for r in hits]
        assert events.index("approval") < events.index("effect_start") < events.index("effect_end")
        assert events[-1] == "command_end"
    assert len({r["audit_id"] for r in rows}) == 3
    for text in (ticket, "secretmarker", "hidden-content.txt", "private-body"):
        assert text not in path.read_text()


def test_run_events_and_protected_tool_calls(setup, monkeypatch):
    flags, path, root = setup
    script(
        monkeypatch,
        Action("a", "replace", dict(path="note.md", before="", after="filemarker")),
        Action("b", "shell", dict(command="printf privatecmd")),
        "replymarker",
    )
    assert cli.main([*flags, "--audit", "chat", "promptmarker", "--write"]) == 0
    assert (root / "note.md").read_text() == "filemarker"
    rows = records(path)
    for tool in ("replace", "shell"):
        events = [r["event"] for r in rows if r.get("name") == tool]
        assert (
            events.index("approval")
            < events.index("effect_start")
            < events.index("effect_end")
            < events.index("receipt")
        )
    assert len({r["run"] for r in rows if r["event"] == "request"}) == 1
    assert any(r["event"] == "summary" and r["tools"] == 2 for r in rows)
    assert all(
        v not in path.read_text()
        for v in ("note.md", "promptmarker", "filemarker", "privatecmd", "replymarker")
    )


def test_cli_prompt_defaults_to_chat(setup, monkeypatch):
    flags, path, _ = setup
    script(monkeypatch, "privateanswer")
    assert cli.main([*flags, "--audit", "-p", "privatequestion"]) == 0
    assert {r["command"] for r in records(path)} == {"chat"}
    assert "private" not in path.read_text()


@pytest.mark.parametrize("via_agent", [False, True])
def test_failure_to_record_effect_start_prevents_mutation(setup, monkeypatch, via_agent):
    flags, path, root = setup
    original = Audit.emit

    def broken(self, event):
        if event.get("event") == "effect_start":
            raise AuditError("audit_write_failed")
        original(self, event)

    monkeypatch.setattr(Audit, "emit", broken)
    if via_agent:
        model = script(
            monkeypatch, Action("write", "replace", dict(path="note.md", before="", after="new"))
        )
        args = ["chat", "edit", "--write"]
    else:
        args = ["edit", "note.md", "--after", "new", "--apply"]
    assert cli.main([*flags, "--audit", *args]) != 0
    assert not (root / "note.md").exists()
    assert any(r["event"] == "approval" for r in records(path))
    if via_agent:
        assert len(model.requests) == 1


def test_review_rework_correlates_opaque_step_without_prompts(setup, monkeypatch):
    flags, path, root = setup
    goal = {"steps": [{"id": "confidential-team-id", "task": "privategoal"}]}
    (root / "plan.json").write_text(json.dumps(goal))
    script(
        monkeypatch,
        "draft",
        '{"approved":false,"feedback":"specific-reason"}',
        "corrected",
        '{"approved":true,"feedback":"verified-report"}',
    )
    assert (
        cli.main([*flags, "--audit", "team", "plan.json", "--run", "--review", "--rework", "1"])
        == 0
    )
    entries = records(path)
    decisions = [r for r in entries if r["event"] == "review_decision"]
    assert [r["ok"] for r in decisions] == [False, True]
    assert (
        len(
            {
                r["step_hash"]
                for r in entries
                if r["event"] in {"start_step", "review_decision", "rework", "end_step"}
            }
        )
        == 1
    )
    assert [r["index"] for r in entries if r["event"] == "rework"] == [1]
    for fragment in (
        "confidential-team-id",
        "privategoal",
        "specific-reason",
        "corrected",
        "verified-report",
    ):
        assert fragment not in path.read_text()


def test_failure_to_record_result_is_not_a_rollback_or_retry(setup, monkeypatch):
    flags, path, root = setup
    original = Audit.emit

    def broken(self, event):
        if event.get("event") == "effect_end":
            raise AuditError("audit_write_failed")
        original(self, event)

    monkeypatch.setattr(Audit, "emit", broken)
    assert cli.main([*flags, "--audit", "shell", "printf one >> receipt"]) != 0
    assert (root / "receipt").read_text() == "one"
    assert [r["event"] for r in records(path)].count("effect_start") == 1


def test_transient_log_failure_disables_following_team_step(setup, monkeypatch, capsys):
    import os

    flags, path, root = setup
    steps = [{"id": key, "role": "edit", "task": "Create note " + key} for key in ("one", "two")]
    (root / "plan.json").write_text(json.dumps({"steps": steps}))
    model = script(
        monkeypatch,
        *(
            Action(key, "replace", {"path": key + ".txt", "before": "", "after": "content"})
            for key in ("one", "two")
        ),
    )
    write = os.write
    failed = False

    def transient(fd, data):
        nonlocal failed
        if not failed and b'"effect_start"' in data:
            failed = True
            raise OSError("temporary failure with private details")
        return write(fd, data)

    monkeypatch.setattr(os, "write", transient)
    assert cli.main([*flags, "--audit", "team", "plan.json", "--run", "--write"]) == 2
    assert failed and len(model.requests) == 1
    assert not list(root.glob("*.txt"))
    assert records(path)[-1]["event"] == "approval"
    captured = capsys.readouterr()
    assert "audit_write_failed" in captured.err and "private details" not in captured.err


def test_trace_does_not_export_step_names(setup, monkeypatch, capsys):
    flags, _, root = setup
    (root / "plan.json").write_text('{"steps":[{"id":"privateproject","task":"check"}]}')
    script(monkeypatch, "ok")
    assert cli.main([*flags, "--audit", "team", "plan.json", "--run", "--trace"]) == 0
    trace = capsys.readouterr().err
    assert "privateproject" not in trace
    events = [json.loads(line) for line in trace.splitlines()]
    assert [v["step"] for v in events if "step" in v] == [1, 1]


def test_failed_worker_audit_matches_cli(setup, monkeypatch):
    flags, path, _ = setup
    assert cli.main([*flags, "jobs", "add", "query"]) == 0
    script(monkeypatch, " ")
    assert cli.main([*flags, "--audit", "jobs", "work"]) == 1
    assert records(path)[-1]["status"] == "failed"
