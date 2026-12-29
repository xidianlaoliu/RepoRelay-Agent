"""Shared run limits and metadata-only observations for a CLI or a team."""

import asyncio
import math
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from uuid import uuid4

from .privacy import require_safe
from .provider import Model, ProviderError, Reply, Request


class Stopped(RuntimeError):
    """No new work is allowed for this run."""


@dataclass(frozen=True)
class Limits:
    seconds: float = 120
    call_timeout: float = 35
    calls: int = 12
    tools: int = 24
    context: int = 48000
    output: int = 2048
    tokens: int | None = None

    def __post_init__(self):
        if not all(math.isfinite(n) and n > 0 for n in (self.seconds, self.call_timeout)):
            raise ValueError("时限必须是有限正数")
        values = [self.calls, self.tools, self.context, self.output]
        if self.tokens is not None:
            values.append(self.tokens)
        if any(type(n) is not int or n <= 0 for n in values):
            raise ValueError("请求、工具、字符和词元预算须为正整数")


@dataclass
class Run:
    limits: Limits = field(default_factory=Limits)
    report: Callable[[dict], None] | None = None
    id: str = field(default_factory=lambda: uuid4().hex)
    started: float = field(default_factory=time.monotonic)
    calls: int = 0
    tools: int = 0
    in_tokens: int = 0
    out_tokens: int = 0
    unknown: int = 0
    counted: int = 0
    _held: int = 0

    def log(self, event: str, **metadata):
        if self.report:
            self.report(
                dict(
                    run=self.id,
                    event=event,
                    elapsed_ms=int((time.monotonic() - self.started) * 1000),
                    **metadata,
                )
            )

    def remaining(self) -> float:
        left = self.started + self.limits.seconds - time.monotonic()
        if left <= 0:
            raise Stopped("time_limit")
        return left

    def use_tool(self, name: str):
        self.use_tools([name])

    def use_tools(self, names: list[str]):
        """Admit a complete batch before dispatching any of its workers."""
        self.remaining()
        if self.tools + len(names) > self.limits.tools:
            raise Stopped("tool_limit")
        first = self.tools + 1
        self.tools += len(names)
        for index, name in enumerate(names, first):
            self.log("tool", name=name, index=index)

    def summary(self):
        return dict(
            run=self.id,
            calls=self.calls,
            tools=self.tools,
            counts=self.counted,
            known_input=self.in_tokens,
            known_output=self.out_tokens,
            unknown_usage=self.unknown,
        )

    async def decide(
        self, model: Model, request: Request, *, check: Callable[[], None] | None = None
    ) -> Reply:
        """Callbacks run in a single event loop. Reserve before awaiting model I/O."""
        if request.size > self.limits.context:
            raise Stopped("context_limit")
        require_safe([request.content, request.instructions, request.tools, request.transcript])
        if self.calls >= self.limits.calls:
            raise Stopped("call_limit")
        if self.unknown and self.limits.tokens is not None:
            raise Stopped("usage_unknown")
        self.remaining()
        self.calls += 1
        number = self.calls
        cap = self.limits.output
        reservation = 0
        if check:
            check()
        if self.limits.tokens is not None:
            self.counted += 1
            async with asyncio.timeout(min(self.remaining(), self.limits.call_timeout)):
                size = await model.count(request)
            if type(size) is not int or size < 0:
                raise Stopped("count_unavailable")
            if check:
                check()
            if self.unknown:
                raise Stopped("usage_unknown")
            available = self.limits.tokens - self.in_tokens - self.out_tokens - self._held - size
            if available < 16:
                raise Stopped("token_limit")
            cap = min(cap, available)
            reservation = size + cap
        duration = min(self.remaining(), self.limits.call_timeout)
        self.log("request", index=number, chars=request.size, output_limit=cap)
        self._held += reservation
        usage = None
        try:
            async with asyncio.timeout(duration):
                reply = await model.generate(request, cap)
                usage = reply.usage
        except ProviderError as exc:
            usage = exc.usage
            raise
        finally:
            self._held -= reservation
            if usage is not None:
                self.in_tokens += usage[0]
                self.out_tokens += usage[1]
            else:
                self.unknown += 1
            self.log("usage", index=number, tokens=usage)
        self.remaining()
        if self.limits.tokens is not None:
            if usage is None:
                raise Stopped("usage_unknown")
            if self.in_tokens + self.out_tokens > self.limits.tokens:
                raise Stopped("token_limit")
        return reply
