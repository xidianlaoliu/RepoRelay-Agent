"""Drive CLI -> SDK -> SSE -> Rich without a network, private credentials or a real TTY."""

import asyncio
import io
import json
import os
import sys
from contextlib import asynccontextmanager

import httpx
import pytest
from test_provider_transport import call, events, message, offline

from reporelay import cli, console
from reporelay.project import Project


class Terminal(io.StringIO):
    def isatty(self):
        return True


class TwoStage(httpx.AsyncByteStream):
    """Observe what the CLI displays before the SDK can see a final item."""

    def __init__(self, text, mode="complete"):
        data = events(message(text)).content
        cut = data.index(b"event: response.output_text.done")
        self.deltas = data[:cut]
        self.final = data[cut:]
        self.mode = mode
        self.closed = False
        self.during = None

    async def __aiter__(self):
        yield self.deltas
        self.during = sys.stdout.getvalue(), sys.stderr.getvalue()
        if self.mode == "stall":
            await asyncio.Event().wait()
        if self.mode == "complete":
            yield self.final

    async def aclose(self):
        self.closed = True

    def response(self):
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=self)


@pytest.fixture
def invoke(monkeypatch, tmp_path):
    monkeypatch.setattr(os, "environ", {})
    from rich.console import Console

    # Rich captures its environment at import. Keep display behavior repeatable in CI.
    monkeypatch.setattr(Console, "_environ", {"TERM": "xterm-256color", "COLUMNS": "100"})
    root = tmp_path / "repo"
    root.mkdir()
    state = tmp_path / "state"

    def run(replies, *flags, foreground=True):
        stdout, stderr = Terminal(), Terminal()

        @asynccontextmanager
        async def online(args):
            async with offline(monkeypatch, replies, stream=args.stream) as (model, _):
                yield model

        monkeypatch.setattr(sys, "stderr", stderr)
        monkeypatch.setattr(sys, "stdout", stdout)
        monkeypatch.setattr(console, "live_terminal", lambda: foreground)
        monkeypatch.setattr(cli, "_online", online)
        status = cli.main(
            ["--root", str(root), "--state", str(state), "chat", "inspect", "--stream", *flags]
        )
        return status, stdout.getvalue(), stderr.getvalue()

    return run, Project(root, state=state)


def test_delta_visible_before_completion_and_stdout_once(invoke):
    run, _ = invoke
    stream = TwoStage("第一句。结尾")
    code, out, err = run([stream.response()])
    assert code == 0 and stream.closed
    assert stream.during[0] == ""
    assert "未核验预览" in stream.during[1] and "第一句。" in stream.during[1]
    assert "结尾" not in stream.during[1]
    assert out == "第一句。结尾\n"
    assert "\x1b[?25h" in err


@pytest.mark.parametrize("mode", ["cut", "stall"])
def test_incomplete_stream_restores_cursor_without_saving(invoke, mode):
    run, p = invoke
    stream = TwoStage("部分内容。未确认", mode)
    code, out, err = run([stream.response()], "--call-timeout", "0.4", "--session", "draft")
    assert code == 2 and not out and stream.closed
    assert "正在生成" in stream.during[1]
    assert "未确认" not in err
    assert "\x1b[?25h" in err
    assert p.sessions.read("chat", "draft").version == 0


@pytest.mark.parametrize(
    "flags", [["--group", "check@1"], ["--recall"], ["--consult"], ["--write"]]
)
def test_sensitive_modes_render_counts_not_content(invoke, flags):
    run, p = invoke
    if "--group" in flags:
        p.book.put("tests", "local only", expected=0)
        p.book.publish("check", ["tests"], token=p.book.prepare(["tests"])["token"], expected=0)
    stream = TwoStage("绑定材料。")
    code, out, err = run([stream.response()], *flags)
    assert code == 0 and out == "绑定材料。\n"
    assert "正在生成" in stream.during[1]
    assert "绑定材料" not in err and "未核验预览" not in err


def test_tool_arguments_never_rendered(invoke):
    run, p = invoke
    (p.workspace.root / "hidden_argument.py").write_text("raw tool output")
    tool = events(call('{"path":"hidden_argument.py"}'))
    code, out, err = run([tool, events(message("完成。"))])
    assert code == 0 and out == "完成。\n"
    assert "正在准备工具请求" in err
    assert "hidden_argument" not in err and "raw tool output" not in err


@pytest.mark.parametrize("trace", [True, False])
def test_trace_or_non_foreground_never_starts_live_display(invoke, trace):
    run, _ = invoke
    flags = ["--trace"] if trace else []
    code, out, err = run([events(message("一次。"))], *flags, foreground=trace)
    assert code == 0 and out == "一次。\n"
    assert "一次。" not in err and "\x1b" not in err
    if trace:
        assert json.loads(err.splitlines()[-1])["event"] == "summary"
    else:
        assert not err


def test_split_credential_not_echoed_even_if_stream_completes(invoke):
    run, _ = invoke
    marker = "sk-" + "z" * 17
    code, out, err = run([events(message("第一行。" + marker + "\n"))])
    assert code == 2 and not out
    assert marker not in err and "zzzz" not in err
