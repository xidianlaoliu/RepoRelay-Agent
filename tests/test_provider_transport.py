"""Exercise the official SDK's HTTP and SSE parsing entirely in memory."""

import asyncio
import json
import os
from contextlib import asynccontextmanager

import httpx
import pytest

from reporelay.limits import Limits, Run, Stopped
from reporelay.provider import Action, OpenAIModel, ProviderError, Reply, Request

TOOL = {"type": "function", "name": "read_file", "parameters": {"type": "object"}, "strict": False}
REQUEST = Request("Read only.", "Read example.py", [TOOL])
USAGE = dict(
    input_tokens=19,
    output_tokens=6,
    total_tokens=25,
    input_tokens_details={"cached_tokens": 0},
    output_tokens_details={"reasoning_tokens": 0},
)
COUNT = {"object": "response.input_tokens", "input_tokens": 19}


@asynccontextmanager
async def offline(monkeypatch, replies, *, stream=False):
    # Replace the mapping before importing the SDK. Never inspect or copy credentials.
    monkeypatch.setattr(os, "environ", {})
    from openai import AsyncOpenAI

    sent = []
    queue = iter(replies)

    def handle(request):
        if request.url.host != "offline.invalid" or request.method != "POST":
            pytest.fail("unexpected destination")
        sent.append((request.url.path, json.loads(request.content)))
        result = next(queue, None)
        if result is None:
            pytest.fail("unexpected request")
        return result if isinstance(result, httpx.Response) else httpx.Response(200, json=result)

    http = httpx.AsyncClient(transport=httpx.MockTransport(handle), trust_env=False)
    client = AsyncOpenAI(
        api_key="offline-placeholder",
        base_url="https://offline.invalid/v1",
        max_retries=0,
        http_client=http,
    )
    model = OpenAIModel("offline-test", client=client, stream=stream)
    try:
        yield model, sent
    finally:
        await model.close()
    assert http.is_closed
    assert len(sent) == len(replies)


def message(text="完成"):
    return dict(
        id="msg_one",
        type="message",
        role="assistant",
        status="completed",
        content=[dict(type="output_text", text=text, annotations=[], logprobs=[])],
    )


def call(raw='{"path":"example.py"}'):
    return dict(
        type="function_call",
        id="fc_one",
        call_id="call_read",
        name="read_file",
        arguments=raw,
        status="completed",
    )


def response(*items, **updates):
    return (
        dict(
            id="resp_offline",
            object="response",
            created_at=1700000000,
            model="offline-test",
            status="completed",
            output=list(items),
            usage=USAGE,
            error=None,
            incomplete_details=None,
            instructions=None,
            metadata={},
            parallel_tool_calls=False,
            temperature=1.0,
            top_p=1.0,
            tool_choice="auto",
            tools=[TOOL],
            store=False,
        )
        | updates
    )


def events(item, *, cut=False):
    frames = []

    def emit(kind, **fields):
        payload = dict(type=kind, sequence_number=len(frames), **fields)
        frames.append(f"event: {kind}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n")

    emit("response.created", response=response(status="in_progress", usage=None))
    index = {"output_index": 0, "item_id": item["id"]}
    initial = item | {"status": "in_progress"}
    if item["type"] == "message":
        initial["content"] = []
        emit("response.output_item.added", output_index=0, item=initial)
        part = item["content"][0]
        emit("response.content_part.added", **index, content_index=0, part=part | {"text": ""})
        for c in part["text"]:
            emit("response.output_text.delta", **index, content_index=0, delta=c, logprobs=[])
        emit("response.output_text.done", **index, content_index=0, text=part["text"], logprobs=[])
        emit("response.content_part.done", **index, content_index=0, part=part)
    else:
        initial["arguments"] = ""
        emit("response.output_item.added", output_index=0, item=initial)
        raw = item["arguments"]
        for delta in (raw[:5], raw[5:]):
            emit("response.function_call_arguments.delta", **index, delta=delta)
        emit("response.function_call_arguments.done", **index, arguments=raw, name=item["name"])
    emit("response.output_item.done", output_index=0, item=item)
    if not cut:
        emit("response.completed", response=response(item))
    return httpx.Response(
        200, headers={"content-type": "text/event-stream"}, content="".join(frames)
    )


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize(
    ("item", "expected"),
    [
        (message(), Reply("完成", usage=(19, 6))),
        (
            call(),
            Reply(action=Action("call_read", "read_file", {"path": "example.py"}), usage=(19, 6)),
        ),
    ],
)
def test_real_sdk(monkeypatch, stream, item, expected):
    async def scenario():
        result = events(item) if stream else response(item)
        async with offline(monkeypatch, [COUNT, result], stream=stream) as (model, sent):
            req = Request("inspect", "example.py", [TOOL], force=item["type"] == "function_call")
            assert await model.count(req) == 19
            assert await model.generate(req, 64) == expected
            (count_path, count), (path, body) = sent
            assert (count_path, path) == ("/v1/responses/input_tokens", "/v1/responses")
            assert body.pop("max_output_tokens") == 64
            assert body.pop("store") is False
            assert body.pop("stream", False) is stream
            assert count == body
            assert body["tool_choice"] == ("required" if req.force else "auto")
            assert body["parallel_tool_calls"] is False
            assert body["truncation"] == "disabled"
            assert body["input"] == [
                {"role": "user", "content": [{"type": "input_text", "text": "example.py"}]}
            ]

    asyncio.run(scenario())


