"""Exercise the assistant loop with a scripted model and no transport."""

import asyncio
import json
from hashlib import sha256
from unittest.mock import AsyncMock

import pytest

from reporelay.coding import Assistant
from reporelay.limits import Limits, Run, Stopped
from reporelay.project import Project
from reporelay.provider import Action, Reply


class Script:
    def __init__(self, *steps):
        self.steps = iter(steps)
        self.requests = []

    async def count(self, request):
        return 10

    async def generate(self, request, cap):
        self.requests.append(request)
        step = next(self.steps, "done")
        if isinstance(step, Action):
            return Reply(action=step, usage=(10, 5))
        return Reply(text=step, usage=(10, 5))


def data(request):
    result = json.loads(request.content.split("<untrusted-data>")[1].split("</untrusted-data>")[0])
    result["observations"] = [
        json.loads(
            item["output"].removeprefix("<untrusted-data>").removesuffix("</untrusted-data>")
        )
        for item in request.transcript[1::2]
    ]
    return result


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-test-only")
    root = tmp_path / "code"
    root.mkdir()
    (root / "demo").write_text("old")
    return Project(root, state=tmp_path / "state")


EDIT = Action("edit1", "replace", dict(path="demo", before="old", after="new"))


def test_change_while_awaiting_approval(project):
    async def approve(detail):
        assert "-old" in detail and "+new" in detail
        (project.workspace.root / "demo").write_text("concurrent")
        return True

    model = Script(EDIT)
    asyncio.run(Assistant(project, model, Run(), approve=approve).chat("edit"))
    assert project.workspace.read("demo") == "concurrent"
    assert data(model.requests[-1])["observations"][-1]["ok"] is False


@pytest.mark.parametrize("when", ["before", "during"])
def test_session_cas_blocks_outdated_approval(project, when):
    class ChangingModel(Script):
        async def generate(self, request, cap):
            if when == "before":
                project.sessions.clear("A")
            return await super().generate(request, cap)

    async def approve(detail):
        assert when == "during"
        project.sessions.clear("A")
        return True

    agent = Assistant(project, ChangingModel(EDIT), Run(), approve=approve)
    with pytest.raises(Stopped, match="session_changed"):
        asyncio.run(agent.chat("edit", session="A"))
    assert project.workspace.read("demo") == "old"


@pytest.mark.parametrize("action", [EDIT, Action("s", "shell", {"command": "echo test"})])
def test_reject_stops_immediately(project, action, monkeypatch):
    shell = AsyncMock()
    monkeypatch.setattr(project.workspace, "run", shell)
    model = Script(action, action)
    with pytest.raises(Stopped, match="approval_denied"):
        asyncio.run(
            Assistant(project, model, Run(), approve=AsyncMock(return_value=False)).chat("test")
        )
    shell.assert_not_called()
    assert project.workspace.read("demo") == "old" and len(model.requests) == 1


@pytest.mark.parametrize("role", ["research", "review"])
@pytest.mark.parametrize("name", ["replace", "shell", "consult", "remote"])
def test_readonly_blocks_forged_action(project, role, name):
    approve = AsyncMock(return_value=True)
    model = Script(Action("bad", name, {}))
    agent = Assistant(project, model, Run(), approve=approve, delegate=True)
    with pytest.raises(Stopped, match="invalid_action"):
        asyncio.run(agent.chat("read", role=role))
    assert not {"replace", "shell", "consult", "remote"} & {
        t["name"] for t in model.requests[0].tools
    }
    approve.assert_not_called()


@pytest.mark.parametrize("cycle", [["tree"], ["tree", "read_file"]])
def test_no_progress_ignores_new_call_ids(project, cycle):
    steps = [
        Action(str(i), name, {"path": "demo"} if name == "read_file" else {})
        for i, name in enumerate(cycle * 3)
    ]
    model = Script(*steps)
    with pytest.raises(Stopped, match="no_progress"):
        asyncio.run(Assistant(project, model, Run()).chat("check"))
    assert len(model.requests) == len(steps)


def test_reused_id_rejected_before_mutation(project):
    model = Script(Action(EDIT.id, "tree", {}), EDIT)
    approval = AsyncMock(return_value=True)
    with pytest.raises(Stopped, match="invalid_action"):
        asyncio.run(Assistant(project, model, Run(), approve=approval).chat("test"))
    approval.assert_not_called()


