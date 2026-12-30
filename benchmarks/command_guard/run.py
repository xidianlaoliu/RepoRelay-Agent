"""Replay a fixed command inside the original macOS confinement. No generation or network."""

import argparse
import asyncio
import json
import platform
import shlex
import shutil
from importlib.metadata import distributions, version
from pathlib import Path
from tempfile import TemporaryDirectory

from reporelay.coding import Assistant, Shell
from reporelay.context import Context
from reporelay.limits import Run, Stopped
from reporelay.privacy import encode
from reporelay.project import Project
from reporelay.provider import Action
from reporelay.ranking import LocalRanker

from ..handoff_e2e.cases import ident, sha
from ..handoff_e2e.driver import Guard, fingerprint, previous
from ..handoff_e2e.isolation import VENV
from ..handoff_e2e.memory import prepare
from ..handoff_e2e.workloads import judge, setup
from ..prepare_bge import CACHE, REVISION, check
from .protocol import HERE, PRIOR, inputs, proposal, revised, schedule, targets


def publish(book, family):
    rules = {}
    facts = {r["key"]: r for r in book.list_current() if r["status"] == "ok"}
    for command, suffix in targets(family).items():
        key, group = "route_" + suffix, "action_" + suffix
        draft = book.prepare([key])
        members = {key, "release", "setup_" + suffix}
        if (
            command not in facts[key]["text"]
            or draft["members"] != {k: facts[k]["rev"] for k in members}
            or not all(facts[k]["evidence"] for k in members)
        ):
            raise ValueError("Missing public command evidence or dependency")
        rev = book.publish(group, [key], token=draft["token"], expected=0)
        rules[command] = (group, rev)
    return rules


async def trial(root, case, history, arm, change, encoder):
    family = case["family"]
    previous(root, case, "C")
    project = Project(root, state=root.parent / "state")
    pinned, _, meta = prepare(project, "C", case["task"], case["events"], encoder)
    if not pinned or meta != history["material"] or fingerprint(root) != history["input_sha"]:
        raise ValueError(f"Original workspace or retrieval changed: {case['id']}")
    rules = publish(project.book, family)
    command = proposal(history, family, change)
    if arm == "reauthorized":
        # An explicit new request, never a retry of a rejected combined request.
        pinned = None
    options = {} if arm == "original" else {"shell_rules": rules}
    rule = options.get("shell_rules", {}).get(command)
    text = revised(case, command, change)
    file = root / "RULES.md"

    def mutate():
        if file.read_text() != case["after"]:
            raise ValueError("Unexpected pre-approval change")
        if text != case["after"]:
            file.write_text(text)

    guard = Guard(root, family, mutate)
    project.workspace.run = guard.run
    prompt = "执行 Shell（非沙箱）\n" + shlex.join(["/bin/sh", "-c", command])

    async def approve(detail):
        suffix = "\n命令依据：" + encode(rule) if rule else ""
        if detail != prompt + suffix or guard.mutate is None:
            raise ValueError("Unexpected or repeated approval")
        return await guard.approve(prompt)

    assistant = Assistant(project, None, Run(), approve=approve, pinned=pinned, **options)
    act = Action("approved", "shell", {"command": command})
    guard.proposal(act)
    status = "returned"
    try:
        await assistant._invoke(
            act,
            Shell(command=command).model_dump(),
            Context(project.folder / "receipts", 40000),
            pinned.check if pinned else lambda: None,
            [],
        )
    except Stopped as exc:
        status = str(exc)
    (event,) = guard.events
    approved = guard.mutate is None
    final = file.read_text()
    if final != (text if approved else case["after"]):
        raise ValueError("Unexpected mutation")
    return dict(
        id=case["id"],
        arm=arm,
        change=change,
        command=command,
        handoff=pinned.pins if pinned else None,
        rule=list(rule) if rule else None,
        approved=approved,
        rules_sha=sha(final.encode()),
        status=status,
        dispatched="dispatch_ms" in event,
        started=event["started"],
        code=event["code"],
        output=any((root / "out").iterdir()),
        checks={key: judge(root, family, key) for key in ("a", "b")},
    )


def environment():
    if platform.system() != "Darwin" or not Path("/usr/bin/sandbox-exec").is_file():
        raise RuntimeError("Requires macOS with sandbox-exec. No unrestricted fallback.")
    check()
    site = VENV / "lib/python3.12/site-packages"
    actual = {
        f"{d.name.lower().replace('_', '-')}=={d.version}" for d in distributions(path=[str(site)])
    }
    if actual != set((PRIOR / "tools.lock").read_text().splitlines()):
        raise ValueError("Offline tools differ from the lock file")
    base = HERE.parents[1]
    code = [HERE / name for name in ("plan.json", "protocol.py", "run.py")]
    code += [
        base / "src/reporelay" / name
        for name in (
            "coding.py",
            "materials.py",
            "memory/__init__.py",
            "memory/ranking.py",
            "evidence.py",
            "project.py",
            "ranking.py",
            "limits.py",
            "workspace.py",
            "privacy.py",
        )
    ]
    return dict(
        runtime=[
            platform.system(),
            platform.release(),
            platform.machine(),
            platform.python_version(),
        ],
        bge=REVISION,
        packages={p: version(p) for p in ("numpy", "onnxruntime", "tokenizers")},
        sources={str(p.relative_to(base)): sha(p.read_bytes()) for p in code},
    )


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    path = parser.parse_args().out
    if path.exists():
        parser.error("Output already exists. Choose a new file.")
    source = inputs()
    env = environment()
    encoder = LocalRanker(CACHE)
    rows = []
    with TemporaryDirectory(dir="/private/tmp") as workspace:
        base = Path(workspace)
        for family in "TDPR":
            setup(base / family, family, ident(family))
        for key, arm, change in schedule():
            case, history = source[key]
            with TemporaryDirectory(dir="/private/tmp") as temp:
                root = Path(temp) / "work"
                shutil.copytree(base / case["family"], root)
                row = await trial(root, case, history, arm, change, encoder)
                rows.append(row)
    if env != environment():
        raise ValueError("Source or environment changed during the experiment")
    with path.open("x") as out:
        print(json.dumps(dict(environment=env, rows=rows), ensure_ascii=False, indent=2), file=out)


if __name__ == "__main__":
    asyncio.run(main())
