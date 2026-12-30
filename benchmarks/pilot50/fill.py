"""Supplement only sessions where the first input count failed before ANY generation.
Always leave the original run intact. Same ledger, same budgets, one first-generation
session per missing cell. This is a supplemental analysis, never an improved-best score.
"""

import argparse
import asyncio
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from reporelay.provider import ProviderError
from reporelay.ranking import LocalRanker

from ..handoff_e2e.driver import fingerprint
from ..handoff_e2e.online import load, save
from ..prepare_bge import CACHE
from .cases import schedule, write_project
from .meter import Meter
from .run import OUTPUT, verify
from .session import episode, stage


def empty(r, requests):
    u = r["usage"]
    return (
        r["status"] == "transport_error"
        and not r["events"]
        and not r["answer_sha"]
        and r["score"]["indeterminate"]
        and u["counts"] == u["calls"] == 1
        and not any(u[k] for k in ("unknown_usage", "tools", "known_input", "known_output"))
        and not any(q["trial"] == label(r) for q in requests)
    )


def label(r):
    return r["case"] + "-" + r["arm"]


class InitialCount(Meter):
    """Only retry the very first, non-generating token count; never retry generation."""

    retries = 0

    async def count(self, request):
        while True:
            try:
                return await super().count(request)
            except ProviderError:
                if self.index or self.retries >= 2:
                    raise
                self.retries += 1
                await asyncio.sleep(self.retries)


async def run_one(r, root):
    if fingerprint(root) != r["input_sha"]:
        raise ValueError("New input")
    enc = LocalRanker(CACHE) if r["arm"] != "A" else None
    client = InitialCount(OUTPUT, label(r))
    try:
        trial = await episode(
            root,
            next(c for c in schedule() if c["case"] == r["case"] and c["goal"] == r["goal"]),
            r["arm"],
            client,
            enc,
        )
        trial["extra_counts"] = client.retries
        return trial
    finally:
        await client.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--online", action="store_true", required=True)
    parser.add_argument("--worker", nargs=2, help=argparse.SUPPRESS)
    args = parser.parse_args()
    os.umask(0o077)
    original = load(OUTPUT / "results.json")
    if original["freeze"] != verify() or (OUTPUT / "STOP").exists():
        raise ValueError("Unresolved run")
    path = OUTPUT / "supplement"
    gaps = {label(r): r for r in original["rows"] if empty(r, original["requests"])}
    if args.worker:
        key, root = args.worker
        r = gaps[key]
        if not empty(r, load(OUTPUT / "charges.json")):
            raise ValueError("trial already billed")
        with (path / (key + ".lock")).open("x"):
            result = asyncio.run(run_one(r, Path(root)))
            if result["material"] != r["material"]:
                raise ValueError("retrieval changed")
            save(path / (key + ".json"), result)
        return
    path.mkdir(exist_ok=False)
    for key, r in gaps.items():
        if (OUTPUT / "STOP").exists():
            raise RuntimeError("Unresolved usage")
        with tempfile.TemporaryDirectory(dir="/private/tmp") as folder:
            root = Path(folder) / "work"
            write_project(root, r)
            stage(root, r, r["arm"])
            subprocess.run(
                [
                    sys.executable,
                    "-B",
                    "-m",
                    "benchmarks.pilot50.fill",
                    "--online",
                    "--worker",
                    key,
                    str(root),
                ],
                check=True,
                timeout=325,
            )
        print(key, load(path / (key + ".json"))["status"], flush=True)
    if (OUTPUT / "STOP").exists():
        raise RuntimeError("Inspect usage")
    rows = [load(path / (label(r) + ".json")) if label(r) in gaps else r for r in original["rows"]]
    save(path / "results.json", dict(original, rows=rows, requests=load(OUTPUT / "charges.json")))


if __name__ == "__main__":
    main()
