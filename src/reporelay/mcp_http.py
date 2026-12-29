"""Streamable HTTP restricted to one explicit loopback endpoint."""

import os
import re
import secrets
from contextlib import asynccontextmanager

import httpx
import uvicorn
from mcp.client.streamable_http import streamable_http_client
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from starlette.datastructures import Headers
from starlette.responses import Response
from starlette.routing import Route, Router

_HOST = "127.0.0.1"


def validate_http_url(url: str) -> str:
    # Accept only the canonical literal. Reject credentials, aliases and query
    # strings before displaying an endpoint for approval or reading the token.
    match = isinstance(url, str) and re.fullmatch(
        r"https?://127\.0\.0\.1:([1-9][0-9]{0,4})/mcp", url
    )
    if not match or int(match[1]) > 65535:
        raise ValueError("仅支持 http(s)://127.0.0.1:端口/mcp")
    return url


def _authorization() -> str:
    token = os.getenv("REPORELAY_MCP_TOKEN", "")
    if not re.fullmatch(r"[0-9a-fA-F]{64}", token) or token in (
        os.getenv("OPENAI_API_KEY"),
        os.getenv("REPORELAY_RUNTIME_TOKEN"),
    ):
        raise ValueError("请单独设置 REPORELAY_MCP_TOKEN，使用 32 字节随机值的十六进制表示")
    return "Bearer " + token


def http_streams(url: str, timeout: int):
    endpoint = validate_http_url(url)
    authorization = _authorization()

    @asynccontextmanager
    async def connect():
        # The SDK may follow same-origin redirects independently of HTTPX.
        async with (
            httpx.AsyncClient(
                headers={"Authorization": authorization},
                trust_env=False,
                follow_redirects=False,
                max_redirects=0,
                timeout=timeout,
            ) as client,
            streamable_http_client(endpoint, http_client=client) as streams,
        ):
            yield streams[:2]

    return connect()


class _Endpoint:
    def __init__(self, manager: StreamableHTTPSessionManager, authorization: str):
        self.manager = manager
        self.authorization = authorization.encode("ascii")

    async def __call__(self, scope, receive, send):
        headers = Headers(scope=scope)
        values = headers.getlist("authorization")
        if len(values) != 1 or not secrets.compare_digest(
            values[0].encode("latin-1"), self.authorization
        ):
            response = Response(status_code=401, headers={"WWW-Authenticate": "Bearer"})
        elif scope["query_string"] or "origin" in headers or len(headers.getlist("host")) != 1:
            response = Response(status_code=403)
        else:
            await self.manager.handle_request(scope, receive, send)
            return
        await response(scope, receive, send)


def listen_http(server: Server, port: int) -> None:
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("MCP HTTP 端口必须在 1 到 65535 之间")
    manager = StreamableHTTPSessionManager(
        app=server,
        stateless=True,
        json_response=True,
        security_settings=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=[_HOST if port == 80 else f"{_HOST}:{port}"],
            allowed_origins=[],
        ),
    )

    @asynccontextmanager
    async def lifespan(app):
        async with manager.run():
            yield

    app = Router(
        [Route("/mcp", _Endpoint(manager, _authorization()))],
        lifespan=lifespan,
        redirect_slashes=False,
    )
    uvicorn.run(
        app,
        host=_HOST,
        port=port,
        workers=1,
        ws="none",
        proxy_headers=False,
        access_log=False,
        log_level="error",
    )