@pytest.mark.parametrize("status", [400, 401, 429, 500])
@pytest.mark.parametrize("count", [False, True])
def test_error_no_retry_or_body_leak(monkeypatch, status, count):
    async def scenario():
        error = httpx.Response(
            status, json={"error": {"message": "internal-fixture-message", "type": "test"}}
        )
        async with offline(monkeypatch, [error]) as (model, _):
            with pytest.raises(ProviderError) as exc:
                if count:
                    await model.count(REQUEST)
                else:
                    await model.generate(REQUEST, 64)
            assert "internal-fixture-message" not in str(exc.value)
            if not count:
                assert str(status) in str(exc.value)
            assert exc.value.usage is None

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "payload",
    [
        response(call(), status="incomplete", incomplete_details={"reason": "max_output_tokens"}),
        response(call(), status="failed", error={"code": "server_error", "message": "simulated"}),
        response(call(), call()),
        response(call() | {"status": "incomplete"}),
        response(message() | {"status": "incomplete"}),
        response(call(), error={"code": "server_error", "message": "simulated"}),
        response(call('{"nested":[1e999]}')),
        response(call('{"path":"a","path":"b"}')),
        response(call('{"nested":{"x":1,"x":2}}')),
        response(call('{"path":NaN}')),
        response(call('{"path":')),
        response(call("[]")),
        response(message(" ")),
    ],
)
def test_no_invalid_action(monkeypatch, payload):
    async def scenario():
        async with offline(monkeypatch, [payload]) as (model, _):
            with pytest.raises(ProviderError) as exc:
                await model.generate(REQUEST, 64)
            assert exc.value.usage == (19, 6)

    asyncio.run(scenario())


def test_stream_cut_after_complete_arguments(monkeypatch):
    async def scenario():
        async with offline(monkeypatch, [events(call(), cut=True)], stream=True) as (model, _):
            with pytest.raises(ProviderError):
                await model.generate(REQUEST, 64)

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "usage", [None, USAGE | {"total_tokens": 26}, USAGE | {"input_tokens": -1, "total_tokens": 5}]
)
def test_unknown_usage_blocks_budgeted_action_and_retry(monkeypatch, usage):
    async def scenario():
        run = Run(Limits(tokens=60))
        async with offline(monkeypatch, [COUNT, response(call(), usage=usage)]) as (model, sent):
            for _ in range(2):
                with pytest.raises(Stopped, match="usage_unknown"):
                    await run.decide(model, REQUEST)
            assert sent[-1][1]["max_output_tokens"] == 41
            assert run.unknown == 1
            assert run.in_tokens == run.out_tokens == 0

    asyncio.run(scenario())


@pytest.mark.parametrize(("size", "reason"), [(-1, "count_unavailable"), (45, "token_limit")])
def test_no_generation_when_count_invalid_or_budget_too_small(monkeypatch, size, reason):
    async def scenario():
        run = Run(Limits(tokens=60))
        async with offline(monkeypatch, [COUNT | {"input_tokens": size}]) as (model, sent):
            with pytest.raises(Stopped, match=reason):
                await run.decide(model, REQUEST)
            assert [path for path, _ in sent] == ["/v1/responses/input_tokens"]
            assert run.unknown == 0

    asyncio.run(scenario())


def test_missing_usage_is_not_recorded_as_free(monkeypatch):
    async def scenario():
        run = Run()
        body = response(message())
        del body["usage"]
        async with offline(monkeypatch, [body]) as (model, _):
            reply = await run.decide(model, REQUEST)
            assert reply == Reply("完成", usage=None)
            assert run.unknown == 1

    asyncio.run(scenario())


def test_count_and_generation_use_identical_multimodal_inputs(monkeypatch):
    async def scenario():
        image = "data:image/png;base64,b2ZmbGluZQ=="
        req = Request("inspect", "describe", [], image=image)
        async with offline(monkeypatch, [COUNT, response(message())]) as (model, sent):
            assert await model.count(req) == 19
            await model.generate(req, 64)
            assert sent[0][1]["input"] == sent[1][1]["input"]
            assert sent[0][1]["input"][0]["content"][1] == dict(
                type="input_image", image_url=image, detail="auto"
            )

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "reported",
    [
        USAGE | {"output_tokens": 999, "total_tokens": 1018},
        USAGE | {"output_tokens_details": {"reasoning_tokens": 999}},
        USAGE | {"input_tokens_details": {"cached_tokens": 999}},
    ],
)
def test_contradictory_usage_cannot_authorize_a_tool(monkeypatch, reported):
    async def scenario():
        async with offline(monkeypatch, [response(call(), usage=reported)]) as (model, _):
            with pytest.raises(ProviderError) as exc:
                await model.generate(REQUEST, 64)
            assert exc.value.usage is None

    asyncio.run(scenario())
