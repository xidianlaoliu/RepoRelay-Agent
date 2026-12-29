"""Use real, ephemeral loopback sockets. No user credentials or external network."""

import asyncio
import os
import socket
from contextlib import asynccontextmanager
from unittest.mock import Mock

import httpx
import pytest
import uvicorn

from reporelay import mcp_http, mcp_io
from reporelay.briefing import export
from reporelay.project import Project

TOKEN = "a5" * 32
HEADERS = {"Authorization": "Bearer " + TOKEN}


@pytest.fixture(autouse=True)
def credentials(monkeypatch):
    monkeypatch.setattr(
        os,
        "environ",
        {
            "REPORELAY_MCP_TOKEN": TOKEN,
            "OPENAI_API_KEY": "offline-placeholder",
            "HTTP_PROXY": "http://127.0.0.1:1",
            "ALL_PROXY": "http://127.0.0.1:1",
        },
    )


@asynccontextmanager
async def local_service(monkeypatch, reader):
    # Hold the bound socket from allocation to shutdown. This avoids a race with
    # unrelated processes between choosing a free port and starting Uvicorn.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as bound:
        bound.bind(("127.0.0.1", 0))
        port = bound.getsockname()[1]
        start = Mock()
        monkeypatch.setattr(mcp_http.uvicorn, "run", start)
        mcp_io.serve_http(reader, port)
        options = start.call_args.kwargs
        assert options["host"] == "127.0.0.1" and options["port"] == port
        assert not options["proxy_headers"] and not options["access_log"]
        server = uvicorn.Server(uvicorn.Config(*start.call_args.args, log_config=None, **options))
        task = asyncio.create_task(server.serve(sockets=[bound]))
        try:
            async with asyncio.timeout(3):
                while not server.started:
                    if task.done():
                        await task
                        pytest.fail("server stopped before startup")
                    await asyncio.sleep(0.005)
            yield f"http://127.0.0.1:{port}/mcp"
        finally:
            server.should_exit = True
            await asyncio.wait_for(task, timeout=4)


def test_round_trip(monkeypatch):
    count = 0

    def reader():
        nonlocal count
        count += 1
        if count == 3:
            raise ValueError("reader-private")
        return f"version-{count}"

    async def run():
        async with local_service(monkeypatch, reader) as url, mcp_io.remote_http(url) as channel:
            tools = await channel.list_tools()
            assert [tool["name"] for tool in tools] == ["read_briefing"]
            assert tools[0]["parameters"]["additionalProperties"] is False
            assert await channel.invoke("read_briefing", {}) == "version-1"
            for name, args in [("read_briefing", {"x": "private"}), ("other", {})]:
                with pytest.raises(ValueError, match="MCP 工具失败"):
                    await channel.invoke(name, args)
            assert await channel.invoke("read_briefing", {}) == "version-2"
            with pytest.raises(ValueError) as error:
                await channel.invoke("read_briefing", {})
            assert "reader-private" not in str(error.value)
            assert count == 3

    asyncio.run(run())


def test_group_withdrawal_takes_effect_on_an_open_connection(monkeypatch, tmp_path):
    root = tmp_path / "code"
    root.mkdir()
    p = Project(root, state=tmp_path / "state")
    p.book.put("local", "local-only testing", expected=0)
    token = p.book.prepare(["local"])["token"]
    p.book.publish("rules", ["local"], token=token, expected=0)
    readonly = Project(root, state=tmp_path / "state", readonly=True)

    async def run():
        async with (
            local_service(monkeypatch, lambda: export(readonly, {"rules": 1}, 6000)) as url,
            mcp_io.remote_http(url) as channel,
        ):
            assert "local-only testing" in await channel.invoke("read_briefing", {})
            p.book.withdraw("rules", expected=1)
            with pytest.raises(ValueError, match="MCP 工具失败") as exc:
                await channel.invoke("read_briefing", {})
            assert "local-only testing" not in str(exc.value)

    asyncio.run(run())


def test_outbound_arguments_cannot_carry_model_credentials(monkeypatch):
    async def run():
        async with (
            local_service(monkeypatch, lambda: "x") as url,
            mcp_io.remote_http(url) as channel,
        ):
            blocked = Mock(side_effect=AssertionError("must reject before sending"))
            monkeypatch.setattr(channel.session, "call_tool", blocked)
            with pytest.raises(ValueError, match="MCP 工具失败"):
                await channel.invoke("read_briefing", {"message": "offline-placeholder"})
            blocked.assert_not_called()

    asyncio.run(run())


