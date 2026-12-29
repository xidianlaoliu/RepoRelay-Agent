from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

import pytest

from reporelay import cli, mcp_io

URL = "http://127.0.0.1:8765/mcp"


@pytest.fixture
def commands(tmp_path, monkeypatch):
    approval = AsyncMock(return_value=True)
    monkeypatch.setattr(cli.console, "approve", approval)
    root = tmp_path / "repo"
    root.mkdir()
    return ["--root", str(root), "--state", str(tmp_path / "state")], approval


def test_connect_and_invoke_have_distinct_approval(commands, monkeypatch):
    flags, approve = commands
    channel = AsyncMock()
    channel.invoke.return_value = "verified"

    @asynccontextmanager
    async def remote(url):
        assert url == URL and approve.await_count == 1
        yield channel

    monkeypatch.setattr(mcp_io, "remote_http", remote)
    assert cli.main([*flags, "mcp", "--http", URL, "--invoke", "read_briefing"]) == 0
    assert approve.await_count == 2
    channel.invoke.assert_awaited_once_with("read_briefing", {})


def test_invalid_or_mixed_transport_never_prompts(commands):
    flags, approval = commands
    assert cli.main([*flags, "mcp", "--http", URL + "?param=x"]) == 2
    assert cli.main([*flags, "mcp", "--http", URL, "--", "untrusted"]) == 2
    assert cli.main([*flags, "chat", "hi", "--mcp-http", URL]) == 2
    approval.assert_not_awaited()


def test_separate_bearer_not_visible(commands, monkeypatch, capsys):
    flags, approval = commands
    token = "ab" * 32
    monkeypatch.setenv("REPORELAY_MCP_TOKEN", token)
    assert cli.main([*flags, "mcp", "--http", URL, "--invoke", token]) == 2
    assert token not in capsys.readouterr().err
    approval.assert_not_awaited()
