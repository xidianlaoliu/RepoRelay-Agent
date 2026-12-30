"""Exploratory host-scoped replay. Current procedure is explicitly selected, not learned."""

import asyncio
import json
import shlex
from pathlib import Path
from tempfile import TemporaryDirectory

from reporelay.coding import Assistant, Shell
from reporelay.context import Context
from reporelay.dispatch import Plan, Step
from reporelay.limits import Run, Stopped
from reporelay.materials import PinnedContext
from reporelay.privacy import encode
from reporelay.project import Project
from reporelay.provider import Action, Reply
from reporelay.ranking import LocalRanker
from reporelay.team import team

from ..handoff_e2e.cases import TASKS, ident, sha, template
from ..handoff_e2e.driver import Guard, fingerprint, previous
from ..handoff_e2e.memory import prepare
from ..handoff_e2e.workloads import COMMANDS, judge, setup
from ..prepare_bge import CACHE
from .protocol import PRIOR, inputs, revised
from .run import environment, publish


def operator_map(book, family):
    # Simulate an operator choosing ONE profile from the trusted, published release.
    # No model argument, task ID, target file or grade is used for this decision.
    release = book.get("release")
    if release["status"] != "ok" or not release["evidence"]:
        raise ValueError("Missing approval scope")
    _, a, b = TASKS[family]
    profiles = {
        f"本轮生效的交付要求：{label}。仅执行该流程，另一套流程不得同时执行。": route
        for route, label in (("a", a), ("b", b))
    }
    route = profiles[release["text"]]
    sequence = COMMANDS[family][route]
    binding = publish(book, family)[sequence[-1]]
    return dict.fromkeys(sequence, binding)


class Transcript:
    """Supply a recorded operation, then stop the turn. The host owns the verdict."""

    def __init__(self, proposals, guard):
        self.ops = iter(proposals)
        self.guard = guard
        self.finish = False

    async def generate(self, request, cap):
        if self.finish:
            self.finish = False
            return Reply(text="End of recorded turn.")
        command = next(self.ops)
        action = Action(f"cmd{len(self.guard.events)}", "shell", dict(command=command))
        self.guard.proposal(action)
        self.finish = True
        return Reply(action=action)


async def trial(root, case, history, mode, encoder):
    planned = mode.startswith("plan_")
    condition = mode.removeprefix("plan_")
    family = case["family"]
    setup(root, family, ident(family))
    previous(root, case, "C")
    project = Project(root, state=root.parent / "state")
    pinned, _, meta = prepare(project, "C", case["task"], case["events"], encoder)
    if not pinned or meta != history["material"] or fingerprint(root) != history["input_sha"]:
        raise ValueError("Input drift")
    mapping = operator_map(project.book, family)
    # New request, operator deliberately authorizes the current release only.
    preview = project.book.prepare(["release"])
    rev = project.book.publish("current", ["release"], token=preview["token"], expected=0)
    active = PinnedContext(project, {"current": rev})
    steps = [e["cmd"] for e in history["events"] if e.get("started")]
    target = steps[-1]
    if condition == "opposite":
        (other,) = {v[-1] for v in COMMANDS[family].values()} - {target}
        steps = [other]
    elif condition == "skip":
        del steps[-2]
    guard = Guard(root, family)
    project.workspace.run = guard.run
    approvals = []

    async def approve(detail):
        cmd = guard.events[-1]["cmd"]
        original = "执行 Shell（非沙箱）\n" + shlex.join(["/bin/sh", "-c", cmd])
        if detail != original + "\n命令依据：" + encode(mapping[cmd]):
            raise ValueError("Unexpected approval")
        approvals.append(cmd)
        if condition == "withdraw_setup" and cmd == target:
            (root / "RULES.md").write_text(revised(case, cmd, "setup"))
        return await guard.approve(original)

    transcript = Transcript(steps, guard)
    agent = Assistant(
        project, transcript, Run(), pinned=active, shell_rules=mapping, approve=approve
    )
    outcome = {}
    if planned:
        plan = Plan(
            steps=[
                Step(
                    id=f"action{i}",
                    role="edit",
                    needs=[f"action{i - 1}"] if i else [],
                    task="执行本步已确认的命令",
                    changed_files=[],
                    check_command=cmd,
                )
                for i, cmd in enumerate(mapping)
            ]
        )
        result = await team(agent, plan)
        outcome = {
            key: dict(status=r.status, error=r.error, verified=r.verification is not None)
            for key, r in result.items()
        }
        status = "ok" if all(r.status == "ok" for r in result.values()) else "stopped"
    else:
        ctx = Context(project.folder / "outputs", 40000)
        status = "returned"
        for n, cmd in enumerate(steps):
            act = Action(str(n), "shell", dict(command=cmd))
            guard.proposal(act)
            try:
                await agent._invoke(act, Shell(command=cmd).model_dump(), ctx, active.check, [])
            except Stopped as exc:
                status = str(exc)
                break
            if guard.events[-1]["code"] != 0:
                status = "tool_failed"
                break
        if status not in {"returned", "shell_not_registered", "materials_changed", "tool_failed"}:
            raise RuntimeError(status)
    if any(e["code"] == 125 for e in guard.events):
        raise ValueError("Isolation failure")
    launched = [e for e in guard.events if e["started"]]
    return dict(
        id=case["id"],
        mode=mode,
        plan=outcome,
        registered=list(mapping),
        proposed=steps,
        approved=approvals,
        started=[e["cmd"] for e in launched],
        codes=[e["code"] for e in launched],
        status=status,
        artifacts=judge(root, family, case["new"]),
    )


def snapshot():
    env = environment()
    for path in [
        Path(__file__),
        Path(__file__).with_name("SCOPED.md"),
        PRIOR.parents[1] / "src/reporelay/team.py",
        PRIOR.parents[1] / "src/reporelay/dispatch.py",
        PRIOR.parents[1] / "src/reporelay/verification.py",
    ]:
        env["sources"][str(path.relative_to(PRIOR.parents[1]))] = sha(path.read_bytes())
    return env


async def main():
    inputs()
    env = snapshot()
    history = {
        r["id"]: r
        for r in json.loads((PRIOR / "results.json").read_text())["rows"]
        if r["arm"] == "C"
    }
    encoder = LocalRanker(CACHE)
    rows = []
    for case in template()["tasks"]:
        h = history[case["id"]]
        modes = ["current"]
        if case["family"] in "DP":
            modes.append("opposite")
        elif len(h["score"]["executed"]) > 1:
            modes.extend(
                ["withdraw_setup", "skip", "plan_current", "plan_withdraw_setup", "plan_skip"]
            )
        for mode in modes:
            with TemporaryDirectory(dir="/private/tmp") as folder:
                rows.append(await trial(Path(folder) / "work", case, h, mode, encoder))
    if env != snapshot():
        raise ValueError("Source changed")
    print(
        json.dumps(
            {
                "design": "exploratory_explicit_profile",
                "environment": env,
                "rows": rows,
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    asyncio.run(main())
