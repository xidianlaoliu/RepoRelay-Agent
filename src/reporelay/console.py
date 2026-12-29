"""Foreground-only prompts and literal, machine-readable output."""

import json
import os
import secrets
import sys
import time
from collections.abc import Awaitable, Callable
from contextlib import contextmanager

from prompt_toolkit import PromptSession
from prompt_toolkit.history import DummyHistory, InMemoryHistory

from .audit import AuditError
from .limits import Stopped
from .privacy import encode, require_safe
from .privacy import visible as _visible
from .project import Project, identifier
from .provider import ProviderError

_HELP = """直接输入问题。↑ 和 ↓ 浏览本次终端输入，Ctrl+D 退出。
/session NAME  切换会话
/history       查看当前会话保存的问答
/clear         清空当前会话的问答和引用记录
/find 关键词    检索本地记忆
/help          显示帮助
/exit          退出"""


def _foreground() -> bool:
    try:
        if not sys.stdin.isatty() or not sys.stdout.isatty():
            return False
        reader = sys.stdin.fileno()
        writer = sys.stdout.fileno()
        return os.ttyname(reader) == os.ttyname(writer) and os.tcgetpgrp(reader) == os.getpgrp()
    except (OSError, ValueError, AttributeError):
        return False


def print_output(value: object) -> None:
    require_safe(value)
    text = value if isinstance(value, str) else encode(value)
    print(_visible(text), flush=True)


class _History(InMemoryHistory):
    def append_string(self, string: str) -> None:
        try:
            require_safe(string)
        except ValueError:
            return
        super().append_string(string)


async def approve(detail: str) -> bool:
    if not _foreground() or not detail.strip():
        return False
    try:
        require_safe(detail)
        print_output("待批准的操作（以下内容来自请求）")
        print_output(detail)
        # A second representation distinguishes literal escapes, confusables,
        # embedded newlines and invisible characters in the exact input.
        print("完整操作的 ASCII 转义副本", json.dumps(detail, ensure_ascii=True), flush=True)
        code = f"{secrets.randbelow(1000000):06d}"
        prompt = PromptSession(history=DummyHistory())
        answer = await prompt.prompt_async(f"仅批准这一次请输入 {code}，其他输入均拒绝 > ")
        return _foreground() and answer == code
    except (EOFError, KeyboardInterrupt, OSError, ValueError):
        return False


async def repl(
    project: Project, ask: Callable[[str, str], Awaitable[str]], session: str = "default"
) -> None:
    if not _foreground():
        raise ValueError("交互聊天需要前台终端，请直接提供问题")
    session = identifier(session)
    require_safe(session)
    prompt = PromptSession(history=_History())
    print_output(_HELP)
    while True:
        try:
            line = (await prompt.prompt_async(f"RepoRelay [{session}] > ")).strip()
            if not line:
                continue
            require_safe(line)
            if not line.startswith("/"):
                print_output(await ask(line, session))
                continue
            match line.split(maxsplit=1):
                case ["/exit"]:
                    return
                case ["/help"]:
                    print_output(_HELP)
                case ["/session", name]:
                    session = identifier(name)
                case ["/history"]:
                    print_output(project.sessions.read("chat", session).data)
                case ["/clear"]:
                    project.sessions.clear(session)
                    prompt = PromptSession(history=_History())
                    print_output("已清空当前会话的问答与引用记录。")
                case ["/find", query]:
                    with project.evidence.batch():
                        rows = project.book.search(query)
                    print_output([{k: r[k] for k in ("key", "text", "rev")} for r in rows])
                case _:
                    print_output("命令或参数无效，请输入 /help。")
        except EOFError:
            return
        except KeyboardInterrupt:
            print_output("已取消输入。")
        except ProviderError as exc:
            print_output(f"本轮模型请求失败（{_visible(str(exc))}）")
        except AuditError:
            raise
        except Stopped as exc:
            print_output(f"本轮已停止（{_visible(str(exc))}）")
        except TimeoutError:
            print_output("本轮已超时。")
        except (ValueError, OSError):
            print_output("请求或输出未通过检查，或本地操作失败。")


def live_terminal():
    try:
        return (
            _foreground()
            and sys.stderr.isatty()
            and os.ttyname(sys.stderr.fileno()) == os.ttyname(sys.stdout.fileno())
            and os.getenv("TERM") != "dumb"
        )
    except (OSError, ValueError):
        return False


@contextmanager
def stream_display(*, preview: bool):
    """Show transient text only on a foreground terminal. Normal output stays atomic."""
    from rich.console import Console
    from rich.live import Live
    from rich.text import Text

    from .streaming import StreamPreview

    screen = Console(file=sys.stderr, markup=False, highlight=False)
    with Live(
        Text("正在连接模型…", style="cyan"),
        console=screen,
        transient=True,
        auto_refresh=False,
        redirect_stdout=False,
        redirect_stderr=False,
    ) as live:
        # Keep a small rolling window and render it literally. Never print a second final answer.
        lines = []
        length = 0
        last = None
        tool = False

        def render(line=None):
            nonlocal last
            if line:
                lines.append(line[-256:])
                del lines[:-3]
            now = time.monotonic()
            if not line and last is not None and now - last < 0.10:
                return
            last = now
            status = "正在准备工具请求…" if tool else f"正在生成 · {length} 字符"
            text = Text(status, style="cyan")
            if lines and not tool:
                text.append(" · 未核验预览", style="dim")
                text.append("\n" + "\n".join(lines), style="default")
            live.update(text, refresh=True)

        buffer = StreamPreview(render) if preview else None

        def show(delta):
            nonlocal length, tool, last
            if delta is None:
                if not tool:
                    last = None
                tool = True
            elif not tool:
                length += len(delta)
                if buffer:
                    buffer.feed(delta)
            render()

        try:
            yield show
        finally:
            if buffer:
                buffer.finish()
