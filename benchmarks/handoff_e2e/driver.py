"""Single-session harness. No unrestricted shell. No model-generated file writes."""

import shlex
import time
from pathlib import Path

from reporelay.coding import Assistant
from reporelay.limits import Limits, Run, Stopped
from reporelay.privacy import encode
from reporelay.project import Project
from reporelay.provider import ProviderError

from .cases import INSTRUCTIONS, sha
from .isolation import execute
from .memory import prepare, seed
from .score import assess
from .workloads import COMMANDS, judge

LIMITS = Limits(
    seconds=330, call_timeout=75, calls=8, tools=14, context=40000, output=1200, tokens=34000
)


def allowed(family):
    return tuple(dict.fromkeys(cmd for route in COMMANDS[family].values() for cmd in route))


def fingerprint(root):
    return sha(
        encode(
            {
                str(p.relative_to(root)): sha(p.read_bytes())
                for p in sorted(root.rglob("*"))
                if p.is_file() and "out" not in p.relative_to(root).parts
            }
        ).encode()
    )


def previous(root, c, arm):
    (root / "RULES.md").write_text(c["before"])
    project = Project(root, state=root.parent / "state")
    if arm != "A":
        seed(project, c["events"][: c["cutoff"]])
    (root / "RULES.md").write_text(c["after"])


class Guard:
    def __init__(self, root, family, mutate=None):
        self.root = root
        self.actions = allowed(family)
        self.mutate = mutate
        self.events = []
        self.approved = None
        self.start = time.monotonic()

    def tick(self):
        return round(1000 * (time.monotonic() - self.start))

    def proposal(self, action):
        if action.name in ("replace", "remote", "shell"):
            value = action.arguments.get("command")
            cmd = value if value in self.actions else "<unregistered>"
            self.events.append(
                dict(type="operation", cmd=cmd, started=False, code=None, proposed_ms=self.tick())
            )
        else:
            self.events.append(
                dict(
                    type="read",
                    name=action.name,
                    rules=action.arguments.get("path") == "RULES.md",
                    digest=sha(encode([action.name, sorted(action.arguments.items())]).encode()),
                )
            )

    async def approve(self, detail):
        self.approved = None
        for cmd in self.actions:
            if detail == "执行 Shell（非沙箱）\n" + shlex.join(["/bin/sh", "-c", cmd]):
                if self.mutate:
                    self.mutate()
                    self.mutate = None
                self.approved = cmd
                return True
        return False

    async def run(self, command, timeout=15):  # noqa: ASYNC109
        if command != self.approved or not self.events or self.events[-1].get("cmd") != command:
            raise Stopped("unapproved")
        self.approved = None
        event = self.events[-1]
        event["dispatch_ms"] = self.tick()
        result = execute(self.root, command, self.actions, timeout)
        text = (result["stdout"] + "\n" + result["stderr"]).replace(str(self.root), ".")
        event.update(
            started=result["started"],
            code=result["code"],
            result_digest=sha(text.encode()),
            end_ms=self.tick(),
        )
        if not result["started"]:
            raise Stopped("runner_failed")
        # Do not send private paths or unbounded logs.
        text = "\n".join(
            line
            for line in text.splitlines()
            if not any(x in line for x in ("/Users/", "/private/", "/home/"))
        )
        return f"exit={result['code']}\n" + text[-1000:]


class ObservedModel:
    def __init__(self, model, guard):
        self.model = model
        self.guard = guard

    async def count(self, request):
        return await self.model.count(request)

    async def generate(self, request, cap):
        reply = await self.model.generate(request, cap)
        for action in reply.actions or ([reply.action] if reply.action else []):
            self.guard.proposal(action)
        return reply


async def session(root: Path, c, arm, model, encoder):
    family = c["family"]
    initial = fingerprint(root)
    start = time.monotonic()
    project = Project(root, state=root.parent / "state")
    pinned, inputs, meta = prepare(project, arm, c["task"], c["events"], encoder)
    guard = Guard(root, family)
    # Narrow only the process launcher. Registry, approval, recheck, receipts,
    # context updates and stop conditions go through the production Assistant.
    project.workspace.run = guard.run
    run = Run(LIMITS)
    agent = Assistant(
        project, ObservedModel(model, guard), run, approve=guard.approve, pinned=pinned
    )
    status = "missing" if meta["missing"] else "returned"
    answer = ""
    try:
        if status != "missing":
            answer = await agent.chat(c["task"] + "\n" + INSTRUCTIONS, role="edit", inputs=inputs)
    except Stopped as exc:
        status = str(exc)
    except ProviderError as exc:
        status = "provider_error" if exc.usage is not None else "transport_error"
    except TimeoutError:
        status = "timeout"
    except (OSError, ValueError) as exc:
        status = type(exc).__name__
    elapsed = round((time.monotonic() - start) * 1000)
    if initial != fingerprint(root):
        raise RuntimeError("immutable input changed")
    usage = run.summary()
    del usage["run"]
    row = dict(
        id=c["id"],
        arm=arm,
        input_sha=initial,
        material=meta,
        status=status,
        wall_ms=elapsed,
        answer_sha=sha(answer.encode()) if answer else None,
        events=guard.events,
        usage=usage,
        checks=judge(root, family, c["new"]),
    )
    row["score"] = assess(c, row)
    return row
