import asyncio
import os
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event

import pytest

from reporelay.jobs import Jobs


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(os, "environ", {})


def test_enqueue_idempotence(tmp_path):
    db = tmp_path / "state.db"
    a, b = Jobs(db), Jobs(db)
    barrier = Barrier(2)

    def submit(queue):
        barrier.wait(timeout=3)
        return queue.enqueue("read test", request_id="one")

    with ThreadPoolExecutor(max_workers=2) as pool:
        left, right = pool.map(submit, [a, b])
    assert left == right
    with pytest.raises(ValueError):
        a.enqueue("different", request_id="one")
    [metadata] = b.list()
    assert metadata["status"] == "queued"
    assert not {"question", "result", "owner", "request_id"}.intersection(metadata)
    a.cancel(left)
    b.cancel(left)
    assert b.get(left)["status"] == "cancelled"
    with pytest.raises(ValueError):
        b.cancel("missing")
    with pytest.raises(ValueError):
        b.get("missing")


def test_concurrent_claim_and_fifo(tmp_path):
    db = tmp_path / "queue.db"
    a, b = Jobs(db), Jobs(db)
    job = a.enqueue("first")
    calls = []

    async def worker(question):
        calls.append(question)
        await asyncio.sleep(0.02)
        return "observed"

    async def scenario():
        results = await asyncio.gather(a.work_one(worker), b.work_one(worker))
        assert results.count(None) == 1
        assert calls == ["first"]
        b.cancel(job)
        assert a.get(job)["status"] == "succeeded"
        assert a.get(job)["result"] == "observed"
        assert "owner" not in a.get(job)
        first = a.enqueue("second")
        a.enqueue("third")
        assert (await b.work_one(worker))["id"] == first

    asyncio.run(scenario())


def test_heartbeat_and_remote_cancel(tmp_path, monkeypatch):
    db = tmp_path / "queue.db"
    a, b = Jobs(db), Jobs(db)
    job = a.enqueue("audit")
    started = asyncio.Event()
    renewed = Event()
    update = a._update

    def watch(*args, **kwargs):
        result = update(*args, **kwargs)
        if kwargs.get("lease") and result:
            renewed.set()
        return result

    monkeypatch.setattr(a, "_update", watch)
    closed = asyncio.Event()

    async def worker(question):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            closed.set()

    async def scenario():
        task = asyncio.create_task(a.work_one(worker, lease=0.6))
        await started.wait()
        initial = b.get(job)["lease_until"]
        assert await asyncio.to_thread(renewed.wait, 2)
        assert b.get(job)["lease_until"] > initial
        assert await b.work_one(worker, lease=0.6) is None
        b.cancel(job)
        assert (await task)["status"] == "cancelled"
        assert closed.is_set()
        assert await b.work_one(worker) is None

    asyncio.run(asyncio.wait_for(scenario(), 3))


def test_expired_owner_cannot_overwrite(tmp_path):
    db = tmp_path / "queue.db"
    now = 100

    def clock():
        return now

    a, b = Jobs(db, clock=clock), Jobs(db, clock=clock)
    job = a.enqueue("review")
    started = asyncio.Event()
    release = asyncio.Event()

    async def slow(question):
        started.set()
        await release.wait()
        return "stale"

    async def fresh(question):
        return "fresh"

    async def scenario():
        nonlocal now
        old = asyncio.create_task(a.work_one(slow, lease=30))
        await started.wait()
        now = 130
        assert b.get(job)["status"] == "expired"
        result = await b.work_one(fresh)
        assert result["attempts"] == 2 and result["result"] == "fresh"
        release.set()
        assert await old == result == a.get(job)

    asyncio.run(asyncio.wait_for(scenario(), 3))


def test_interrupted_worker_recovers_only_after_expiry(tmp_path):
    now = 1
    queue = Jobs(tmp_path / "queue.db", clock=lambda: now)
    job = queue.enqueue("review")
    started = asyncio.Event()
    closed = asyncio.Event()

    async def worker(question):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            closed.set()

    async def fresh(question):
        return "ok"

    async def scenario():
        nonlocal now
        task = asyncio.create_task(queue.work_one(worker, lease=5))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert closed.is_set()
        assert await queue.work_one(fresh) is None
        now = 6
        assert (await queue.work_one(fresh))["id"] == job
        assert queue.get(job)["attempts"] == 2

    asyncio.run(asyncio.wait_for(scenario(), 3))


@pytest.mark.parametrize("mode", ["exception", "sensitive", "empty"])
def test_failure_does_not_retry_or_store_raw_details(tmp_path, mode):
    db = tmp_path / "queue.db"
    queue = Jobs(db)
    secret = "password=fake-marker-value"
    with pytest.raises(ValueError):
        queue.enqueue(secret)
    with pytest.raises(ValueError):
        queue.enqueue("audit", request_id=secret)
    job = queue.enqueue("audit")

    async def fail(question):
        if mode == "exception":
            raise RuntimeError("raw-exception-marker")
        return secret if mode == "sensitive" else " "

    result = asyncio.run(queue.work_one(fail))
    assert result["status"] == "failed" and result["error"]
    assert result["result"] is None
    assert asyncio.run(queue.work_one(fail)) is None
    assert queue.get(job)["attempts"] == 1
    assert b"raw-exception-marker" not in db.read_bytes()
    assert b"fake-marker-value" not in db.read_bytes()


@pytest.mark.parametrize("lease", [0, -4, True, float("inf"), float("nan")])
def test_invalid_lease(tmp_path, lease):
    queue = Jobs(tmp_path / "queue.db")
    with pytest.raises(ValueError):
        asyncio.run(queue.work_one(None, lease=lease))


def test_stale_worker_finishes_during_replacement_lease(tmp_path):
    now = 1
    queue = Jobs(tmp_path / "queue.db", clock=lambda: now)
    job = queue.enqueue("work")
    original_started, replacement_started = asyncio.Event(), asyncio.Event()
    finish = asyncio.Event()

    async def original(question):
        original_started.set()
        await replacement_started.wait()
        return "old"

    async def replacement(question):
        replacement_started.set()
        await finish.wait()
        return "new"

    async def scenario():
        nonlocal now
        old = asyncio.create_task(queue.work_one(original))
        await original_started.wait()
        now = 32
        new = asyncio.create_task(queue.work_one(replacement))
        state = await old
        assert state["status"] == "running" and state["attempts"] == 2
        assert queue.get(job)["result"] is None
        finish.set()
        assert (await new)["result"] == "new"

    asyncio.run(asyncio.wait_for(scenario(), 3))
