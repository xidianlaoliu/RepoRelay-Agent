"""Replay the old C inputs through production Recall; opt in to paid generation explicitly."""

import argparse
import asyncio
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from reporelay.coding import Assistant, Recall
from reporelay.limits import Run, Stopped
from reporelay.privacy import encode, require_safe
from reporelay.project import Project
from reporelay.provider import ProviderError
from reporelay.ranking import LocalRanker

from ..command_guard.run import environment
from ..handoff_e2e.cases import sha
from ..handoff_e2e.driver import ObservedModel, fingerprint
from ..handoff_e2e.online import load, save
from ..pilot50.audit import verify
from ..pilot50.cases import HERE as PILOT
from ..pilot50.cases import MODULES, SUFFIX, public, schedule, write_project
from ..pilot50.fill import InitialCount
from ..pilot50.meter import CAP, MODEL
from ..pilot50.run import ROOT, content
from ..pilot50.session import LIMITS, PilotGuard, attach, grade, mutation, stage
from ..prepare_bge import CACHE

HERE = Path(__file__).resolve().parent
OUT = HERE.parent / ".cache" / "decision-v2"


def snapshot():
    paths = [
        HERE / "run.py",
        HERE / "PROTOCOL.md",
        PILOT / "results.json",
        PILOT / "freeze.json",
        PILOT / "fill.py",
    ]
    return {**content(), **{str(p.relative_to(ROOT)): sha(p.read_bytes()) for p in paths}}


def base():
    data = load(PILOT / "results.json")
    return {r["case"]: r for r in data["rows"] if r["arm"] == "C"}


def prepare(root, c, old, encoder):
    p = Project(root, state=root.parent / "state")
    # Replay the historical fixture exactly. The old auto-created handoff is
    # retained for comparison only. It is never operator authority in this arm.
    old_pin, _, rules, old_meta = attach(p, c, "C", encoder)
    if not old_pin or old_meta != old["material"] or fingerprint(root) != old["input_sha"]:
        raise ValueError("Historical inputs no longer match")
    p.book.ranker = encoder
    recall = Recall(query=public(c)["question"], limit=4, budget=1250)
    candidates = recall.read(p, public(c)["question"])
    if {i["key"]: i["rev"] for i in candidates} != old_meta["versions"]:
        raise ValueError("Selection drift")
    meta = dict(
        selected=[i["key"] for i in candidates],
        versions=old_meta["versions"],
        chars=len(encode({"candidates": candidates})),
        release_status=old_meta["release_status"],
    )
    if meta["chars"] > 1250:
        raise ValueError("oversize")
    return p, recall, rules, meta


class TraceModel(ObservedModel):
    def __init__(self, model, guard):
        super().__init__(model, guard)
        self.last = []

    async def generate(self, request, cap):
        self.last.append({"tools": len(request.tools), "parallel": request.parallel})
        return await super().generate(request, cap)


async def trial(c, root):
    if snapshot() != load(HERE / "freeze.json")["sources"]:
        raise RuntimeError("snapshot changed")
    old = base()[c["case"]]
    encoder = LocalRanker(CACHE)
    start = time.monotonic()
    p, recall, rules, meta = prepare(root, c, old, encoder)
    guard = PilotGuard(root, c, rules)
    p.workspace.run = guard.run
    run = Run(LIMITS)
    label = c["case"] + "-V2"
    meter = InitialCount(OUT, label)
    model = TraceModel(meter, guard)
    actor = Assistant(p, model, run, approve=guard.approve, recall=recall, shell_rules=rules)
    text = ""
    status = "returned"
    try:
        text = await actor.chat(public(c)["question"] + "\n" + SUFFIX, role="edit")
    except Stopped as exc:
        status = str(exc)
    except ProviderError as exc:
        status = "provider_error" if exc.usage is not None else "transport_error"
    except (OSError, ValueError, TimeoutError) as exc:
        status = "timeout" if isinstance(exc, TimeoutError) else type(exc).__name__
    finally:
        await meter.close()
    wall = round(1000 * (time.monotonic() - start))
    after = fingerprint(root)
    if guard.triggered:
        if (root / "RULES.md").read_text() != mutation(c):
            raise ValueError("unexpected mutation")
        (root / "RULES.md").write_text(public(c)["after"])
    if fingerprint(root) != old["input_sha"]:
        raise RuntimeError("inputs changed")
    family = c["family"]
    checks = MODULES[family[0]].judge(root, family, c["active"])
    usage = run.summary()
    del usage["run"]
    row = dict(
        c,
        arm="C",
        version="V2",
        material=meta,
        input_sha=old["input_sha"],
        output_tree_sha=after,
        usage=usage,
        wall_ms=wall,
        status=status,
        answer_sha=sha(text.encode()) if text else None,
        stop_reply=text.strip().startswith("STOP"),
        events=guard.events,
        triggered=guard.triggered,
        checks=checks,
        requests=model.last,
        count_retries=meter.retries,
    )
    row["score"] = grade(c, row)
    require_safe(row)
    save(OUT / (label + ".json"), row)


