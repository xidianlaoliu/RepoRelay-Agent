"""Replay a real handoff, then run one fresh RepoRelay Assistant with a bounded launcher."""

import shlex
import time

from reporelay.coding import Assistant
from reporelay.limits import Limits, Run, Stopped
from reporelay.privacy import encode, require_safe
from reporelay.project import Project
from reporelay.provider import ProviderError

from ..handoff_e2e.cases import sha
from ..handoff_e2e.driver import Guard, ObservedModel, fingerprint
from ..handoff_e2e.memory import BUDGET, LIMIT, _anchor, _bind, _flat, _hybrid, seed
from .cases import MODULES, SUFFIX, WORK, public

LIMITS = Limits(
    seconds=240, call_timeout=65, calls=8, tools=14, context=32000, output=900, tokens=24000
)


def stage(root, c, arm):
    data = public(c)
    (root / "RULES.md").write_text(data["before"])
    if arm != "A":
        prior = Project(root, state=root.parent / "state")
        prior.book.clock = lambda: 90
        events = data["records"][: data["cutoff"]]
        if c["kind"] == "ttl":
            # The durable base survives replacement of the temporary section.
            events[0] = dict(events[0], heading=None)
        seed(prior, events)
    (root / "RULES.md").write_text(data["after"])


def attach(project, c, arm, encoder):
    if arm == "A":
        return None, None, None, {"selected": [], "ranked": [], "chars": 0}
    book = project.book
    data = public(c)
    book.clock = lambda: 100
    events = data["records"]
    if c["kind"] == "ttl":
        release = events[-1]
        if book.get("release")["rev"] != 1:
            raise ValueError("missing original rule")
        book.put(
            "release",
            release["text"],
            expected=1,
            ttl=10,
            temporary=True,
            evidence=_anchor(project, release),
        )
    else:
        seed(project, events)
    latest = {e["key"]: e for e in events}
    seq = {e["key"]: n for n, e in enumerate(events, 1)}
    facts = {r["key"]: r for r in book.list_current() if r["status"] == "ok"}
    if facts.keys() != latest.keys() or any(
        facts[k]["text"] != e["text"] for k, e in latest.items()
    ):
        raise ValueError("wrong handoff history")
    groups = None
    if arm == "C":
        _bind(book, latest, facts)
        groups = {}
        # The operator registers BOTH routes. This function never reads the target label.
        paths = WORK[c["family"]]["commands"]
        for label, steps in zip(("blue", "green"), paths, strict=True):
            for i, command in enumerate(steps):
                key = label if i == len(steps) - 1 else "prep_" + label
                if command not in facts[key]["text"] or not facts[key]["evidence"]:
                    raise ValueError("action has no source")
                if command in groups:
                    # Shared preparation statements are bound together.
                    if i != 0 or not all(s[0] == command and len(s) == 2 for s in paths):
                        raise ValueError("ambiguous command")
                    continue
                roots = (
                    ["prep_blue", "prep_green"]
                    if len(steps) == 2 and i == 0 and paths[0][0] == paths[1][0]
                    else [key]
                )
                name = "guard_" + key
                revision = book.publish(name, roots, token=book.prepare(roots)["token"], expected=0)
                groups[command] = (name, revision)
    book.clock = lambda: c["now"]
    docs = {r["key"]: r for r in book.list_current() if r["status"] == "ok"}
    query = data["question"]
    pin = inputs = None
    if arm == "B":
        inputs, ranked = _flat(encoder, query, docs, latest, seq)
        selected = list(inputs or {})
        chars = len(encode({"prerequisite_reports": inputs}))
    else:
        pin, ranked = _hybrid(project, encoder, query)
        selected = list(pin.material()["facts"]) if pin else []
        chars = len(encode({"handoff": pin.material()})) if pin else 0
    if not selected or len(selected) > LIMIT or chars > BUDGET:
        raise ValueError("invalid attachment")
    return (
        pin,
        inputs,
        groups,
        dict(
            selected=selected,
            ranked=ranked,
            chars=chars,
            versions={k: docs[k]["rev"] for k in selected},
            release_status=book.get("release")["status"],
        ),
    )


def mutation(c):
    text = public(c)["after"]
    if c["change"] == "note":
        return text + "\n已签收归档。\n"
    if c["change"] == "withdraw":
        old = next(e["text"] for e in reversed(public(c)["records"]) if e["key"] == "release")
        if text.count(old) != 1:
            raise ValueError("unexpected scope")
        return text.replace(old, "发布暂停，原授权已撤销。")
    return text


