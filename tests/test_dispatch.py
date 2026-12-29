import asyncio
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from reporelay.dispatch import Plan, Step, run_plan


def step(name, *deps, role="research"):
    return Step(id=name, task=name, needs=list(deps), role=role)


@pytest.mark.parametrize(
    "steps",
    [
        [],
        [step("a"), step("a")],
        [step("a", "b")],
        [step("a", "b"), step("b", "a")],
        [step("a", "a")],
        [step(str(i)) for i in range(65)],
    ],
)
def test_bad_graph(steps):
    with pytest.raises(ValidationError):
        Plan(steps=steps)


@pytest.mark.parametrize(
    "patch",
    [
        {"id": "../x"},
        {"id": "x\n"},
        {"id": "a" * 65},
        {"task": " "},
        {"task": "x" * 8001},
        {"role": "shell"},
        {"needs": ["a", "a"]},
        {"task": 123},
        {"extra": True},
    ],
)
def test_bad_step(patch):
    with pytest.raises(ValidationError):
        Step.model_validate({"id": "x", "task": "test", **patch})


def test_batch(tmp_path):
    live = set()
    peak = 0
    plan = Plan(
        steps=[
            step("z", "e"),
            step("a"),
            step("b", role="review"),
            step("c"),
            step("e", "a", role="edit"),
            step("d", role="edit"),
        ]
    )

    async def work(s, deps):
        nonlocal peak
        live.add(s.id)
        peak = max(peak, len(live))
        await asyncio.sleep(0.001)
        if s.role == "edit":
            assert live == {s.id}
        assert deps == {n: n.upper() for n in s.needs}
        live.remove(s.id)
        return s.id.upper()

    results = asyncio.run(run_plan(plan, work, parallel=2, checkpoint=tmp_path / "run"))
    assert list(results) == [s.id for s in plan.steps]
    assert all(r.status == "ok" for r in results.values())
    assert peak == 2


def test_retry(tmp_path):
    path = tmp_path / "run"
    plan = Plan(steps=[step("c", "b"), step("b", "a"), step("a"), step("free")])
    calls = []

    async def work(s, deps):
        calls.append(s.id)
        if s.id == "a" and calls.count("a") == 1:
            raise RuntimeError("offline")
        return s.id

    first = asyncio.run(run_plan(plan, work, checkpoint=path))
    assert [o.status for o in first.values()] == ["blocked", "blocked", "failed", "ok"]
    assert asyncio.run(run_plan(plan, work, checkpoint=path)) == first
    assert all(
        o.status == "ok"
        for o in asyncio.run(run_plan(plan, work, checkpoint=path, retry_failed=True)).values()
    )
    assert calls == ["a", "free", "a", "b", "c"]
    with pytest.raises(ValueError, match="match"):
        asyncio.run(run_plan(Plan(steps=[step("other")]), work, checkpoint=path))


def test_interrupt(tmp_path):
    path = tmp_path / "private" / "run"
    target = tmp_path / "log"
    plan = Plan(steps=[step("e", role="edit"), step("dependent", "e"), step("independent")])
    started = asyncio.Event()
    done = []

    async def work(s, deps):
        if s.id == "e":
            with target.open("a") as file:
                file.write("effect")
            started.set()
            try:
                await asyncio.sleep(10)
            finally:
                done.append(s.id)
        return "ok"

    async def scenario():
        job = asyncio.create_task(run_plan(plan, work, checkpoint=path))
        await asyncio.wait_for(started.wait(), 1)
        assert json.loads(path.read_text())["results"]["e"]["status"] == "uncertain"
        with pytest.raises(BlockingIOError):
            await run_plan(plan, work, checkpoint=path)
        job.cancel()
        with pytest.raises(asyncio.CancelledError):
            await job
        assert done == ["e"]
        result = await run_plan(plan, work, checkpoint=path, retry_failed=True)
        assert [o.status for o in result.values()] == ["uncertain", "blocked", "ok"]

    asyncio.run(scenario())
    assert target.read_text() == "effect"
    assert path.stat().st_mode & 0o777 == 0o600


def test_timeout():
    closed = []

    async def work(s, deps):
        try:
            await asyncio.sleep(5)
        finally:
            closed.append(s.id)

    result = asyncio.run(
        run_plan(Plan(steps=[step("a"), step("b", role="edit")]), work, timeout=0.01)
    )
    assert [o.status for o in result.values()] == ["failed", "uncertain"]
    assert all("TimeoutError" in o.error for o in result.values())
    assert closed == ["a", "b"]


def test_reject_tainted_checkpoint(tmp_path: Path):
    async def work(s, deps):
        pytest.fail("must not run")

    path = tmp_path / "state"
    real = tmp_path / "other"
    real.write_text("{}")
    path.symlink_to(real)
    plan = Plan(steps=[step("a")])
    with pytest.raises(OSError):
        asyncio.run(run_plan(plan, work, checkpoint=path))
    real.chmod(0o644)
    with pytest.raises(ValueError, match="private"):
        asyncio.run(run_plan(plan, work, checkpoint=real))
    real.chmod(0o600)
    with pytest.raises(ValidationError):
        asyncio.run(run_plan(plan, work, checkpoint=real))
