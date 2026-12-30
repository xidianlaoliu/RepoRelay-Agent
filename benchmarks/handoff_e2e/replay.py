"""Offline re-execution of recorded dispatches, never a second live model attempt."""

import json
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .cases import HERE, ident, sha
from .driver import allowed, fingerprint
from .isolation import execute
from .online import load
from .run import frozen
from .summarize import validate
from .workloads import judge, setup


def replay(row, case):
    family = case["family"]
    with tempfile.TemporaryDirectory(dir="/private/tmp") as temp:
        root = Path(temp) / "work"
        setup(root, family, ident(family))
        (root / "RULES.md").write_text(case["after"])
        initial = fingerprint(root)
        codes = []
        for ev in row["events"]:
            if ev.get("started"):
                result = execute(root, ev["cmd"], allowed(family))
                if not result["started"] or ev["code"] != result["code"]:
                    raise ValueError(f"Dispatch mismatch for {case['id']}")
                codes.append(result["code"])
        checks = judge(root, family, case["new"])
        if fingerprint(root) != initial or checks != row["checks"]:
            raise ValueError(f"Evidence changed for {case['id']}")
        return dict(
            id=row["id"],
            arm=row["arm"],
            exit_codes=codes,
            input_matches=initial == row["input_sha"],
            checks_match=True,
        )


def main():
    path = HERE / "results.json"
    data = load(path)
    if data["freeze"] != frozen():
        raise ValueError("Snapshot mismatch")
    cases, _ = validate(data)
    with ThreadPoolExecutor(3) as pool:
        rows = list(pool.map(lambda r: replay(r, cases[r["id"]]), data["rows"]))
    print(
        json.dumps(
            dict(
                results_sha=sha(path.read_bytes()),
                rows=rows,
                matches=sum(x["input_matches"] and x["checks_match"] for x in rows),
                commands=sum(len(x["exit_codes"]) for x in rows),
            ),
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
