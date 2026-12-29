"""Approved POSIX shell commands. This is not a sandbox."""

import asyncio
import math
import os
import signal
from contextlib import suppress
from pathlib import Path

OUTPUT_LIMIT = 2 * 1024 * 1024


async def run_shell(root: Path, command: str, seconds: float) -> str:
    if not command.strip() or "\0" in command:
        raise ValueError("命令为空或包含 NUL")
    if not math.isfinite(seconds) or seconds <= 0:
        raise ValueError("超时必须是有限正数")
    process = await asyncio.create_subprocess_exec(
        "/bin/sh",
        "-c",
        command,
        cwd=root,
        start_new_session=True,
        env={"PATH": os.defpath, "LANG": "C", "PYTHONUTF8": "1"},
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    assert process.stdout is not None
    output = bytearray()
    try:
        async with asyncio.timeout(seconds):
            while chunk := await process.stdout.read(16384):
                if len(output) <= OUTPUT_LIMIT:
                    output.extend(chunk[: OUTPUT_LIMIT + 1 - len(output)])
            status = await process.wait()
    except (TimeoutError, asyncio.CancelledError) as exc:
        with suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
        # Drain buffered bytes to let asyncio finish closing the pipe.
        with suppress(TimeoutError):
            async with asyncio.timeout(1):
                while await process.stdout.read(16384):
                    pass
                await process.wait()
        if isinstance(exc, TimeoutError):
            raise TimeoutError(f"命令运行超过 {seconds:g} 秒，已请求终止进程组") from exc
        raise
    suffix = "\n[输出已截断，超过 2 MiB 的部分已丢弃]" if len(output) > OUTPUT_LIMIT else ""
    return f"exit={status}\n" + output[:OUTPUT_LIMIT].decode("utf-8", "replace") + suffix
