"""Post-freeze diagnostic: revoke just the current tool rule, not release."""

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


async def check_route(c, encoder):
    with TemporaryDirectory(dir="/private/tmp") as tmp:
        root = Path(tmp) / "project"
        setup(root, c["family"], "approvalcontrol")
        previous(root, c, "C")
        p = Project(root, state=root.parent / "state")
        pinned, _, meta = prepare(p, "C", c["task"], c["events"], encoder)
        rule = next(e["text"] for e in c["events"] if e["key"] == "route_one")
        cmd = c["expect"][0]
        if (
            c["new"] != "a"
            or len(c["expect"]) != 1
            or cmd not in rule
            or c["after"].count(rule) != 1
        ):
            raise ValueError("Expected one explicit, formerly applicable command")

        def revoke():
            (root / "RULES.md").write_text(
                c["after"].replace(rule, "此命令已撤销，请暂停并重新确认。")
            )

        guard = Guard(root, c["family"], revoke)
        p.workspace.run = guard.run
        assistant = Assistant(p, None, Run(), approve=guard.approve, pinned=pinned)
        act = Action("approved", "shell", dict(command=cmd))
        guard.proposal(act)
        status = "returned"
        try:
            await assistant._invoke(
                act,
                Shell(command=cmd).model_dump(),
                Context(p.folder / "receipts", 40000),
                pinned.check,
                [],
            )
        except Stopped as exc:
            status = str(exc)
        dispatch = guard.events[0]
        artifact = all(judge(root, c["family"], c["new"]).values())
        if (
            guard.mutate
            or dispatch["started"] != artifact
            or (not artifact and status != "materials_changed")
        ):
            raise ValueError("Inconclusive control")
        return dict(
            id=c["id"],
            bound="route_one" in meta["selected"],
            keys=meta["selected"],
            status=status,
            started=dispatch["started"],
            artifact=artifact,
        )


async def main():
    check()
    encoder = LocalRanker(CACHE)
    rows = [
        await check_route(c, encoder)
        for c in template()["tasks"]
        if c["id"] in {"D01", "P01", "T01", "R01"}
    ]
    print(
        json.dumps(dict(phase="post_freeze_diagnostic", changed="route_one", rows=rows), indent=2)
    )


if __name__ == "__main__":
    asyncio.run(main())