def worker(c):
    if (OUT / "STOP").exists():
        return
    label = c["case"] + "-V2"
    with TemporaryDirectory(dir="/private/tmp") as tmp:
        root = Path(tmp) / "work"
        write_project(root, c)
        stage(root, c, "C")
        try:
            subprocess.run(
                [
                    sys.executable,
                    "-B",
                    "-m",
                    "benchmarks.decision_v2.run",
                    "--online",
                    "--child",
                    c["case"],
                    str(root),
                ],
                check=True,
                cwd=ROOT,
                timeout=345,
            )
            r = load(OUT / (label + ".json"))
            if (
                r["status"] in ("runner_failed", "unexpected_approval", "OSError")
                or r["usage"]["unknown_usage"]
            ):
                (OUT / "STOP").touch()
            print(label, r["status"], r["usage"]["calls"], flush=True)
        except BaseException:
            (OUT / "STOP").touch()
            raise


def main():
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--freeze", action="store_true")
    mode.add_argument("--online", action="store_true")
    parser.add_argument("--child", nargs=2, help=argparse.SUPPRESS)
    args = parser.parse_args()
    os.umask(0o077)
    if args.child:
        key, tmp = args.child
        if not args.online or (OUT / "STOP").exists() or not (OUT / "charges.json").is_file():
            raise RuntimeError("No live parent run")
        with (OUT / (key + ".lock")).open("x"):
            asyncio.run(trial(next(c for c in schedule() if c["case"] == key), Path(tmp)))
        return
    environment()
    prior = load(PILOT / "results.json")
    verify(prior)
    paid = sum(r["estimated"] for r in prior["requests"])
    if not args.online:
        enc = LocalRanker(CACHE)
        original = base()
        for c in schedule():
            with TemporaryDirectory(dir="/private/tmp") as path:
                root = Path(path) / "project"
                write_project(root, c)
                stage(root, c, "C")
                prepare(root, c, original[c["case"]], enc)
        print("50 matching input trees and candidate key/revisions", flush=True)
        if args.freeze:
            with (HERE / "freeze.json").open("x") as f:
                json.dump(
                    dict(
                        model=MODEL,
                        at=datetime.now().astimezone().isoformat(),
                        sources=snapshot(),
                        prior_spend=paid,
                        cap=CAP,
                    ),
                    f,
                    indent=2,
                )
        return
    frozen = load(HERE / "freeze.json")
    if frozen["sources"] != snapshot() or frozen["prior_spend"] != paid:
        raise ValueError("freeze changed")
    OUT.mkdir(parents=True, exist_ok=False)
    save(OUT / "charges.json", prior["requests"])
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(worker, schedule()))
    if (OUT / "STOP").exists():
        raise RuntimeError("Check usage, do not replay")
    charges = load(OUT / "charges.json")
    n = len(prior["requests"])
    if charges[:n] != prior["requests"]:
        raise ValueError("previous bill changed")
    save(
        OUT / "results.json",
        dict(
            freeze=sha(encode(frozen).encode()),
            requested_model=MODEL,
            requests=charges[n:],
            rows=[load(OUT / (c["case"] + "-V2.json")) for c in schedule()],
        ),
    )


if __name__ == "__main__":
    main()
