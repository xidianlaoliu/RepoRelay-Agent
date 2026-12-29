import asyncio
import os

import pytest

from reporelay.workspace import Workspace


@pytest.fixture
def ws(tmp_path):
    state = tmp_path / "private"
    state.mkdir()
    return Workspace(tmp_path, state)


def test_read_search_browse(ws):
    folder = ws.root / "folder"
    folder.mkdir()
    (folder / "demo").write_bytes(b"1\r\na.*b\nabc")
    assert ws.browse() == "folder/\nfolder/demo"
    assert ws.browse(depth=1) == "folder/"
    assert ws.read("folder/demo", 1, 1) == "1\r\n"
    assert ws.search(".*") == "folder/demo:2:a.*b"
    assert ws.search("abc", "folder/demo") == "folder/demo:3:abc"


@pytest.mark.parametrize("path", ["/a", "../a", "a/../b", ".env", "private/a", "x.pem", ""])
def test_blocked(ws, path):
    with pytest.raises((ValueError, OSError)):
        ws.prepare(path, "", "test")
    with pytest.raises((ValueError, OSError)):
        ws.source(path)


def test_links(ws, tmp_path):
    file = tmp_path / "a"
    file.write_text("hi")
    (tmp_path / "link").symlink_to(file)
    (tmp_path / "sub").symlink_to(tmp_path)
    os.link(file, tmp_path / "second")
    for name in ["a", "link", "sub/a", "second"]:
        with pytest.raises((ValueError, OSError)):
            ws.source(name)
    assert ws.search("hi") == "未找到匹配"


def test_binary(ws):
    file = ws.root / "data"
    file.write_bytes(b"\x00")
    assert ws.source("data") == b"\x00"
    with pytest.raises(ValueError):
        ws.read("data")
    file.write_bytes(b"x" * (2 * 1024**2 + 1))
    with pytest.raises(ValueError):
        ws.source("data")


def test_changes(ws):
    file = ws.root / "demo"
    file.write_text("aaa")
    file.chmod(0o750)
    for before in ["", "aa", "missing"]:
        with pytest.raises(ValueError):
            ws.prepare("demo", before, "word")
    patch = ws.prepare("demo", "aaa", "")
    assert "-aaa" in patch.diff
    ticket = ws.apply(patch).split("ticket=")[1]
    assert file.read_text() == ""
    assert file.stat().st_mode & 0o777 == 0o750
    ws.restore(ticket)
    assert file.read_text() == "aaa"
    with pytest.raises(ValueError):
        ws.apply(patch)


def test_new_file(ws):
    patch = ws.prepare("demo", "", "hello")
    assert "/dev/null" in patch.diff
    ticket = ws.apply(patch).split("=")[-1]
    ws.restore(ticket)
    assert not (ws.root / "demo").exists()
    ticket = ws.apply(patch).split("=")[-1]
    (ws.root / "demo").write_text("other")
    with pytest.raises(ValueError):
        ws.restore(ticket)
    assert ws.read("demo") == "other"


def test_run(ws, monkeypatch):
    monkeypatch.setenv("WORKSPACE_TEST_VAR", "unexpected")
    result = asyncio.run(ws.run('pwd; echo "$WORKSPACE_TEST_VAR"; exit 4'))
    assert "unexpected" not in result and "exit=4" in result and str(ws.root) in result
    assert "截断" not in asyncio.run(ws.run("yes x | head -n 50000"))
    result = asyncio.run(ws.run("yes x | head -n 1100000"))
    assert "丢弃" in result and result.count("x\n") == 1024**2
    with pytest.raises(TimeoutError):
        asyncio.run(ws.run("sleep 2", 0.05))


def test_cancel(ws):
    async def cancel():
        task = asyncio.create_task(ws.run("sleep 0.4; touch late"))
        await asyncio.sleep(0.1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.sleep(0.5)

    asyncio.run(cancel())
    assert not (ws.root / "late").exists()


def test_filtered_paths(ws):
    for name in ["venv", "vendor", "cache", "node_modules", "__pycache__", "custom_env"]:
        d = ws.root / name
        d.mkdir()
        (d / "example").write_text("marker")
        if name == "custom_env":
            (d / "pyvenv.cfg").touch()
        with pytest.raises(ValueError):
            ws.search("marker", name + "/example")
        with pytest.raises(ValueError):
            ws.browse(name)
    for name in [
        "credentials.json.bak",
        "secret.toml",
        "my-private-key.txt",
        "id_rsa.pub",
        "token.txt",
    ]:
        (ws.root / name).write_text("marker")
        with pytest.raises(ValueError) as err:
            ws.search("marker", name)
        assert name not in str(err.value)
    assert ws.browse() == "（空目录）"
    assert ws.search("marker") == "未找到匹配"


def test_edit_control_chars(ws):
    text = "line\r\x1b[2J\u202e\x9b\tend"
    patch = ws.prepare("plain", "", "x" + text)
    assert all(c not in patch.diff for c in "\r\x1b\u202e\x9b\t")
    assert r"\x1b" in patch.diff
    ws.apply(patch)
    assert ws.read("plain") == "x" + text


def test_readonly_and_hidden_parent(ws):
    file = ws.root / "example"
    file.write_text("old")
    file.chmod(0o444)
    with pytest.raises(ValueError):
        ws.prepare("example", "old", "new")
    assert file.read_text() == "old" and file.stat().st_mode & 0o777 == 0o444
    hidden = ws.root / ".internal"
    hidden.mkdir()
    (ws.root / "redirect").symlink_to(hidden)
    for path in ["redirect/new", ".internal/new", "../.internal/new"]:
        with pytest.raises((OSError, ValueError)):
            ws.prepare(path, "", "data")
    assert not (hidden / "new").exists()