def test_authorization_and_host_checks(monkeypatch):
    reader = Mock(return_value="must-not-disclose")

    async def run():
        async with (
            local_service(monkeypatch, reader) as url,
            httpx.AsyncClient(trust_env=False) as client,
        ):
            for headers, code in [
                ({}, 401),
                ({"Authorization": "Bearer wrong"}, 401),
                (HEADERS | {"Host": "invalid.example"}, 421),
                (HEADERS | {"Origin": "https://invalid.example"}, 403),
                (HEADERS | {"Origin": "null"}, 403),
            ]:
                result = await client.post(url, json={}, headers=headers)
                assert result.status_code == code
                assert TOKEN not in result.text
            assert (await client.post(url + "?bad=1", headers=HEADERS, json={})).status_code == 403
            assert (await client.get(url, headers={})).status_code == 401
            assert (await client.post(url + "/", headers=HEADERS, json={})).status_code == 404
            reader.assert_not_called()

    asyncio.run(run())


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:8999/mcp?",
        "http://127.0.0.1:8999/mcp?secret=value",
        "http://127.0.0.1:8999/mcp#frag",
        "http://user:pass@127.0.0.1:8999/mcp",
        "https://127.0.0.1.evil.example:8999/mcp",
        "http://localhost:8999/mcp",
        "http://127.0.0.1:8999/mcp\n",
        "http://127.0.0.1:8999/other",
        "http://127.0.0.1:0/mcp",
        "http://127.0.0.1:65536/mcp",
        "http://[::1]:8999/mcp",
        "file:///mcp",
    ],
)
def test_no_untrusted_endpoint(url):
    with pytest.raises(ValueError) as exc:
        mcp_io.remote_http(url)
    assert url not in str(exc.value)


@pytest.mark.parametrize("token", ["", "short", "b" * 63, "sk-" + "x" * 65, "0" * 64])
def test_both_ends_require_separate_token(token):
    os.environ["REPORELAY_MCP_TOKEN"] = token
    os.environ["OPENAI_API_KEY"] = "0" * 64
    with pytest.raises(ValueError, match="REPORELAY_MCP_TOKEN"):
        mcp_io.remote_http("http://127.0.0.1:9000/mcp")
    with pytest.raises(ValueError, match="REPORELAY_MCP_TOKEN"):
        mcp_io.serve_http(lambda: "x", 9000)


@pytest.mark.parametrize("port", [0, True, "1", 65536, -5])
def test_invalid_port(port):
    with pytest.raises(ValueError, match="端口"):
        mcp_io.serve_http(lambda: "x", port)


@pytest.mark.parametrize("same_port", [True, False])
def test_no_credential_forwarding_or_redirect(monkeypatch, same_port):
    async def run():
        requests = []

        async def capture(reader, writer):
            request = await reader.readuntil(b"\r\n\r\n")
            requests.append(request)
            if len(requests) == 1:
                target = writer.get_extra_info("sockname")[1] if same_port else other_port
                writer.write(
                    b"HTTP/1.1 307 Temporary Redirect\r\n"
                    + f"Location: http://127.0.0.1:{target}/next\r\n".encode()
                    + b"Content-Length: 0\r\nConnection: close\r\n\r\n"
                )
            else:
                writer.write(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
            await writer.drain()
            writer.close()
            await writer.wait_closed()

        async with (
            await asyncio.start_server(capture, "127.0.0.1", 0) as first,
            await asyncio.start_server(capture, "127.0.0.1", 0) as other,
        ):
            port = first.sockets[0].getsockname()[1]
            other_port = other.sockets[0].getsockname()[1]
            monkeypatch.setattr(mcp_io, "_TIMEOUT", 2)
            with pytest.raises(ValueError) as error:
                async with mcp_io.remote_http(f"http://127.0.0.1:{port}/mcp"):
                    pytest.fail("redirect must not initialize")
            assert TOKEN not in str(error.value)
            assert len(requests) == 1
            assert b"offline-placeholder" not in requests[0]
            assert HEADERS["Authorization"].encode() in requests[0]

    asyncio.run(run())