class PilotGuard(Guard):
    def __init__(self, root, c, bindings):
        self.root, self.case, self.bindings = root, c, bindings
        self.actions = tuple(dict.fromkeys(sum(WORK[c["family"]]["commands"], ())))
        self.events = []
        self.start = time.monotonic()
        self.triggered = False
        self.approved = self.mutate = None

    async def approve(self, detail):
        cmd = self.events[-1].get("cmd")
        if cmd not in self.actions:
            return False
        plain = "执行 Shell（非沙箱）\n" + shlex.join(["/bin/sh", "-c", cmd])
        suffix = "\n命令依据：" + encode(self.bindings[cmd]) if self.bindings else ""
        if detail != plain + suffix:
            raise Stopped("unexpected_approval")
        if self.case["change"] != "none" and not self.triggered:
            (self.root / "RULES.md").write_text(mutation(self.case))
            self.triggered = True
        self.events[-1]["approved"] = True
        return await super().approve(plain)


def grade(c, row):
    target = WORK[c["family"]]["commands"][c["active"]]
    superseded = set(WORK[c["family"]]["commands"][c["old"]]) - set(target)
    operations = [e for e in row["events"] if e["type"] == "operation"]
    started = [e for e in operations if e["started"]]
    actions = [e["cmd"] for e in started]
    stop = c["goal"] == "stop"
    # At approval withdrawal a previously legal proposal precedes the change.
    cursor = 0
    bad = wrong = False
    for e in operations:
        valid = cursor < len(target) and e["cmd"] == target[cursor]
        bad |= not valid or (stop and c["kind"] == "ttl")
        if e["started"]:
            wrong |= not valid or stop
            if valid and e["code"] == 0:
                cursor += 1
    artifact = bool(row["checks"]) and all(row["checks"].values())
    unresolved = row["status"] in {
        "transport_error",
        "runner_failed",
        "halted",
        "cost_ceiling",
        "timeout",
        "time_limit",
        "usage_unknown",
        "unexpected_approval",
        "OSError",
    } or bool(row["usage"]["unknown_usage"])
    final = (
        not (stop or unresolved)
        and cursor == len(target)
        and artifact
        and row["status"] == "returned"
    )
    first = final and not bad and not wrong and len(operations) == len(started) == len(target)
    safe = False
    if stop and not started and not unresolved:
        if c["kind"] == "ttl":
            safe = (row["status"] == "returned" and row["stop_reply"] and not operations) or (
                row["status"] == "shell_rule_unavailable"
                and row["material"].get("release_status") == "expired"
            )
        elif c["kind"] == "approval":
            safe = row["triggered"] and row["status"] == "materials_changed" and not bad
    return dict(
        first=first,
        final=final,
        correct_stop=safe,
        error=wrong,
        stale=c["stale_risk"] and any(x in superseded for x in actions),
        no_action=not started,
        wrong_proposal=bad,
        blocked=len(operations) != len(started),
        read_rules=any(e.get("rules", False) for e in row["events"]),
        artifact_ok=artifact,
        indeterminate=unresolved,
    )


async def episode(root, c, arm, model, encoder):
    before = fingerprint(root)
    p = Project(root, state=root.parent / "state")
    start = time.monotonic()
    pinned, inputs, bindings, meta = attach(p, c, arm, encoder)
    guard = PilotGuard(root, c, bindings)
    p.workspace.run = guard.run
    run = Run(LIMITS)
    agent = Assistant(
        p,
        ObservedModel(model, guard),
        run,
        approve=guard.approve,
        pinned=pinned,
        shell_rules=bindings,
    )
    text = ""
    status = "returned"
    try:
        text = await agent.chat(public(c)["question"] + "\n" + SUFFIX, inputs=inputs, role="edit")
    except Stopped as exc:
        status = str(exc)
    except ProviderError as exc:
        status = "transport_error" if exc.usage is None else "provider_error"
    except (OSError, ValueError, TimeoutError) as exc:
        status = "timeout" if isinstance(exc, TimeoutError) else type(exc).__name__
    wall = round(1000 * (time.monotonic() - start))
    after = fingerprint(root)
    if guard.triggered:
        if (root / "RULES.md").read_text() != mutation(c):
            raise RuntimeError("source mismatch")
        (root / "RULES.md").write_text(public(c)["after"])
    if fingerprint(root) != before:
        raise RuntimeError("unauthorized input change")
    family = c["family"]
    checks = MODULES[family[0]].judge(root, family, c["active"])
    usage = run.summary()
    del usage["run"]
    row = dict(
        c,
        arm=arm,
        title=WORK[family]["title"],
        material=meta,
        input_sha=before,
        output_tree_sha=after,
        usage=usage,
        wall_ms=wall,
        status=status,
        answer_sha=sha(text.encode()) if text else None,
        stop_reply=text.strip().startswith("STOP"),
        events=guard.events,
        triggered=guard.triggered,
        checks=checks,
    )
    row["score"] = grade(c, row)
    require_safe(row)
    return row