def test_repeated_remote_ignores_argument_order(project):
    channel = AsyncMock()
    channel.list_tools.return_value = [{"name": "post"}]
    channel.invoke.return_value = "accepted"
    approve = AsyncMock(return_value=True)
    requests = [
        Action(str(i), "remote", dict(name="post", arguments=args))
        for i, args in enumerate([{"a": 1, "b": 2}, {"b": 2, "a": 1}])
    ]
    agent = Assistant(project, Script(*requests), Run(), approve=approve, channel=channel)
    with pytest.raises(Stopped, match="repeat_effect"):
        asyncio.run(agent.chat("execute"))
    approve.assert_awaited_once()
    channel.invoke.assert_awaited_once()


def test_repeated_shell_ignores_timeout(project, monkeypatch):
    runner = AsyncMock(return_value="exit=0\ndone")
    monkeypatch.setattr(project.workspace, "run", runner)
    model = Script(*(Action(str(i), "shell", dict(command="echo test", timeout=i)) for i in (2, 3)))
    with pytest.raises(Stopped, match="repeat_effect"):
        asyncio.run(
            Assistant(project, model, Run(), approve=AsyncMock(return_value=True)).chat("execute")
        )
    runner.assert_awaited_once()


def test_session_separation_and_no_implicit_history(project):
    model = Script("answerA", "answerB", "anon", "answerA2")
    agent = Assistant(project, model, Run())
    for session in ["A", "B", None, "A"]:
        asyncio.run(agent.chat("question", session=session))
    assert [data(req)["history"] for req in model.requests] == [
        [],
        [],
        [],
        [{"question": "question", "answer": "answerA"}],
    ]


def test_large_receipt_is_read_by_digest_and_scoped_to_one_chat(project):
    value = "甲" * 18000 + "middle" + "乙" * 18000
    (project.workspace.root / "large").write_text(value)
    key = sha256(value.encode()).hexdigest()
    page = Action("page", "read_receipt", dict(key=key, start=18000, chars=6))
    model = Script(Action("read", "read_file", {"path": "large"}), page, "ok", page, "done")
    agent = Assistant(project, model, Run(Limits(context=4096)))
    asyncio.run(agent.chat("read"))
    first = data(model.requests[1])["observations"][0]
    assert (
        first["artifact"] == key
        and model.requests[1].transcript[1]["call_id"] == "read"
        and "middle" not in first["preview"]
    )
    assert data(model.requests[2])["observations"][1]["data"] == "middle"
    asyncio.run(agent.chat("other chat"))
    last = data(model.requests[-1])["observations"][-1]
    assert not last["ok"] and "middle" not in last["data"]


def test_large_private_output_is_neither_forwarded_nor_archived(project):
    value = "x" * 34000 + "\npassword=synthetic-demo-value"
    (project.workspace.root / "large").write_text(value)
    model = Script(Action("read", "read_file", {"path": "large"}))
    asyncio.run(Assistant(project, model, Run()).chat("read"))
    assert "synthetic-demo-value" not in model.requests[-1].content
    assert not data(model.requests[-1])["observations"][0]["ok"]
    assert not list((project.folder / "outputs").iterdir())


def test_consult_shares_total_call_budget(project):
    model = Script(Action("ask", "consult", dict(question="review")), "reviewed")
    run = Run(Limits(calls=2))
    agent = Assistant(project, model, run, delegate=True, approve=AsyncMock(return_value=True))
    with pytest.raises(Stopped, match="call_limit"):
        asyncio.run(agent.chat("inspect"))
    assert len(model.requests) == 2
    assert "consult" not in {t["name"] for t in model.requests[1].tools}


def test_remote_discovery_respects_total_time(project):
    async def slow_list():
        # A finite fallback keeps this test bounded even without enforcement.
        await asyncio.sleep(0.3)
        pytest.fail("discovery continued beyond the total run budget")

    channel = AsyncMock()
    channel.list_tools.side_effect = slow_list
    agent = Assistant(
        project, Script(), Run(Limits(seconds=0.04)), approve=AsyncMock(), channel=channel
    )
    with pytest.raises((TimeoutError, Stopped)):
        asyncio.run(agent.chat("list"))
    channel.invoke.assert_not_called()


def test_waiting_for_permission_cannot_outlive_budget(project):
    async def slow_consent(detail):
        await asyncio.sleep(0.3)
        pytest.fail("approval was not cancelled")

    agent = Assistant(project, Script(EDIT), Run(Limits(seconds=0.04)), approve=slow_consent)
    with pytest.raises((TimeoutError, Stopped)):
        asyncio.run(agent.chat("edit"))
    assert project.workspace.read("demo") == "old"
