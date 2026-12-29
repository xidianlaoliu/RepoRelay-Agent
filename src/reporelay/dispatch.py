"""Bounded DAG execution. Workers own tool permissions and subprocess cleanup."""

import asyncio
import fcntl
import math
import os
import stat
import tempfile
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from graphlib import CycleError, TopologicalSorter
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

StepId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")]


class _Strict(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)


class Step(_Strict):
    id: StepId
    task: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=8000)]
    needs: list[StepId] = Field(default_factory=list, max_length=63)
    role: Literal["research", "edit", "review"] = "research"
    changed_files: list[Annotated[str, StringConstraints(min_length=1, max_length=1024)]] | None = (
        Field(default=None, max_length=64)
    )
    check_command: str | None = Field(default=None, min_length=1, max_length=8000)

    @model_validator(mode="after")
    def validate_step(self):
        if len(set(self.needs)) != len(self.needs):
            raise ValueError("duplicate dependencies")
        if self.role != "edit" and (
            self.changed_files is not None or self.check_command is not None
        ):
            raise ValueError("only edit steps accept verification conditions")
        if self.check_command is not None and (
            not self.check_command.strip() or "\0" in self.check_command
        ):
            raise ValueError("invalid check command")
        if self.changed_files == [] and not self.check_command:
            raise ValueError("a command-only step requires check_command")
        paths = self.changed_files or []
        if len(paths) != len(set(paths)) or any(
            not p.strip()
            or "\0" in p
            or any(not part or part.startswith(".") for part in p.split("/"))
            for p in paths
        ):
            raise ValueError("expected unique canonical workspace paths")
        return self


class Plan(_Strict):
    steps: list[Step] = Field(min_length=1, max_length=64)

    @model_validator(mode="after")
    def validate_graph(self):
        graph = {s.id: s.needs for s in self.steps}
        if len(graph) != len(self.steps):
            raise ValueError("duplicate step id")
        missing = {n for deps in graph.values() for n in deps if n not in graph}
        if missing:
            raise ValueError(f"unknown dependencies: {sorted(missing)}")
        try:
            TopologicalSorter(graph).prepare()
        except CycleError as exc:
            raise ValueError("cyclic plan") from exc
        return self


Digest = Annotated[str, StringConstraints(pattern="^[a-f0-9]{64}$")]


class EditEvidence(_Strict):
    files: dict[str, Digest]
    command_sha256: Digest | None = None


class Outcome(_Strict):
    status: Literal["ok", "failed", "blocked", "uncertain"]
    text: str
    error: str | None = None
    verification: EditEvidence | None = None


class _Snapshot(_Strict):
    version: Literal[1]
    plan: Plan
    results: dict[StepId, Outcome]


def _private(fd: int) -> None:
    info = os.fstat(fd)
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != os.getuid()
        or info.st_mode & 0o077
        or info.st_nlink != 1
    ):
        raise ValueError("checkpoint must be a private regular file owned by this user")


@contextmanager
def _exclusive(path: Path | None) -> Iterator[None]:
    if path is None:
        yield
        return
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock = path.with_name(path.name + ".lock")
    fd = os.open(lock, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        _private(fd)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def _load(path: Path | None, plan: Plan, retry: bool) -> dict[str, Outcome]:
    if path is None:
        return {}
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return {}
    with os.fdopen(fd, "rb") as file:
        _private(fd)
        snapshot = _Snapshot.model_validate_json(file.read())
    results = snapshot.results
    if snapshot.plan != plan or results.keys() - {s.id for s in plan.steps}:
        raise ValueError("checkpoint does not match plan")
    for s in plan.steps:
        result = results.get(s.id)
        if result is None or result.status == "blocked":
            continue
        allowed = {"ok", "uncertain" if s.role == "edit" else "failed"}
        if result.status not in allowed or any(
            n not in results or results[n].status != "ok" for n in s.needs
        ):
            raise ValueError("inconsistent checkpoint")
    return {
        key: r
        for key, r in results.items()
        if r.status != "blocked" and not (retry and r.status == "failed")
    }


def _save(path: Path | None, plan: Plan, results: dict[str, Outcome]) -> None:
    if path is None:
        return
    data = _Snapshot(version=1, plan=plan, results=results).model_dump_json()
    fd, temp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temp, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        Path(temp).unlink(missing_ok=True)


Worker = Callable[[Step, dict[str, str]], Awaitable[str | tuple[str, EditEvidence]]]


async def run_plan(
    plan: Plan,
    worker: Worker,
    *,
    parallel: int = 3,
    timeout: float = 180,  # noqa: ASYNC109 - public per-step timeout
    checkpoint: Path | None = None,
    retry_failed: bool = False,
    check_restored: Callable[[Plan, dict[str, Outcome]], None] | None = None,
) -> dict[str, Outcome]:
    """Execute ready readers in batches and writers alone. Cancellation propagates."""
    if type(parallel) is not int or parallel < 1:
        raise ValueError("parallel must be a positive integer")
    if type(timeout) not in (int, float) or not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("timeout must be finite and positive")
    # Frozen models may still contain mutable lists. Take a validated private copy.
    plan = Plan.model_validate(plan.model_dump())
    if checkpoint is not None:
        checkpoint = checkpoint.absolute()  # noqa: ASYNC240 - capture cwd before workers start

    async def execute(step: Step) -> None:
        args = {n: results[n].text for n in step.needs}
        if step.role == "edit":
            results[step.id] = Outcome(status="uncertain", text="写入结果未确认，请人工核查。")
            _save(checkpoint, plan, results)
        try:
            async with asyncio.timeout(timeout) as timer:
                value = await worker(step.model_copy(deep=True), args)
            if timer.expired():
                raise TimeoutError
            text, proof = (value, None) if isinstance(value, str) else value
            outcome = Outcome(status="ok", text=text, verification=proof)
        except Exception as exc:
            writing = step.role == "edit"
            outcome = Outcome(
                status="uncertain" if writing else "failed",
                text="写入结果未确认，请人工核查。" if writing else "任务执行失败。",
                error=f"{type(exc).__name__}: {exc}"[:2000],
            )
        results[step.id] = outcome
        _save(checkpoint, plan, results)

    with _exclusive(checkpoint):
        results = _load(checkpoint, plan, retry_failed)
        if results and check_restored:
            check_restored(plan, results)
        while len(results) < len(plan.steps):
            batch = []
            for s in plan.steps:
                if s.id in results or not all(n in results for n in s.needs):
                    continue
                bad = [n for n in s.needs if results[n].status != "ok"]
                if bad:
                    results[s.id] = Outcome(status="blocked", text="依赖未成功：" + ", ".join(bad))
                elif s.role == "edit":
                    if not batch:
                        batch.append(s)
                    break
                else:
                    batch.append(s)
                    if len(batch) >= parallel:
                        break
            if batch:
                async with asyncio.TaskGroup() as group:
                    tasks = [group.create_task(execute(s)) for s in batch]
                for task in tasks:
                    task.result()  # propagate self-cancellation too
        # A later review or another process may have changed a previously checked file.
        # Validate in execution order, before converting to declaration order for output.
        if check_restored and all(row.status == "ok" for row in results.values()):
            check_restored(plan, results)
        _save(checkpoint, plan, results)
        return {s.id: results[s.id] for s in plan.steps}
