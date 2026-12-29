"""End-to-end read batches through a local Responses transport and the actual workspace."""

import asyncio
import json
import threading
from unittest.mock import Mock

import pytest
from test_provider_transport import call, message, offline, response
from test_workflow_transport import observations

from reporelay.coding import Assistant
from reporelay.limits import Limits, Run, Stopped
from reporelay.project import Project
from reporelay.provider import ProviderError


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    for name in ("a", "b", "c"):
        (root / name).write_text("hello " + name)
    return Project(root, state=tmp_path / "private")


def read(name):
    return call(json.dumps({"path": name})) | {"id": "fc_" + name, "call_id": "read_" + name}


def test_real_files_overlap_and_transcript_stays_in_order(monkeypatch, project):
    gate = threading.Barrier(2, timeout=3)
    actual = project.workspace.read

    def together(**args):
        gate.wait()
        return actual(**args)

    monkeypatch.setattr(project.workspace, "read", together)

    async def scenario():
        batch = response(read("a"), read("b"))
        run = Run(Limits(tools=3))
        async with offline(monkeypatch, [batch, response(message())]) as (model, sent):
            assert await Assistant(project, model, run).chat("inspect") == "完成"
            assert run.tools == 2
            first, second = [data for _, data in sent]
            assert first["parallel_tool_calls"] and not second["parallel_tool_calls"]
            receipts = observations(second)
            assert [row["id"] for row in receipts] == ["read_a", "read_b"]
            assert "hello a" in receipts[0]["data"] and "hello b" in receipts[1]["data"]

    asyncio.run(scenario())


@pytest.mark.parametrize("issue", ["budget", "invalid", "mixed", "duplicate"])
def test_bad_batch_does_not_read_first_file(monkeypatch, project, issue):
    reader = Mock(side_effect=AssertionError("must not execute"))
    monkeypatch.setattr(project.workspace, "read", reader)
    items = [read("a"), read("b")]
    if issue == "budget":
        items.append(read("c"))
    if issue == "invalid":
        items[1]["arguments"] = '{"start":-1}'
    if issue == "mixed":
        items[1]["name"] = "shell"
    if issue == "duplicate":
        items[1]["call_id"] = "read_a"

    async def scenario():
        run = Run(Limits(tools=2))
        async with offline(monkeypatch, [response(*items)]) as (model, _):
            with pytest.raises((Stopped, ProviderError)):
                await Assistant(project, model, run).chat("inspect")
            assert run.tools == 0
            reader.assert_not_called()

    asyncio.run(scenario())


def test_file_error_is_local_to_one_call(monkeypatch, project):
    async def scenario():
        replies = [response(read("missing"), read("b")), response(message())]
        async with offline(monkeypatch, replies) as (model, sent):
            await Assistant(project, model, Run()).chat("inspect")
            assert [r["ok"] for r in observations(sent[-1][1])] == [False, True]

    asyncio.run(scenario())
