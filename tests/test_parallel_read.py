"""Protocol and scheduling checks, with no external service or clock-based speed claims."""

import asyncio
from types import SimpleNamespace

import pytest
from test_provider_transport import COUNT, TOOL, USAGE, call, offline, response

from reporelay.parallel import run_reads
from reporelay.provider import Action, ProviderError, Request, parse


def calls(n):
    return [call() | {"call_id": f"call_{i}", "id": f"fc_{i}"} for i in range(n)]


def batch(*items, parallel=True, tools=(TOOL,)):
    payload = response(*items)
    payload["output"] = [SimpleNamespace(**item) for item in items]
    payload["output_text"] = ""
    payload["usage"] = SimpleNamespace(**USAGE)
    return parse(SimpleNamespace(**payload), 64, parallel=parallel, tools=list(tools))


def test_batch_is_opt_in_and_separate_from_single_action():
    assert batch(*calls(1)).action.id == "call_0"
    result = batch(*calls(6))
    assert result.action is None and result.usage == (19, 6)
    assert [a.id for a in result.actions] == [f"call_{i}" for i in range(6)]
    with pytest.raises(ValueError):
        Request("Only one structured answer", "goal", [TOOL], parallel=True, force=True)
    with pytest.raises(ProviderError):
        batch(*calls(2), parallel=False)
    with pytest.raises(ProviderError):
        batch(*calls(2), tools=[])
    with pytest.raises(ProviderError):
        batch(*calls(7))


@pytest.mark.parametrize(
    "change",
    [
        {"name": "shell"},
        {"name": "replace"},
        {"name": "remote"},
        {"name": "consult"},
        {"name": "unknown_tool"},
        {"name": "submit_plan"},
        {"name": "cite"},
        {"arguments": '{"path":"one","path":"two"}'},
        {"arguments": '{"password":"never-log-this"}'},
        {"call_id": "call_0"},
        {"call_id": " "},
        {"status": "incomplete"},
    ],
)
def test_bad_member_rejects_whole_batch(change):
    first, second = calls(2)
    with pytest.raises(ProviderError) as error:
        batch(first, second | change, tools=[TOOL, TOOL | {"name": change.get("name", "tree")}])
    assert error.value.usage == (19, 6)
    assert "never-log-this" not in str(error.value)


def test_batch_cannot_expand_the_tool_set():
    first, second = calls(2)
    second.update(name="tree", arguments="{}")
    with pytest.raises(ProviderError):
        batch(first, second)
    assert batch(first, second, tools=[TOOL, TOOL | {"name": "tree"}]).actions[1].name == "tree"


def test_official_transport_uses_same_parallel_flag_for_count_and_generate(monkeypatch):
    async def scenario():
        request = Request("Inspect code.", "Read files", [TOOL], parallel=True)
        replies = [COUNT, response(*calls(2), parallel_tool_calls=True)]
        async with offline(monkeypatch, replies) as (model, sent):
            await model.count(request)
            result = await model.generate(request, 64)
            assert len(result.actions) == 2
            assert all(body["parallel_tool_calls"] is True for _, body in sent)

    asyncio.run(scenario())


def reads(n):
    return tuple(Action(str(i), "read_file", {"path": str(i)}) for i in range(n))


def test_concurrency_bound_results_keep_original_order():
    async def scenario():
        active = peak = 0
        completed = []
        released = asyncio.Event()

        async def invoke(action):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            if action.id == "0":
                await released.wait()
            else:
                await asyncio.sleep(0)
                released.set()
            active -= 1
            completed.append(action.id)
            return action.id != "1", action.id

        result = await asyncio.wait_for(run_reads(reads(5), invoke, 2), timeout=2)
        assert peak == 2 and completed[0] == "1"
        assert result == [(i != 1, str(i)) for i in range(5)]

    asyncio.run(scenario())


def test_failure_cancels_active_and_queued_siblings():
    async def scenario():
        started = []
        waiting = asyncio.Event()
        cleanup = asyncio.Event()

        async def invoke(action):
            started.append(action.id)
            if action.id == "1":
                await waiting.wait()
                raise ExceptionGroup("private", [ValueError("redact-me")])
            waiting.set()
            try:
                await asyncio.Future()
            finally:
                cleanup.set()

        with pytest.raises(ValueError, match="并发读取未完成") as error:
            await asyncio.wait_for(run_reads(reads(4), invoke, 2), timeout=2)
        assert "redact-me" not in str(error.value)
        assert cleanup.is_set() and started == ["0", "1"]

    asyncio.run(scenario())


def test_unauthorized_or_oversized_batch_never_starts():
    async def invoke(_):
        pytest.fail("must reject before first read")

    with pytest.raises(ValueError):
        asyncio.run(run_reads((*reads(1), Action("write", "replace", {})), invoke))
    with pytest.raises(ValueError):
        asyncio.run(run_reads(reads(7), invoke))
    with pytest.raises(ValueError):
        asyncio.run(run_reads(reads(2), invoke, 0))


def test_outer_cancel_drains_workers():
    async def scenario():
        active = set()
        ready = asyncio.Event()

        async def invoke(action):
            active.add(action.id)
            if len(active) == 3:
                ready.set()
            try:
                await asyncio.Future()
            finally:
                active.remove(action.id)

        task = asyncio.create_task(run_reads(reads(6), invoke))
        await asyncio.wait_for(ready.wait(), timeout=2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not active

    asyncio.run(scenario())
