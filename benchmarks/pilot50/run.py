"""Run the predeclared pilot in fresh processes. Network generation is opt-in."""

import argparse
import asyncio
import dataclasses
import itertools
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from importlib.metadata import version
from pathlib import Path

from reporelay.privacy import encode
from reporelay.project import Project
from reporelay.ranking import LocalRanker

from ..command_guard.run import environment
from ..handoff_e2e.cases import sha
from ..handoff_e2e.driver import fingerprint
from ..handoff_e2e.online import load, save
from ..prepare_bge import CACHE, REVISION
from .cases import HERE, manifest, schedule, write_project
from .meter import CAP, MODEL, Meter
from .session import LIMITS, attach, episode, stage

ROOT = HERE.parents[1]
OUTPUT = HERE.parent / ".cache" / "pilot50"


def content():
    files = sorted((ROOT / "src/reporelay").rglob("*.py"))
    files += [
        HERE / x
        for x in (
            "__init__.py",
            "build.py",
            "data.py",
            "ops.py",
            "calibrate.py",
            "calibration.json",
            "ablate.py",
            "control.json",
            "cases.py",
            "cases.json",
            "meter.py",
            "session.py",
            "run.py",
            "PROTOCOL.md",
            "report.py",
        )
    ]
    files += [
        ROOT / "uv.lock",
        HERE.parent / "prepare_bge.py",
        HERE.parent / "command_guard" / "run.py",
    ]
    files += [
        HERE.parent / "handoff_e2e" / name
        for name in [
            "driver.py",
            "cases.py",
            "online.py",
            "memory.py",
            "workloads.py",
            "isolation.py",
            "isolation.sb",
            "tools.lock",
        ]
    ]
    return {str(p.relative_to(ROOT)): sha(p.read_bytes()) for p in files}


def verify():
    snap = load(HERE / "freeze.json")
    if content() != snap["sources"] or snap["model"] != MODEL or snap["cap"] != CAP:
        raise ValueError("frozen code changed")
    return sha(encode(snap).encode())


def preflight(folder):
    encoder = LocalRanker(CACHE)
    rows = []
    for c in schedule():
        hashes = set()
        for arm in c["order"]:
            with tempfile.TemporaryDirectory(dir="/private/tmp") as tmp:
                root = Path(tmp) / "work"
                shutil.copytree(folder / c["family"], root)
                stage(root, c, arm)
                hashes.add(fingerprint(root))
                project = Project(root, state=root.parent / "state")
                pin, _, bindings, meta = attach(project, c, arm, encoder)
                if pin:
                    pin.check()
                if arm == "C" and (not pin or not bindings):
                    raise ValueError("missing binding")
                if arm != "A" and (meta["release_status"] == "expired") != (c["now"] == 110):
                    raise ValueError("unexpected ledger cutoff")
        if len(hashes) != 1:
            raise ValueError("input mismatch")
        rows.append(dict(case=c["case"], sha=hashes.pop()))
    return rows


async def child(label, root):
    key, arm = label.split("-")
    c = next(i for i in schedule() if i["case"] == key)
    if verify() != load(OUTPUT / "run.json")["freeze"] or (OUTPUT / "STOP").exists():
        raise ValueError("preconditions")
    if fingerprint(root) != load(HERE / "freeze.json")["trees"][key]:
        raise ValueError("wrong source tree")
    encoder = LocalRanker(CACHE) if arm != "A" else None
    meter = Meter(OUTPUT, label)
    try:
        record = await episode(root, c, arm, meter, encoder)
        save(OUTPUT / (label + ".json"), record)
    finally:
        await meter.close()


def run_case(c, folder):
    for arm in c["order"]:
        if (OUTPUT / "STOP").exists():
            return
        label = c["case"] + "-" + arm
        target = OUTPUT / (label + ".json")
        if target.exists():
            continue
        with tempfile.TemporaryDirectory(dir="/private/tmp") as tmp:
            root = Path(tmp) / "work"
            shutil.copytree(folder / c["family"], root)
            stage(root, c, arm)
            try:
                with (OUTPUT / (label + ".lock")).open("x"):
                    subprocess.run(
                        [
                            sys.executable,
                            "-B",
                            "-m",
                            "benchmarks.pilot50.run",
                            "--online",
                            "--child",
                            label,
                            str(root),
                        ],
                        cwd=ROOT,
                        check=True,
                        timeout=325,
                    )
                r = load(target)
                if (
                    r["status"] in ("runner_failed", "unexpected_approval", "OSError")
                    or r["usage"]["unknown_usage"]
                ):
                    (OUTPUT / "STOP").touch()
                print(label, r["status"], r["usage"]["calls"], flush=True)
            except BaseException:
                (OUTPUT / "STOP").touch()
                raise


def main():
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--freeze", action="store_true")
    mode.add_argument("--online", action="store_true")
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--child", nargs=2, help=argparse.SUPPRESS)
    args = parser.parse_args()
    os.umask(0o077)
    if args.child:
        if not args.online:
            raise ValueError("payment flag required")
        asyncio.run(child(args.child[0], Path(args.child[1])))
        return
    environment()
    if load(HERE / "cases.json") != json.loads(encode(manifest())):
        raise ValueError("manifest mismatch")
    cal = load(HERE / "calibration.json")
    if not cal["ok"] or len(cal["rows"]) != 50:
        raise ValueError("uncalibrated")
    with tempfile.TemporaryDirectory(dir="/private/tmp") as tmp:
        folder = Path(tmp)
        for family in sorted({r["family"] for r in schedule()}):
            write_project(folder / family, dict(family=family))
        if not args.online:
            rows = preflight(folder)
            print(len(rows) * 3, "checked, no paid calls", flush=True)
            if args.freeze:
                obj = dict(
                    model=MODEL,
                    cap=CAP,
                    limits=dataclasses.asdict(LIMITS),
                    sources=content(),
                    base=subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
                    at=datetime.now().astimezone().isoformat(),
                    bge=REVISION,
                    versions={
                        k: version(k)
                        for k in ["openai", "numpy", "onnxruntime", "tokenizers", "pydantic"]
                    },
                    os=[
                        platform.system(),
                        platform.release(),
                        platform.machine(),
                        platform.python_version(),
                    ],
                    trees={r["case"]: r["sha"] for r in rows},
                )
                with (HERE / "freeze.json").open("x") as out:
                    print(json.dumps(obj, indent=2), file=out)
                print(verify(), flush=True)
            return
        stamp = verify()
        if not args.resume:
            OUTPUT.mkdir(parents=True, exist_ok=False)
            save(
                OUTPUT / "run.json",
                dict(freeze=stamp, start=datetime.now().astimezone().isoformat()),
            )
        elif stamp != load(OUTPUT / "run.json")["freeze"] or (OUTPUT / "STOP").exists():
            raise RuntimeError("Do not replay previously billed work")
        with ThreadPoolExecutor(max_workers=5) as pool:
            for split in ("dev", "holdout"):
                cases = [r for r in schedule() if r["split"] == split]
                list(pool.map(run_case, cases, itertools.repeat(folder)))
                if (OUTPUT / "STOP").exists():
                    raise RuntimeError("Inspect the ledger before any further activity")
        data = dict(
            requested_model=MODEL,
            freeze=stamp,
            requests=load(OUTPUT / "charges.json"),
            rows=[
                load(OUTPUT / (c["case"] + "-" + arm + ".json"))
                for c in schedule()
                for arm in c["order"]
            ],
        )
        save(OUTPUT / "results.json", data)


if __name__ == "__main__":
    main()
