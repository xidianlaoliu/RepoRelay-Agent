"""A common read-only MCP endpoint and client for stdio and loopback HTTP."""

import asyncio
import json
import os
import shutil
from collections.abc import Callable
from contextlib import asynccontextmanager, contextmanager
from tempfile import TemporaryDirectory

from mcp import ClientSession, StdioServerParameters, types
from mcp.client.stdio import stdio_client
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

from .mcp_http import http_streams, listen_http
from .mcp_http import validate_http_url as validate_http_url
from .privacy import require_safe

_TIMEOUT = 15
_TOOL = "read_briefing"
_FAILED = "无法读取已授权的交接。"


def _server(reader: Callable[[], str]) -> Server:
    server = Server("reporelay")

    @server.list_tools()
    async def tools():
        return [
            types.Tool(
                name=_TOOL,
                description="读取当前已授权的交接。",
                inputSchema={"type": "object", "properties": {}, "additionalProperties": False},
                annotations=types.ToolAnnotations(readOnlyHint=True, openWorldHint=False),
            )
        ]

    # SDK schema errors can echo rejected inputs. Use a fixed error instead.
    @server.call_tool(validate_input=False)
    async def call(name, arguments):
        try:
            if name != _TOOL or arguments:
                raise ValueError
            text = reader()
            if not isinstance(text, str):
                raise ValueError
            text.encode("utf-8")
            return [types.TextContent(type="text", text=text)]
        except Exception:
            return types.CallToolResult(
                isError=True, content=[types.TextContent(type="text", text=_FAILED)]
            )

    return server


def serve_http(reader: Callable[[], str], port: int) -> None:
    listen_http(_server(reader), port)


def serve(reader: Callable[[], str]) -> None:
    server = _server(reader)

    async def start():
        async with stdio_server() as (incoming, outgoing):
            await server.run(incoming, outgoing, server.create_initialization_options())

    asyncio.run(start())


class _Channel:
    def __init__(self, session):
        self.session = session

    async def list_tools(self) -> list[dict]:
        try:
            async with asyncio.timeout(_TIMEOUT):
                cursor = None
                result = {}
                for _ in range(32):
                    page = await self.session.list_tools(cursor=cursor)
                    for tool in page.tools:
                        if tool.name in result or tool.inputSchema.get("type") != "object":
                            raise ValueError
                        result[tool.name] = dict(
                            name=tool.name,
                            description=tool.description or "",
                            parameters=tool.inputSchema,
                        )
                    cursor = page.nextCursor
                    if not cursor:
                        return list(result.values())
                raise ValueError
        except Exception:
            raise ValueError("MCP 工具列表不可用或请求超时") from None

    async def invoke(self, name: str, arguments: dict) -> str:
        try:
            if not isinstance(name, str) or not name.strip() or not isinstance(arguments, dict):
                raise ValueError
            require_safe([name, arguments])
            async with asyncio.timeout(_TIMEOUT):
                response = await self.session.call_tool(name, arguments)
            if response.isError:
                raise ValueError
            if response.content and all(
                isinstance(block, types.TextContent) for block in response.content
            ):
                return "\n".join(block.text for block in response.content)
            if response.structuredContent is not None:
                return json.dumps(response.structuredContent, ensure_ascii=False, allow_nan=False)
            raise ValueError
        except Exception:
            raise ValueError("MCP 工具失败、超时或返回了不支持的内容") from None


@contextmanager
def _resources(command):
    program = shutil.which(command, path=os.defpath)
    if not program:
        raise ValueError
    with TemporaryDirectory(prefix="reporelay-mcp-") as scratch, open(os.devnull, "w") as sink:
        yield os.path.abspath(program), scratch, sink


@asynccontextmanager
async def _connect(transport):
    body_error = None
    try:
        async with transport as streams, ClientSession(*streams) as session:
            async with asyncio.timeout(_TIMEOUT):
                await session.initialize()
            try:
                yield _Channel(session)
            except Exception as exc:
                # Let SDK task groups close normally, preserving caller exceptions.
                body_error = exc
    except Exception:
        raise ValueError("MCP 连接失败、超时或意外中断") from None
    if body_error is not None:
        raise body_error


def remote_http(url: str):
    return _connect(http_streams(url, _TIMEOUT))


@asynccontextmanager
async def _stdio_streams(argv: list[str]):
    with _resources(argv[0]) as (program, scratch, sink):
        # The SDK merges its default environment. env -i starts the actual
        # endpoint with only our allowlist, without shell interpretation.
        params = StdioServerParameters(
            command="/usr/bin/env",
            args=[
                "-i",
                f"HOME={scratch}",
                f"TMPDIR={scratch}",
                f"PATH={os.defpath}",
                "PYTHONUTF8=1",
                program,
                *argv[1:],
            ],
            cwd=scratch,
        )
        async with stdio_client(params, errlog=sink) as streams:
            yield streams


def remote(argv: list[str]):
    if (
        not isinstance(argv, list)
        or not argv
        or not all(isinstance(v, str) and "\0" not in v for v in argv)
    ):
        raise ValueError("需要明确的程序和参数列表")
    return _connect(_stdio_streams(argv.copy()))
