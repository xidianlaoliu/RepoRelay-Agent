"""The sole model transport; model outputs have no direct access to the filesystem."""

import asyncio
import json
import os
from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from typing import Any, Protocol

from . import credentials
from .parallel import MAX_READS, validate_reads
from .privacy import encode, require_safe


@dataclass(frozen=True)
class Request:
    instructions: str
    content: str
    tools: list[dict]
    force: bool = False
    image: str | None = None
    transcript: tuple[dict, ...] = ()
    parallel: bool = False

    def __post_init__(self):
        if self.parallel and self.force:
            raise ValueError("强制结构化输出只允许单个动作")

    @property
    def size(self) -> int:
        return len(self.content) + (len(encode(self.transcript)) if self.transcript else 0)

    def parameters(self, model: str) -> dict[str, Any]:
        body: list[dict] = [{"type": "input_text", "text": self.content}]
        if self.image:
            body.append({"type": "input_image", "image_url": self.image, "detail": "auto"})
        return dict(
            model=model,
            instructions=self.instructions,
            input=[{"role": "user", "content": body}, *self.transcript],
            tools=self.tools,
            parallel_tool_calls=self.parallel,
            tool_choice="required" if self.force else "auto",
            truncation="disabled",
        )


@dataclass(frozen=True)
class Action:
    id: str
    name: str
    arguments: dict


@dataclass(frozen=True)
class Reply:
    text: str = ""
    action: Action | None = None
    usage: tuple[int, int] | None = None
    actions: tuple[Action, ...] = ()


class Model(Protocol):
    async def count(self, request: Request) -> int: ...
    async def generate(self, request: Request, cap: int) -> Reply: ...


class ProviderError(RuntimeError):
    def __init__(self, message: str, usage: tuple[int, int] | None = None):
        super().__init__(message)
        self.usage = usage


def arguments(raw: str) -> dict:
    def no_duplicates(pairs):
        obj = dict(pairs)
        if len(pairs) != len(obj):
            raise ValueError("工具参数存在重复键")
        return obj

    def bad_constant(_: str):
        raise ValueError("参数必须是合法 JSON")

    data = json.loads(raw, object_pairs_hook=no_duplicates, parse_constant=bad_constant)
    if not isinstance(data, dict):
        raise ValueError("参数必须为对象")
    json.dumps(data, allow_nan=False)
    return data


def parse(
    response,
    cap: int | None = None,
    *,
    parallel: bool = False,
    tools: list[dict] | None = None,
) -> Reply:
    u = response.usage
    usage = None
    if (
        u
        and all(type(x) is int and x >= 0 for x in (u.input_tokens, u.output_tokens))
        and (u.input_tokens + u.output_tokens == u.total_tokens)
    ):
        usage = (u.input_tokens, u.output_tokens)
        for count, detail, field in [
            (u.input_tokens, u.input_tokens_details, "cached_tokens"),
            (u.output_tokens, u.output_tokens_details, "reasoning_tokens"),
        ]:
            partial = getattr(detail, field, None)
            if partial is not None and (type(partial) is not int or not 0 <= partial <= count):
                raise ProviderError("服务返回的细分词元数与用量不符")
        if cap is not None and u.output_tokens > cap:
            raise ProviderError("服务返回用量超出输出上限")
    if (
        response.status != "completed"
        or response.error is not None
        or response.incomplete_details is not None
        or any(getattr(it, "status", None) not in (None, "completed") for it in response.output)
    ):
        raise ProviderError("响应未完成，不执行其中的动作", usage)
    calls = [it for it in response.output if it.type == "function_call"]
    try:
        if any(it.type not in {"reasoning", "function_call", "message"} for it in response.output):
            raise ValueError
        if len(calls) > (MAX_READS if parallel else 1):
            raise ValueError
        actions = []
        for item in calls:
            if (
                not isinstance(item.call_id, str)
                or not item.call_id.strip()
                or not isinstance(item.name, str)
                or not item.name.strip()
                or not isinstance(item.arguments, str)
                or len(item.arguments) > 150000
            ):
                raise ValueError
            action = Action(item.call_id, item.name, arguments(item.arguments))
            require_safe([action.id, action.name, action.arguments])
            actions.append(action)
        text = response.output_text
        require_safe(text)
        if not actions and not text.strip():
            raise ValueError
        if len(actions) > 1:
            batch = tuple(actions)
            validate_reads(batch)
            offered = {t.get("name") for t in tools or [] if t.get("type") == "function"}
            if any(action.name not in offered for action in batch):
                raise ValueError
            return Reply(text, usage=usage, actions=batch)
        return Reply(text, actions[0] if actions else None, usage)
    except (TypeError, AttributeError, ValueError, RecursionError):
        raise ProviderError("模型输出不完整、格式不合法或可能包含敏感信息", usage) from None


class OpenAIModel:
    def __init__(self, name: str | None = None, *, client=None, stream: bool = False):
        self.name = name or os.getenv("OPENAI_MODEL") or credentials.DEFAULT_MODEL
        if client is None:
            from openai import AsyncOpenAI

            if os.getenv("OPENAI_LOG") or os.getenv("OPENAI_CUSTOM_HEADERS"):
                raise ValueError("请关闭请求调试日志及自定义请求头")
            _, api_key = credentials.load()
            if not api_key:
                raise ValueError("尚未配置，请运行 reporelay auth set")
            # A third party endpoint cannot silently receive the operator's OpenAI key.
            if (
                os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
                != "https://api.openai.com/v1"
            ):
                raise ValueError("默认凭据仅能用于 OpenAI 官方地址")
            client = AsyncOpenAI(
                base_url="https://api.openai.com/v1",
                api_key=api_key.get_secret_value(),
                max_retries=0,
            )
        self.client = client
        self.stream = stream
        # A fresh preview scope per generation. None signals a tool without exposing arguments.
        self.display: Callable[[], AbstractContextManager[Callable[[str | None], None]]] | None = (
            None
        )

    async def count(self, request: Request) -> int:
        try:
            return (
                await self.client.responses.input_tokens.count(**request.parameters(self.name))
            ).input_tokens
        except Exception:
            raise ProviderError("输入计数服务不可用，已暂停") from None

    async def generate(self, request: Request, cap: int) -> Reply:
        try:
            params = request.parameters(self.name)
            if self.stream:
                with (
                    self.display() if self.display and not request.force else nullcontext() as show
                ):
                    async with self.client.responses.stream(
                        **params, store=False, max_output_tokens=cap
                    ) as events:
                        async for event in events:
                            if show and event.type == "response.output_text.delta":
                                show(event.delta)
                            elif show and event.type == "response.function_call_arguments.delta":
                                show(None)
                        response = await events.get_final_response()
            else:
                response = await self.client.responses.create(
                    **params, store=False, max_output_tokens=cap
                )
            return parse(response, cap, parallel=request.parallel, tools=request.tools)
        except (ProviderError, TimeoutError, asyncio.CancelledError):
            raise
        except Exception as exc:
            status = getattr(exc, "status_code", None)
            raise ProviderError(
                f"模型请求失败（{status if type(status) is int else '连接或协议异常'}）"
            ) from None

    async def close(self):
        await self.client.close()
