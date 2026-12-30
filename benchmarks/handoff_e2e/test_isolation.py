"""Local checks for the actual macOS sandbox and process receipts."""

from pathlib import Path

import pytest

from benchmarks.handoff_e2e import isolation

pytestmark = pytest.mark.skipif(
    not Path("/usr/bin/sandbox-exec").is_file() or not (isolation.VENV / "bin/python").is_file(),
    reason="requires the macOS handoff tool environment",
)

_PROBE = """
import os, socket, subprocess, sys, tempfile
from pathlib import Path

assert "HANDOFF_TEST_SECRET" not in os.environ
assert sys.dont_write_bytecode
assert Path("input").read_text() == "readable"
Path("out/report").write_text("done")
Path(tempfile.gettempdir(), "scratch").write_text("ok")

def denied(action):
    try:
        action()
    except PermissionError:
        return
    raise AssertionError("sandbox unexpectedly allowed an operation")

denied(lambda: Path("input").write_text("changed"))
denied(lambda: Path("../private").read_text())
denied(lambda: Path("../created").touch())
denied(lambda: Path("out/link").read_text())
denied(lambda: subprocess.run(["/bin/echo", "unexpected"], check=True))
denied(lambda: socket.socket().bind(("127.0.0.1", 0)))
denied(lambda: socket.socket().connect(("127.0.0.1", 0)))
print("ok")
"""


def test_confined_python(tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    (project / "out").mkdir()
    (project / "input").write_text("readable")
    (project / "probe.py").write_text(_PROBE)
    (tmp_path / "private").write_text("unrelated")
    (project / "out/link").symlink_to(tmp_path / "private")
    monkeypatch.setenv("HANDOFF_TEST_SECRET", "sentinel")
    command = "python probe.py"
    result = isolation.execute(project, command, (command,))
    assert result == {"started": True, "code": 0, "stdout": "ok\n", "stderr": ""}
    assert (project / "out/report").read_text() == "done"
    assert (project / "input").read_text() == "readable"
    assert not (tmp_path / "created").exists()


def test_dispatch_receipt(tmp_path, monkeypatch):
    command = "python -m fail"
    (tmp_path / "fail.py").write_text("raise SystemExit(7)")
    allowed = (command,)
    for proposal in [command + " ", command + " && true", "python -m 'fail'"]:
        assert not isolation.execute(tmp_path, proposal, allowed)["started"]
    result = isolation.execute(tmp_path, command, allowed)
    assert result["started"] and result["code"] == 7
    monkeypatch.setattr(isolation, "PROFILE", tmp_path / "missing.sb")
    result = isolation.execute(tmp_path, command, allowed)
    assert not result["started"] and result["code"] == 125


def test_timeout_after_dispatch(tmp_path):
    command = "python wait.py"
    (tmp_path / "wait.py").write_text("import time; time.sleep(30)")
    result = isolation.execute(tmp_path, command, (command,), timeout=1)
    assert result["started"] and result["code"] == 124
