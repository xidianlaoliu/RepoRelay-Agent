import asyncio
import io
import json
from unittest.mock import AsyncMock, Mock, call

import pytest

from reporelay import console
from reporelay.project import Project


@pytest.fixture(autouse=True)
def fake_key(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-only")


def test_json_round_trip(capsys):
    value = {"title": "中文<>&\n\u202e\u200b\x9b\x1b\u2028\u2029\U000e0001", "text": "字" * 80000}
    console.print_output(value)
    raw = capsys.readouterr().out
    assert raw.endswith("\n") and len(raw.splitlines()) == 1
    assert not any(c in raw for c in "<>&\u202e\u200b\x9b\x1b\U000e0001")
    assert json.loads(raw) == value


def test_literal_output_no_markup_or_credentials(capsys):
    console.print_output("[bold]model[/bold]\n\x1b[31m")
    assert capsys.readouterr().out == "[bold]model[/bold]\n\\u001b[31m\n"
    for value in ["synthetic-only", {"password": "fake-example"}]:
        with pytest.raises(ValueError):
            console.print_output(value)
        assert not capsys.readouterr().out


def test_pipe_never_approves_or_prompts(monkeypatch):
    monkeypatch.setattr(console.sys, "stdin", io.StringIO("yes\n000123\n"))
    prompt = Mock()
    monkeypatch.setattr(console, "PromptSession", prompt)
    assert not asyncio.run(console.approve("echo hello"))
    with pytest.raises(ValueError):
        asyncio.run(console.repl(None, AsyncMock()))
    prompt.assert_not_called()


def inject(monkeypatch, answers):
    monkeypatch.setattr(console, "_foreground", lambda: True)
    prompt = AsyncMock(side_effect=answers)
    monkeypatch.setattr(console, "PromptSession", lambda **kwargs: Mock(prompt_async=prompt))
    monkeypatch.setattr(console.secrets, "randbelow", lambda upper: 123)
    return prompt


@pytest.mark.parametrize(
    ("answer", "allowed"),
    [
        ("000123", True),
        ("yes", False),
        ("", False),
        ("000123\n", False),
        (EOFError(), False),
        (KeyboardInterrupt(), False),
    ],
)
def test_exact_challenge_only(monkeypatch, capsys, answer, allowed):
    prompt = inject(monkeypatch, [answer])
    detail = "Shell\n/bin/sh -c 'printf example'\x1b[2J\u202e\u200b"
    assert asyncio.run(console.approve(detail)) == allowed
    out = capsys.readouterr().out
    assert json.dumps(detail, ensure_ascii=True) in out
    assert not any(c in out for c in "\x1b\u202e\u200b")
    assert "000123" in prompt.await_args.args[0]


def test_unsafe_request_never_rendered_or_saved(monkeypatch, capsys):
    history = console._History()
    history.append_string("valid")
    history.append_string("synthetic-only")
    assert history.get_strings() == ["valid"]
    prompt = inject(monkeypatch, ["000123"])
    assert not asyncio.run(console.approve("synthetic-only"))
    assert not capsys.readouterr().out
    prompt.assert_not_awaited()


def test_local_commands_and_sessions(tmp_path, monkeypatch, capsys):
    root = tmp_path / "code"
    root.mkdir()
    project = Project(root, state=tmp_path / "state")
    for name in ["default", "topic"]:
        project.sessions.chat(name, project.sessions.read("chat", name), "prior", name + "-answer")
    project.book.put("testing", "pytest convention", expected=0)
    inject(
        monkeypatch,
        [
            "/help",
            "first",
            "/session topic",
            "/history",
            "/find pytest",
            "/clear",
            "/unknown",
            "synthetic-only",
            "second",
            "/exit",
        ],
    )
    ask = AsyncMock(return_value="result")
    asyncio.run(console.repl(project, ask))
    assert ask.await_args_list == [call("first", "default"), call("second", "topic")]
    assert not project.sessions.read("chat", "topic").data
    assert project.sessions.read("chat", "default").data
    out = capsys.readouterr().out
    assert "topic-answer" in out and "default-answer" not in out
    assert "pytest convention" in out and "synthetic-only" not in out
