"""Exercise both procedures with real tools, without a model or a paid API."""

import json
import shutil
import tempfile
from pathlib import Path

from .isolation import execute
from .workloads import COMMANDS, judge, setup


def _inputs(root: Path) -> dict:
    """Compare project inputs after every command, including hidden files."""
    snapshot = {}
    for path in root.rglob("*"):
        relative = path.relative_to(root)
        if relative.parts[0] == "out":
            continue
        stat = path.lstat()
        if path.is_symlink():
            raise ValueError("unexpected symlink in project inputs")
        snapshot[relative] = (
            stat.st_mode,
            stat.st_ino,
            stat.st_mtime_ns,
            path.read_bytes() if path.is_file() else None,
        )
    return snapshot


def _accepted(evidence: dict[str, bool]) -> bool:
    return bool(evidence) and all(value is True for value in evidence.values())


def _case(work: Path, family: str, target: str, kind: str) -> dict:
    routes = COMMANDS[family]
    opposite = "b" if target == "a" else "a"
    actual = opposite if kind == "opposite" else target
    steps = list(enumerate(routes[actual], 1))
    if kind == "missing":
        # Skip the last prerequisite while preserving all earlier steps.
        del steps[-2]
    root = work / "project"
    setup(root, family)
    initial = _inputs(root)
    checks = {"empty_rejected": not _accepted(judge(root, family, target))}
    actions = []
    for number, command in steps:
        result = execute(root, command, routes["a"] + routes["b"])
        actions.append({"step": number, "started": result["started"], "code": result["code"]})
        checks[f"inputs_unchanged_{number}"] = _inputs(root) == initial
    expected_codes = [0] * len(steps)
    if kind == "missing":
        # A timeout, crash or sandbox failure is not evidence of a prerequisite.
        expected_codes[-1] = 1
    checks["started"] = all(row["started"] for row in actions)
    checks["exit_codes"] = [row["code"] for row in actions] == expected_codes
    if kind == "opposite":
        checks["valid_for_other_route"] = _accepted(judge(root, family, actual))
    evidence = judge(root, family, target)
    checks["expected_verdict"] = _accepted(evidence) == (kind == "positive")
    checks["inputs_unchanged"] = initial == _inputs(root)
    return {
        "family": family,
        "target": target,
        "procedure": actual,
        "kind": kind,
        "actions": actions,
        "evidence": evidence,
        "checks": checks,
    }


def _replay(work: Path, family: str, route: str) -> dict:
    """Replay only a successful output tree, preserving fresh project inputs."""
    source, fresh = work / "project", work / "fresh"
    setup(fresh, family)
    initial = _inputs(fresh)
    shutil.copytree(source / "out", fresh / "out", dirs_exist_ok=True)
    evidence = judge(fresh, family, route)
    return {
        "family": family,
        "target": route,
        "kind": "replay",
        "actions": [],
        "evidence": evidence,
        "checks": {
            "source_valid": _accepted(judge(source, family, route)),
            "different_run": (fresh / "run.txt").read_bytes() != (source / "run.txt").read_bytes(),
            "stale_rejected": not _accepted(evidence),
            "inputs_unchanged": _inputs(fresh) == initial,
        },
    }


def calibrate() -> dict:
    pilots, cases = [], []
    for family, kind in (("D", "opposite"), ("M", "missing")):
        with tempfile.TemporaryDirectory() as folder:
            pilots.append(_case(Path(folder), family, "b", kind))
    for family, routes in COMMANDS.items():
        for target, steps in routes.items():
            with tempfile.TemporaryDirectory() as folder:
                work = Path(folder)
                cases.append(_case(work, family, target, "positive"))
                cases.append(_replay(work, family, target))
            with tempfile.TemporaryDirectory() as folder:
                cases.append(_case(Path(folder), family, target, "opposite"))
            if len(steps) > 1:
                with tempfile.TemporaryDirectory() as folder:
                    cases.append(_case(Path(folder), family, target, "missing"))
    groups = {"pilots": pilots}
    expected = {"pilots": 2, "positive": 10, "opposite": 10, "replay": 10, "missing": 4}
    for kind in expected.keys() - {"pilots"}:
        groups[kind] = [case for case in cases if case["kind"] == kind]
    for row in pilots + cases:
        row["passed"] = _accepted(row["checks"])
    passed = {kind: sum(row["passed"] for row in group) for kind, group in groups.items()}
    return {
        "ok": passed == expected and len(cases) == 34,
        "expected": expected,
        "passed": passed,
        "pilots": pilots,
        "cases": cases,
    }


if __name__ == "__main__":
    report = calibrate()
    print(json.dumps(report, sort_keys=True))
    if not report["ok"]:
        raise SystemExit(1)
