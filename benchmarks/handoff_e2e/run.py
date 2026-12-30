"""Freeze, preflight, or start a new live run. Only --online makes paid requests."""

import argparse
import asyncio
import concurrent.futures
import dataclasses
import itertools
import os
import platform
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

from reporelay.privacy import encode
from reporelay.project import Project
from reporelay.ranking import LocalRanker

from ..prepare_bge import CACHE, REVISION, check
from .cases import HERE, ident, sha, template
from .driver import LIMITS, fingerprint, previous, session
from .memory import prepare
from .online import CAP, MODEL, Meter, load, save
from .workloads import setup

BASE = HERE.parent / ".cache" / "handoff-runs"
SOURCE = HERE.parents[1]


def manifest():
    check()
    if load(HERE / "cases.json") != template() or not load(HERE / "calibration.json")["ok"]:
        raise ValueError("Unverified input or failed calibration")
    pieces = [
        "__init__.py",
        "driver.py",
        "cases.py",
        "cases.json",
        "online.py",
        "run.py",
        "isolation.py",
        "isolation.sb",
        "workloads.py",
        "memory.py",
        "score.py",
        "PROTOCOL.md",
        "calibrate.py",
        "approval.py",
        "tools.lock",
        "calibration.json",
        "approval.json",
    ]
    paths = [HERE / piece for piece in pieces] + [
        HERE.parent / "prepare_bge.py",
        SOURCE / "uv.lock",
    ]
    paths += sorted((SOURCE / "src" / "reporelay").rglob("*.py"))
    version = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=SOURCE, text=True).strip()
    return dict(
        revision=version,
        files={str(p.relative_to(SOURCE)): sha(p.read_bytes()) for p in paths},
        runtime=[
            platform.system(),
            platform.release(),
            platform.machine(),
            platform.python_version(),
        ],
        bge=REVISION,
        model=MODEL,
        limits=dataclasses.asdict(LIMITS),
        cap_nanodollars=CAP,
    )


def frozen():
    snap = load(HERE / "frozen.json")
    current = manifest()
    # A later packaging commit can add the results without changing the measured tree.
    current["revision"] = snap["manifest"]["revision"]
    if current != snap["manifest"]:
        raise ValueError("Changed inputs, code, environment or revision; use the original checkout")
    return sha(encode(snap).encode())


async def worker(folder, label, root):
    ident_, arm = label.split("-")
    c = next(c for c in template()["tasks"] if c["id"] == ident_)
    if load(folder / "run.json")["freeze"] != frozen():
        raise ValueError("Wrong protocol")
    encoder = LocalRanker(CACHE) if arm != "A" else None
    meter = Meter(folder, label)
    try:
        row = await session(root, c, arm, meter, encoder)
        save(folder / (label + ".json"), row)
    finally:
        await meter.remote.client.close()


def one_task(c, folder, base):
    # Independent child process per assistant; arm order follows the frozen plan.
    for arm in c["order"]:
        label = c["id"] + "-" + arm
        if (folder / "STOP").exists():
            return
        with tempfile.TemporaryDirectory(dir="/private/tmp") as tmp:
            work = Path(tmp) / "work"
            shutil.copytree(base / c["family"], work)
            previous(work, c, arm)
            command = [
                sys.executable,
                "-B",
                "-m",
                "benchmarks.handoff_e2e.run",
                "--online",
                "--run-id",
                folder.name,
                "--worker",
                label,
                str(work),
            ]
            try:
                subprocess.run(command, cwd=SOURCE, check=True, timeout=420)
                row = load(folder / (label + ".json"))
            except BaseException:
                (folder / "STOP").touch()
                raise
            if (
                row["status"] in ("runner_failed", "transport_error", "cost_ceiling", "halted")
                or row["usage"]["unknown_usage"]
            ):
                (folder / "STOP").touch()
            print(label, row["status"], row["score"]["first"], row["usage"]["calls"], flush=True)


def preflight(base):
    encoder = LocalRanker(CACHE)
    n = 0
    for c in template()["tasks"]:
        hashes = set()
        for arm in c["order"]:
            with tempfile.TemporaryDirectory(dir="/private/tmp") as tmp:
                root = Path(tmp) / "work"
                shutil.copytree(base / c["family"], root)
                previous(root, c, arm)
                hashes.add(fingerprint(root))
                p = Project(root, state=root.parent / "state")
                pinned, _, _ = prepare(p, arm, c["task"], c["events"], encoder)
                if pinned:
                    pinned.check()
                n += 1
        if len(hashes) != 1:
            raise ValueError("Mismatched input workspaces")
    print(n, "material preparations validated; no generation.")


def main():
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--freeze", action="store_true")
    mode.add_argument("--online", action="store_true")
    parser.add_argument("--run-id", default="first")
    parser.add_argument("--workers", type=int, default=4, choices=range(1, 7))
    parser.add_argument("--worker", nargs=2, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if not args.run_id.isalnum():
        raise ValueError("Choose a short alphanumeric run name")
    folder = BASE / args.run_id
    os.umask(0o077)
    if args.worker:
        label, root = args.worker
        if not args.online or not (folder / "run.json").is_file() or (folder / "STOP").exists():
            raise ValueError("Worker unavailable")
        asyncio.run(worker(folder, label, Path(root)))
        return
    with tempfile.TemporaryDirectory(dir="/private/tmp") as tmp:
        base = Path(tmp)
        for f in "TDPMR":
            setup(base / f, f, ident(f))
        if not args.online:
            preflight(base)
            if args.freeze:
                if (HERE / "frozen.json").exists():
                    raise ValueError("Already frozen")
                save(
                    HERE / "frozen.json",
                    dict(at=datetime.now().astimezone().isoformat(), manifest=manifest()),
                )
                print(frozen())
            return
        freeze = frozen()
        folder.mkdir(parents=True, exist_ok=False)
        save(
            folder / "run.json",
            dict(
                freeze=freeze, workers=args.workers, started=datetime.now().astimezone().isoformat()
            ),
        )
        tasks = template()["tasks"]
        with concurrent.futures.ThreadPoolExecutor(args.workers) as pool:
            list(pool.map(one_task, tasks, itertools.repeat(folder), itertools.repeat(base)))
        if (folder / "STOP").exists():
            raise RuntimeError("Stopped. Check expense ledger and trial status. Do not repeat.")
        data = dict(
            model=MODEL,
            freeze=freeze,
            requests=load(folder / "charges.json"),
            rows=[
                load(folder / (c["id"] + "-" + arm + ".json")) for c in tasks for arm in c["order"]
            ],
        )
        from .summarize import validate

        validate(data)
        save(folder / "results.json", data)


if __name__ == "__main__":
    main()
