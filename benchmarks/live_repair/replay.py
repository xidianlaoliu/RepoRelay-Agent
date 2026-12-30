"""Re-grade captured diffs against a pristine, hash-pinned checkout. No model calls."""

import argparse
import json
import subprocess
import tempfile
from pathlib import Path

from .fixture import DEFAULT, extract, precheck, verify
from .judge import CASES, HERE, check

RAW = HERE.parent / "results" / "live_repair.json"
REPLAY = HERE.parent / "results" / "live_repair_replay.json"


def replay(root, raw):
    results = {}
    for c in CASES:
        key = c["id"]
        original = precheck(root, c)
        if original != raw["pre"][key]:
            raise ValueError(f"base result changed: {key}")
        results[key] = {"base": original}
        for row in raw["rows"]:
            if row["task"] != key:
                continue
            arm = row["arm"]
            if arm not in ("direct", "handoff", "review") or arm in results[key]:
                raise ValueError("unexpected trial")
            with tempfile.TemporaryDirectory(dir="/private/tmp") as d:
                folder = Path(d) / "code"
                extract(root, c, folder)
                patch = root / "private-patches" / f"{key}-{arm}.diff"
                verify(patch, row["patch_sha"])
                if patch.stat().st_size:
                    subprocess.run(
                        ["git", "apply", "--whitespace=nowarn", "--include=" + c["target"], "-"],
                        cwd=folder,
                        input=patch.read_bytes(),
                        check=True,
                    )
                verify(folder / c["target"], row["after_sha"])
                observed = check(c, folder, root / "py39")
                if observed != row["postcheck"]:
                    raise ValueError(f"replay mismatch: {key} {arm}")
                results[key][arm] = observed
        if len(results[key]) != 4:
            raise ValueError(f"missing trials for {key}")
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=DEFAULT)
    parser.add_argument("--raw", type=Path, default=RAW)
    parser.add_argument("--out", type=Path, default=REPLAY)
    args = parser.parse_args()
    summary = replay(args.root.resolve(), json.loads(args.raw.read_bytes()))
    args.out.write_text(json.dumps(summary, indent=2) + "\n")
    print(
        "Verified candidate origins, hashes and test outcomes for all 4 bases and 12 submissions."
    )
