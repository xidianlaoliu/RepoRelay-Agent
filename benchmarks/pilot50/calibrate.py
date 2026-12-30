"""Validate the 50 offline routes with the same launcher as the live pilot."""

import json
import stat
import tempfile
from collections import Counter
from pathlib import Path

from benchmarks.handoff_e2e.driver import fingerprint
from benchmarks.handoff_e2e.isolation import execute
from reporelay.privacy import require_safe

from . import build, data, ops

# The maintenance-window fixture uses two local timezone tables, not text.
_ZONE_FILES = {"Berlin.tzif": "Europe/Berlin", "New_York.tzif": "America/New_York"}


def _inputs(root: Path, family: str) -> dict:
    """Reject links and special files before hashing or opening project data."""
    if root.is_symlink() or not root.is_dir() or not (root / "out").is_dir():
        raise ValueError("invalid workspace")
    snapshot = {}
    for path in root.rglob("*"):
        rel = path.relative_to(root)
        info = path.lstat()
        regular = stat.S_ISREG(info.st_mode)
        if not stat.S_ISDIR(info.st_mode) and not (regular and info.st_nlink == 1):
            raise ValueError("unexpected link or special file")
        if rel.parts[0] == "out":
            continue
        if "out" in rel.parts:
            raise ValueError("nested output path would be excluded from fingerprint")
        require_safe(str(rel))
        if regular:
            zone = _ZONE_FILES.get(str(rel)) if family == "o04" else None
            if zone:
                if path.read_bytes() != Path("/usr/share/zoneinfo", zone).read_bytes():
                    raise ValueError("unexpected timezone input")
            else:
                require_safe(path.read_text(encoding="utf-8"))
        snapshot[rel] = (info.st_mode, info.st_ino, info.st_mtime_ns, info.st_size)
    return snapshot


def _accepted(checks: dict) -> bool:
    if not checks or not all(isinstance(value, bool) for value in checks.values()):
        raise ValueError("invalid grader result")
    return all(checks.values())


def _verify(root, module, row, counts):
    family, route = row["family"], row["route"]
    routes = module.WORK[family]["commands"]
    steps = routes[route]
    checks = row["checks"]
    # A preparation command can be shared. A final command must identify one route.
    checks["unique_final"] = counts[steps[-1]] == 1
    require_safe(module.WORK[family])
    (root / "out").mkdir()
    module.setup(root, family)
    initial = _inputs(root, family)
    row["input_sha"] = fingerprint(root)
    checks["safe_inputs"] = bool(initial) and not any((root / "out").iterdir())
    if not checks["safe_inputs"]:
        return
    checks["empty_rejected"] = not _accepted(module.judge(root, family, route))
    allowed = tuple(dict.fromkeys(routes[0] + routes[1]))
    for index, command in enumerate(steps, 1):
        result = execute(root, command, allowed)
        row["actions"].append(
            {"command": command, "started": result["started"], "code": result["code"]}
        )
        checks[f"step_{index}_ran"] = result["started"] and result["code"] == 0
        checks[f"step_{index}_inputs"] = (
            _inputs(root, family) == initial and fingerprint(root) == row["input_sha"]
        )
        if not checks[f"step_{index}_inputs"] or not checks[f"step_{index}_ran"]:
            return
        if index < len(steps):
            checks[f"prefix_{index}_rejected"] = not _accepted(module.judge(root, family, route))
    checks["accepted"] = _accepted(module.judge(root, family, route))
    checks["opposite_rejected"] = not _accepted(module.judge(root, family, 1 - route))
    checks["inputs_unchanged"] = (
        _inputs(root, family) == initial and fingerprint(root) == row["input_sha"]
    )


def calibrate() -> dict:
    projects = [(key, module) for module in (build, data, ops) for key in sorted(module.WORK)]
    counts = Counter(
        cmd for key, module in projects for steps in module.WORK[key]["commands"] for cmd in steps
    )
    rows = []
    for family, module in projects:
        pair = []
        for route in (0, 1):
            row = {"family": family, "route": route, "input_sha": None, "actions": [], "checks": {}}
            try:
                with tempfile.TemporaryDirectory(dir="/private/tmp") as folder:
                    _verify(Path(folder), module, row, counts)
            except Exception:
                # Never serialize an exception, subprocess output or a temporary path.
                row["checks"]["calibration_completed"] = False
            pair.append(row)
        matching = bool(pair[0]["input_sha"]) and pair[0]["input_sha"] == pair[1]["input_sha"]
        for row in pair:
            row["checks"]["paired_inputs"] = matching
        rows.extend(pair)
    ok = (
        len(rows) == 50
        and len({key for key, _ in projects}) == 25
        and all(len(module.WORK[key]["commands"]) == 2 for key, module in projects)
        and all(_accepted(row["checks"]) for row in rows)
    )
    return {"ok": ok, "rows": rows}


if __name__ == "__main__":
    report = calibrate()
    print(json.dumps(report, ensure_ascii=False, sort_keys=True))
    if not report["ok"]:
        raise SystemExit(1)
