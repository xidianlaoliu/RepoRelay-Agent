"""Run the actual upstream pytest nodes in a confined, networkless process."""

import json
import subprocess
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
CASES = json.loads((HERE / "cases.json").read_text())
# The driver runs in the child. Check the package origin before and after pytest.
DRIVER = """
import os,sys,resource
resource.setrlimit(resource.RLIMIT_CPU,(18,20))
resource.setrlimit(resource.RLIMIT_FSIZE,(8388608,8388608))
sys.path[:0]=[os.path.realpath("src"),os.getcwd(),sys.argv[1]]
import pytest
pkg=sys.argv[2]
def check_origin():
    if not os.path.realpath(__import__(pkg).__file__).startswith(os.getcwd()+os.sep):
        raise RuntimeError("wrong package origin")
check_origin()
status=pytest.main(sys.argv[4:])
target=os.path.realpath(sys.argv[3])
if not any(os.path.realpath(getattr(m,"__file__",None) or "")==target for m in tuple(sys.modules.values())):
    raise RuntimeError("candidate module not loaded")
check_origin()
raise SystemExit(status)
"""


def check(case, base, env, *, verbose=False):
    project = base.resolve()
    python = Path(
        "/Library/Developer/CommandLineTools/Library/Frameworks/Python3.framework/Versions/3.9/bin/python3.9"
    ).resolve()
    site = (env / "lib/python3.9/site-packages").resolve(strict=True)
    package = {
        "pallets/flask": "flask",
        "pytest-dev/pytest": "pytest",
        "sphinx-doc/sphinx": "sphinx",
    }[case["repo"]]
    tests = case["fail"] + case["keep"]
    with tempfile.TemporaryDirectory() as d:
        scratch = Path(d).resolve()
        params = {
            "PYTHON": python,
            "PREFIX": python.parent.parent,
            "PACKAGES": site,
            "PROJECT": project,
            "PARENT": project.parent,
            "TEST": scratch,
        }
        cmd = [
            "/usr/bin/sandbox-exec",
            *[v for k, p in params.items() for v in ("-D", f"{k}={p}")],
            "-f",
            str(HERE / "judge.sb"),
            str(python),
            "-I",
            "-S",
            "-B",
            "-c",
            DRIVER,
            str(site),
            package,
            case["target"],
            "-v",
            "--color=no",
            "-p",
            "no:cacheprovider",
            "--disable-warnings",
            "-o",
            "filterwarnings=",
            "-o",
            "addopts=",
            "--tb=short",
            *tests,
        ]
        if package == "pytest":
            cmd.extend(["-p", "pytester"])
        with tempfile.TemporaryFile() as transcript:
            try:
                result = subprocess.run(
                    cmd,
                    env={
                        "HOME": str(scratch),
                        "TMPDIR": str(scratch),
                        "PATH": "/usr/bin:/bin",
                        "LANG": "C",
                        "LC_ALL": "en_US.UTF-8",
                        "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
                    },
                    cwd=project,
                    stdin=subprocess.DEVNULL,
                    stdout=transcript,
                    stderr=subprocess.STDOUT,
                    timeout=40,
                )
            except subprocess.TimeoutExpired:
                return {
                    "exit": 124,
                    "tests": {node: "TIMEOUT" for node in tests},
                    "repaired": False,
                }
            transcript.seek(0)
            output = transcript.read(8 * 1024 * 1024).decode(errors="replace")
        if verbose:
            print(case["id"], result.returncode, output[-1050:])
        statuses = {}
        for node in tests:
            states = [
                line[len(node) + 1 :].split()[0]
                for line in output.splitlines()
                if line.startswith(node + " ") and line[len(node) + 1 :].strip()
            ]
            statuses[node] = (
                states[0]
                if len(states) == 1 and states[0] in ("PASSED", "FAILED", "ERROR", "SKIPPED")
                else "UNKNOWN"
            )
        return {
            "exit": result.returncode,
            "tests": statuses,
            "repaired": result.returncode == 0 and all(v == "PASSED" for v in statuses.values()),
        }
