"""One turn may contain several independent reads. Never reorder a mixed batch."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .provider import Action

READ_TOOLS = frozenset({"tree", "read_file", "find_text", "outline", "read_receipt"})
MAX_READS = 6


def validate_reads(actions: tuple[Action, ...]) -> None:
    if not 2 <= len(actions) <= MAX_READS:
        raise ValueError("只读批次须包含 2 到 6 次调用")
    seen = set()
    for action in actions:
        if (
            action.name not in READ_TOOLS
            or not isinstance(action.id, str)
            or not action.id.strip()
            or action.id in seen
        ):
            raise ValueError("只读批次含未授权工具或无效调用编号")
        seen.add(action.id)


async def run_reads(
    actions: tuple[Action, ...],
    invoke: Callable[[Action], Awaitable[tuple[bool, str]]],
    parallelism: int = 3,
) -> list[tuple[bool, str]]:
    """Keep ordinary tool errors as receipts. Abort on cancellation or worker failure."""
    validate_reads(actions)
    if type(parallelism) is not int or not 1 <= parallelism <= MAX_READS:
        raise ValueError("只读并发数须在 1 到 6 之间")
    slots = asyncio.Semaphore(parallelism)
    failed = False

    async def read(action: Action) -> tuple[bool, str]:
        nonlocal failed
        async with slots:
            # Releasing a slot can wake a waiter before gather reports the failure.
            if failed:
                raise asyncio.CancelledError
            try:
                return await invoke(action)
            except BaseException:
                failed = True
                raise

    tasks = [asyncio.create_task(read(action)) for action in actions]
    try:
        # gather returns in submission order, including when later reads finish first.
        return await asyncio.gather(*tasks)
    except BaseException as exc:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if isinstance(exc, Exception) and not isinstance(exc, TimeoutError):
            raise ValueError("并发读取未完成，已取消本批次") from None
        raise
