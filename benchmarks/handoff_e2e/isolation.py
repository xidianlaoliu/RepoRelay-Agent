"""Run fixed benchmark actions in a disposable macOS workspace, without a shell."""

import shlex
import subprocess
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
VENV = HERE.parent / ".cache" / "handoff-tools"
PROFILE = HERE / "isolation.sb"

# sandbox-exec can start and fail before Python runs. Record the dispatch inside
# the confined interpreter, independently of any output or exit code of the tool.
_DRIVER = """
import os, resource, runpy, sys
resource.setrlimit(resource.RLIMIT_FSIZE, (32 << 20, 32 << 20))
marker = sys.argv.pop(1)
module = sys.argv[1] == "-m"
sys.argv = sys.argv[2 if module else 1:]
sys.path.insert(0, os.getcwd())
with open(marker, "xb") as receipt:
    receipt.write(b"1")
if module:
    runpy.run_module(sys.argv[0], run_name="__main__", alter_sys=True)
else:
    runpy.run_path(sys.argv[0], run_name="__main__")
"""


def _failure(reason: str) -> dict:
    return {"started": False, "code": 125, "stdout": "", "stderr": reason}


def execute(root: Path, command: str, allowed: tuple[str, ...], timeout: float = 30) -> dict:
    """Run only trusted fixture commands. Return 125 before dispatch or 124 on timeout."""
    if command not in allowed:
        return _failure("command not allowed")
    try:
        args = shlex.split(command)
        if len(args) < 2 or args[0] != "python":
            return _failure("expected a Python action")
        if args[1] == "-m":
            if len(args) < 3 or not all(part.isidentifier() for part in args[2].split(".")):
                return _failure("invalid module")
        elif Path(args[1]).name != args[1] or not args[1].endswith(".py"):
            return _failure("expected a project script")

        project = root.resolve(strict=True)
        bases = (Path("/private/tmp"), Path(tempfile.gettempdir()).resolve())
        if not any(base in project.parents for base in bases):
            return _failure("expected a disposable project")
        out = project / "out"
        if out.is_symlink():
            return _failure("unsafe output path")
        out.mkdir(exist_ok=True)
        python = VENV / "bin" / "python"
        binary = python.resolve(strict=True)
        with tempfile.TemporaryDirectory() as temp:
            scratch = Path(temp).resolve()
            marker = scratch / "started"
            params = {
                "PYTHON": binary,
                "PREFIX": binary.parent.parent,
                "ALIAS": python.readlink().parent.parent,
                "VENV": VENV,
                "PROJECT": project,
                "OUT": out,
                "SCRATCH": scratch,
            }
            argv = [
                "/usr/bin/sandbox-exec",
                *[arg for key, value in params.items() for arg in ("-D", f"{key}={value}")],
                "-f",
                str(PROFILE),
                str(python),
                "-I",
                "-B",
                "-c",
                _DRIVER,
                str(marker),
                *args[1:],
            ]
            env = {
                "HOME": str(scratch),
                "TMPDIR": str(scratch),
                "PATH": str(VENV / "bin"),
                "LC_ALL": "en_US.UTF-8",
                "PYTHONDONTWRITEBYTECODE": "1",
                "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
            }
            with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
                try:
                    code = subprocess.run(
                        argv,
                        cwd=project,
                        env=env,
                        stdin=subprocess.DEVNULL,
                        stdout=stdout,
                        stderr=stderr,
                        timeout=timeout,
                    ).returncode
                except subprocess.TimeoutExpired:
                    code = 124
                stdout.seek(0)
                stderr.seek(0)
                diagnostic = stderr.read(65536).decode(errors="replace")
                if not marker.is_file() or marker.read_bytes() != b"1":
                    return _failure(f"no dispatch receipt (sandbox exit {code}): {diagnostic}")
                return {
                    "started": True,
                    "code": code,
                    "stdout": stdout.read(65536).decode(errors="replace"),
                    "stderr": diagnostic,
                }
    except (OSError, ValueError) as exc:
        return _failure(str(exc))
