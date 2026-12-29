import json

import pytest

from reporelay.evidence import Evidence
from reporelay.workspace import Workspace


@pytest.fixture
def ev(tmp_path):
    state = tmp_path / "private"
    state.mkdir()
    return Evidence(Workspace(tmp_path, state))


def test_heading(ev, tmp_path):
    file = tmp_path / "note.md"
    original = "# Top\n仅限本地\n## Secret\n正文\n~~~\n## Secret\n~~~\n## Other\nrest"
    file.write_text(original)
    token = ev.preview("note.md", heading=["Top", "Secret"])["token"]
    assert all(w not in token for w in ["正文", "Secret", "仅限本地"])
    file.write_text("\n" + original.replace("rest", "unrelated"))
    item = ev.locate(token)
    assert (item["line"], item["end"]) == (4, 8)
    assert "仅限本地" in item["preview"] and "Other" not in item["preview"]
    for changed in [
        original.replace("本地", "测试"),
        original + "\n## Secret",
        original + "\n# Top",
    ]:
        file.write_text(changed)
        assert not ev.verify(token)


def test_symbol(ev, tmp_path):
    file = tmp_path / "demo.py"
    text = (
        "raise Exception()\nclass A:\n    @unknown\n    async def run(self):\n        return 42\n"
    )
    file.write_text(text)
    token = ev.preview("demo.py", symbol="A.run")["token"]
    file.write_text("\n" + text)
    assert ev.locate(token)["line"] == 4
    file.write_text(text.replace("@unknown", "@changed"))
    assert not ev.verify(token)
    file.write_text(text + "class A: pass\n")
    assert not ev.verify(token)
    file.write_text("def f(): pass\ndef f(): pass")
    with pytest.raises(ValueError):
        ev.preview("demo.py", symbol="f")


def test_config(ev, tmp_path):
    file = tmp_path / "pyproject.toml"
    assert ev.scan() == {}
    text = '[project]\nrequires-python = ">=3.12"\nname="demo"\n[tool.pytest.ini_options]\ntestpaths=["tests"]\n[tool.ruff]\nline-length=90\n'
    file.write_text(text)
    result = ev.scan()
    key = "project.requires-python"
    assert set(result) == {key, "tool.pytest.ini_options.testpaths", "tool.ruff.line-length"}
    item = result[key]
    assert ev.accept(key, item["file_digest"]) == (item["text"], item["token"])
    file.write_text(text + "# unrelated")
    assert ev.verify(item["token"])
    with pytest.raises(ValueError):
        ev.accept(key, item["file_digest"])
    file.write_text(text.replace("3.12", "3.13"))
    assert not ev.verify(item["token"])
    file.write_text('bad = "do-not-print')
    with pytest.raises(ValueError) as err:
        ev.scan()
    assert "do-not-print" not in str(err.value)


def test_batch(ev, tmp_path):
    file = tmp_path / "a.py"
    file.write_text("def f(): pass\n")
    token = ev.preview("a.py", symbol="f")["token"]
    with pytest.raises(ValueError), ev.batch():
        assert ev.verify(token)
        file.write_text("\ndef f(): pass\n")
        assert not ev.verify(token)
    assert ev.verify(token)


def test_invalid_tokens(ev, tmp_path):
    (tmp_path / "a").write_text("hello")
    (tmp_path / "b").write_text("hello")
    token = ev.preview("a")["token"]
    assert ev.verify(token)
    for bad in [
        None,
        42,
        "{}",
        "[1,[],[],[],[]]",
        token.replace('"a"', '"b"'),
        json.dumps([1, "../a", "file", "0" * 64, ""]),
    ]:
        assert not ev.verify(bad)
    (tmp_path / "a").write_text("hello\n")
    with pytest.raises(ValueError):
        ev.locate(token)


def test_multiline_decorator(ev, tmp_path):
    (tmp_path / "example.py").write_text("@(\n    register\n)\ndef f(): pass")
    assert ev.preview("example.py", symbol="f")["line"] == 1


def test_markdown_context(ev, tmp_path):
    file = tmp_path / "guide.md"
    text = "Only local\n\n# Tests\nSee [rules][ref]\n# Links\n[ref]: ./docs.md\n"
    file.write_text(text)
    token = ev.preview("guide.md", heading=["Tests"])["token"]
    for changed in [text.replace("local", "CI"), text.replace("docs.md", "other.md")]:
        file.write_text(changed)
        assert not ev.verify(token)


@pytest.mark.parametrize(
    ("text", "symbol"),
    [
        ("def f(): pass\nif cond:\n    def f(): pass", "f"),
        ("class C:\n    def f(self): pass\n    if cond:\n        def f(self): pass", "C.f"),
        ("class C:\n    def f(self): pass\ntry: pass\nexcept:\n    class C: pass", "C.f"),
    ],
)
def test_conditional_definition(ev, tmp_path, text, symbol):
    (tmp_path / "demo.py").write_text(text)
    with pytest.raises(ValueError):
        ev.preview("demo.py", symbol=symbol)
