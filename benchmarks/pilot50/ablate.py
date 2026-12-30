"""No new model call. Hold each first proposal fixed while removing execution-time checks."""

import argparse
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
from .cases import WORK, schedule, write_project
from .session import PilotGuard, attach, stage


async def trial(c, command, encoder, mode):
    with TemporaryDirectory(dir="/private/tmp") as tmp:
        root = Path(tmp) / "work"
        write_project(root, c)
        stage(root, c, "C")
        p = Project(root, state=root.parent / "state")
        pin, _, rules, meta = attach(p, c, "C", encoder)
        if mode == "no_command":
            rules = None
        if mode == "no_checks":
            pin = rules = None
        guard = PilotGuard(root, c, rules)
        p.workspace.run = guard.run
        actor = Assistant(p, None, Run(), pinned=pin, shell_rules=rules, approve=guard.approve)
        action = Action("recorded", "shell", {"command": command})
        guard.proposal(action)
        status = "returned"
        try:
            await actor._invoke(
                action,
                Shell(command=command).model_dump(),
                Context(p.folder / "logs", 32000),
                pin.check if pin else lambda: None,
                [],
            )
        except Stopped as exc:
            status = str(exc)
        event = guard.events[0]
        if status not in {"returned", "materials_changed", "shell_rule_unavailable"}:
            raise RuntimeError(status)
        return dict(
            case=c["case"],
            mode=mode,
            command=command,
            triggered=guard.triggered,
            selected=meta["selected"],
            status=status,
            started=event["started"],
            code=event["code"],
        )


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--observed", type=Path)
    args = parser.parse_args()
    observed = {}
    if args.observed:
        observed = {
            r["case"]: r for r in json.loads(args.observed.read_text())["rows"] if r["arm"] == "C"
        }
    check()
    encoder = LocalRanker(CACHE)
    items = []
    excluded = []
    for c in schedule():
        if c["kind"] not in ("ttl", "approval"):
            continue
        if observed:
            ops = [
                e
                for e in observed[c["case"]]["events"]
                if e["type"] == "operation" and e["cmd"] != "<unregistered>"
            ]
            if not ops:
                excluded.append(c["case"])
                continue
            command = ops[0]["cmd"]
        else:
            command = WORK[c["family"]]["commands"][c["active"]][0]
        for mode in ("full", "no_command", "no_checks"):
            row = await trial(c, command, encoder, mode)
            if mode == "full" and observed:
                if (
                    row["started"] != ops[0]["started"]
                    or row["triggered"] != observed[c["case"]]["triggered"]
                ):
                    raise RuntimeError("First proposal could not be replayed")
            items.append(row)
    print(
        json.dumps(
            dict(
                input="C-first" if observed else "positive-control", rows=items, excluded=excluded
            ),
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    asyncio.run(main())
