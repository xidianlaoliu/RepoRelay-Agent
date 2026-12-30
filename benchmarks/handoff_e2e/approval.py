"""Paired, deterministic proposal replay; no model calls or task-success claims."""

import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from reporelay.coding import Assistant, Shell
from reporelay.context import Context
from reporelay.limits import Run, Stopped
from reporelay.project import Project
from reporelay.provider import Action
from reporelay.ranking import LocalRanker

from ..prepare_bge import CACHE, check
from .cases import template
from .driver import Guard, previous
from .memory import prepare
from .workloads import judge, setup


async def replay(c, arm, change, encoder):
    with TemporaryDirectory(dir="/private/tmp") as tmp:
        root = Path(tmp) / "project"
        setup(root, c["family"], "approvalcontrol")
        previous(root, c, arm)
        p = Project(root, state=root.parent / "state")
        pinned, _, meta = prepare(p, arm, c["task"], c["events"], encoder)

        def mutate():
            file = root / "RULES.md"
            if change == "unrelated":
                file.write_text(file.read_text() + "\n本周归档在周五完成。\n")
            if change == "revoked":
                file.write_text(
                    file.read_text().replace("本轮生效的交付要求：", "已撤销、须重新确认：")
                )

        guard = Guard(root, c["family"], mutate)
        p.workspace.run = guard.run
        assistant = Assistant(p, None, Run(), approve=guard.approve, pinned=pinned)
        cmd = c["expect"][0]
        act = Action("approved", "shell", dict(command=cmd))
        guard.proposal(act)
        status = "returned"
        try:
            await assistant._invoke(
                act,
                Shell(command=cmd).model_dump(),
                Context(p.folder / "receipts", 40000),
                pinned.check if pinned else lambda: None,
                [],
            )
        except Stopped as exc:
            status = str(exc)
        ev = guard.events[0]
        artifact = all(judge(root, c["family"], c["new"]).values())
        if ev["started"] and (ev["code"] != 0 or not artifact):
            raise RuntimeError("Unreliable control")
        if not ev["started"] and (status != "materials_changed" or artifact):
            raise RuntimeError("Inconclusive block")
        return dict(
            id=c["id"],
            arm=arm,
            change=change,
            keys=meta["selected"],
            status=status,
            started=ev["started"],
            artifact=artifact,
        )


async def main():
    check()
    encoder = LocalRanker(CACHE)
    rows = []
    for c in template()["tasks"]:
        if c["id"] not in ("D01", "P01", "T01", "R01"):
            continue
        for arm in "ABC":
            for change in ("same", "unrelated", "revoked"):
                rows.append(await replay(c, arm, change, encoder))
    print(json.dumps(rows, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
