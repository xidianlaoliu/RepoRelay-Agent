import asyncio
from unittest.mock import AsyncMock

import pytest
from test_coding_guardrails import Script

from reporelay.provider import Action
from reporelay.sdk import Limits, RepoRelay, Run, Stopped


@pytest.fixture
def workspace(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    state = tmp_path / "state"
    client = RepoRelay(root, state=state)
    b = client.project.book
    b.put("tests", "local pytest", expected=0)
    b.publish("testing", ["tests"], expected=0, token=b.prepare(["tests"])["token"])
    return root, state


def test_local_only_by_default(workspace):
    root, state = workspace
    relay = RepoRelay(root, state=state)
    assert relay.brief("pytest")[0]["key"] == "tests"
    assert relay.handoff({"testing": 1})[0]["text"] == "local pytest"
    assert not RepoRelay(root, state=state, profile="other").brief("pytest")
    with pytest.raises(ValueError, match="模型"):
        asyncio.run(relay.chat("hello"))


def test_plan_bound_to_group_and_shared_budget(workspace):
    root, state = workspace
    model = Script(Action("p", "submit_plan", {"steps": [{"id": "a", "task": "check"}]}), "report")
    client = RepoRelay(root, state=state, model=model)
    budget = Run(Limits(calls=2))

    async def run():
        plan = await client.plan("goal", groups={"testing": 1}, run=budget)
        assert "handoff_id" in plan and budget.calls == 1
        with pytest.raises(Stopped, match="plan_materials_mismatch"):
            await client.execute(plan, run=budget)
        result = await client.execute(plan, groups={"testing": 1}, run=budget)
        assert result["a"].text == "report"
        with pytest.raises(Stopped, match="call_limit"):
            await client.chat("next", run=budget)

    asyncio.run(run())
    assert len(model.requests) == 2


def test_ask_requires_matching_preview(workspace):
    root, state = workspace
    model = Script(Action("a", "abstain", {}))
    client = RepoRelay(root, state=state, model=model)
    groups = {"testing": 1}
    confirmation = client.preview(["why"], groups)["confirmation"]
    for bad in ("", confirmation):
        with pytest.raises(Stopped, match="preview_changed"):
            asyncio.run(client.ask(["other"], groups, confirmation=bad))
    assert not model.requests
    response = asyncio.run(client.ask(["why"], groups, confirmation=confirmation))
    assert response["status"] == "abstained"


def test_effects_need_explicit_approval_and_verified_output(workspace):
    root, state = workspace
    model = Script(
        Action("w", "replace", {"path": "test.txt", "before": "", "after": "proof"}), "ok"
    )
    client = RepoRelay(root, state=state, model=model)
    plan = {
        "steps": [
            {"id": "w", "task": "create test file", "role": "edit", "changed_files": ["test.txt"]}
        ]
    }
    with pytest.raises(ValueError, match="write"):
        asyncio.run(client.execute(plan))
    assert not model.requests and not (root / "test.txt").exists()
    approve = AsyncMock(return_value=True)
    row = asyncio.run(client.execute(plan, approve=approve))["w"]
    assert approve.await_count == 1
    assert row.status == "ok" and row.verification.files["test.txt"]


def test_approval_callback_must_return_true(workspace):
    root, state = workspace
    model = Script(Action("w", "replace", {"path": "test.txt", "before": "", "after": "proof"}))
    client = RepoRelay(root, state=state, model=model)
    plan = {"steps": [{"id": "w", "task": "create test file", "role": "edit"}]}
    result = asyncio.run(client.execute(plan, approve=AsyncMock(return_value="no")))
    assert result["w"].status == "uncertain"
    assert not (root / "test.txt").exists()
