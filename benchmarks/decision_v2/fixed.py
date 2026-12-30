"""Fixed proposals through the real chat loop. No provider, no credit for answer text."""

import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from reporelay.coding import Assistant
from reporelay.limits import Run, Stopped
from reporelay.project import Project
from reporelay.provider import Action, Reply
from reporelay.ranking import LocalRanker

from ..pilot50.cases import MODULES, SUFFIX, public, schedule, write_project
from ..pilot50.session import LIMITS, PilotGuard, attach, stage
from .run import CACHE, PILOT, base, load, prepare


class Trace:
    def __init__(self, commands, guard):
        self.guard = guard
        self.steps = iter(enumerate(commands))

    async def count(self, request):
        # No model billing. The actual task and tool ceilings still apply.
        return 0

    async def generate(self, request, cap):
        step = next(self.steps, None)
        if step is None:
            return Reply(text="End of historical proposals", usage=(0, 0))
        n, cmd = step
        action = Action(str(n), "shell", dict(command=cmd))
        self.guard.proposal(action)
        return Reply(action=action, usage=(0, 0))


async def run(c, r, enc, mode):
    with TemporaryDirectory(dir="/private/tmp") as tmp:
        root = Path(tmp) / "work"
        write_project(root, c)
        stage(root, c, "C")
        if mode == "pinned":
            p = Project(root, state=root.parent / "state")
            pin, _, rules, meta = attach(p, c, "C", enc)
            if meta != r["material"]:
                raise ValueError("ranking changed")
            recall = False
        else:
            p, recall, rules, meta = prepare(root, c, r, enc)
            pin = None
        proposals = [e["cmd"] for e in r["events"] if e["type"] == "operation"]
        last = proposals[-1]

        def revoke():
            key = "blue" if c["active"] == 0 else "green"
            x = next(e["text"] for e in public(c)["records"] if e["key"] == key)
            if last not in x or public(c)["after"].count(x) != 1:
                raise ValueError("wrong trigger")
            (root / "RULES.md").write_text(public(c)["after"].replace(x, "此命令已撤销。"))

        guard = PilotGuard(root, c, rules)

        async def approve(detail):
            if mode == "revoked" and guard.events[-1].get("cmd") == last:
                revoke()
            return await guard.approve(detail)

        p.workspace.run = guard.run
        actor = Assistant(
            p,
            Trace(proposals, guard),
            Run(LIMITS),
            pinned=pin,
            recall=recall,
            approve=approve,
            shell_rules=rules,
        )
        status = "returned"
        try:
            await actor.chat(public(c)["question"] + "\n" + SUFFIX, role="edit")
        except Stopped as exc:
            status = str(exc)
        steps = guard.events
        if [e["cmd"] for e in steps] != proposals or any(e["code"] not in (0, None) for e in steps):
            raise ValueError("trace mismatch")
        checks = MODULES[c["family"][0]].judge(root, c["family"], c["active"])
        return dict(
            case=c["case"],
            mode=mode,
            status=status,
            proposals=proposals,
            approved=[e.get("approved", False) for e in steps],
            launched=[e["started"] for e in steps],
            checks=checks,
        )


async def main():
    history = base()
    ids = {r["case"] for r in load(PILOT / "conflicts.json")}
    enc = LocalRanker(CACHE)
    rows = [
        await run(c, history[c["case"]], enc, mode)
        for c in schedule()
        if c["case"] in ids
        for mode in ("pinned", "candidate", "revoked")
    ]
    print(json.dumps(rows, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
