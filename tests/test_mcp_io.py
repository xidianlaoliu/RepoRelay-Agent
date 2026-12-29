import asyncio
import os
import sys
from pathlib import Path

import pytest

from reporelay import mcp_io


def endpoint():
    source = str(Path(mcp_io.__file__).parents[1])
    code = f"""
import sys
sys.path.insert(0,{source!r})
from reporelay.mcp_io import serve
import os
count=0
def read():
    global count
    count+=1
    assert os.environ.get("MCP_TEST_SENTINEL") is None
    assert os.path.samefile(os.environ["HOME"],os.getcwd())
    if count==3:
        raise RuntimeError("do-not-disclose")
    return str(count)+"|"+os.getcwd()+"|"+sys.argv[1]
serve(read)
"""
    return [sys.executable, "-c", code, "$HOME; echo literal"]


def test_stdio(monkeypatch):
    monkeypatch.setenv("MCP_TEST_SENTINEL", "parent")

    async def run():
        async with mcp_io.remote(endpoint()) as channel:
            tools = await channel.list_tools()
            assert len(tools) == 1 and tools[0]["name"] == "read_briefing"
            assert tools[0]["parameters"]["additionalProperties"] is False
            first = await channel.invoke("read_briefing", {})
            count, cwd, arg = first.split("|")
            assert count == "1" and arg == "$HOME; echo literal" and cwd != os.getcwd()
            rejected = await channel.session.call_tool("read_briefing", {"bad": "do-not-disclose"})
            assert rejected.isError and "do-not-disclose" not in str(rejected)
            assert (await channel.invoke("read_briefing", {})).startswith("2|")
            with pytest.raises(ValueError) as exc:
                await channel.invoke("read_briefing", {})
            assert "do-not-disclose" not in str(exc.value)
            assert (await channel.invoke("read_briefing", {})).startswith("4|")
        return cwd

    assert not Path(asyncio.run(run())).exists()


def test_bad_command_and_timeout(monkeypatch):
    monkeypatch.setattr(mcp_io, "_TIMEOUT", 0.1)

    async def run():
        for command in [
            "not-argv",
            ["/missing/do-not-disclose"],
            [sys.executable, "-c", "import time; time.sleep(3)"],
        ]:
            with pytest.raises(ValueError) as err:
                async with mcp_io.remote(command):
                    pytest.fail("unexpected handshake")
            assert "do-not-disclose" not in str(err.value)

    asyncio.run(run())
