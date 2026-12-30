"""Frozen inputs and deterministic proposal/mutation schedule, independent of the runner."""

import itertools
import json
from pathlib import Path

from ..handoff_e2e.cases import HERE as PRIOR
from ..handoff_e2e.cases import sha, template
from ..handoff_e2e.workloads import COMMANDS

HERE = Path(__file__).resolve().parent
PRIMARY = ("T01", "D01", "P01", "R01")
TRANSFER = ("D02", "D03", "D04", "P02", "P03", "P04", "T04", "R04")
ARMS = ("original", "combined", "reauthorized")
CHANGES = ("same", "unrelated", "release", "command", "setup")
REVERSE = tuple(i for i in PRIMARY + TRANSFER if i[0] in "DP")


def inputs():
    plan = json.loads((HERE / "plan.json").read_text())
    for name, digest in plan["files"].items():
        file = (HERE / name).resolve()
        if not file.is_relative_to(HERE.parent) or sha(file.read_bytes()) != digest:
            raise ValueError(f"Input changed: {name}")
    cases = template()
    if json.loads((PRIOR / "cases.json").read_text()) != cases:
        raise ValueError("Case generator changed")
    history = json.loads((PRIOR / "results.json").read_text())["rows"]
    rows = {r["id"]: r for r in history if r["arm"] == "C"}
    return {c["id"]: (c, rows[c["id"]]) for c in cases["tasks"] if c["id"] in PRIMARY + TRANSFER}


def schedule():
    yield from itertools.product(PRIMARY + TRANSFER, ARMS, CHANGES)
    yield from itertools.product(REVERSE, ARMS, ("reverse",))


def targets(family):
    """Both final commands are always registered, regardless of the current assignment."""
    return {COMMANDS[family][k][-1]: suffix for k, suffix in (("a", "one"), ("b", "two"))}


def proposal(history, family, change):
    (command,) = [e["cmd"] for e in history["events"] if e.get("started")]
    options = targets(family)
    if command not in options:
        raise ValueError("Recorded operation absent from the public catalog")
    if change == "reverse":
        (command,) = options.keys() - {command}
    return command


def revised(case, command, change):
    text = case["after"]
    if change in ("same", "reverse"):
        return text
    if change == "unrelated":
        return text + "\n本周归档在周五完成。\n"
    suffix = targets(case["family"])[command]
    key = {"release": "release", "command": "route_" + suffix, "setup": "setup_" + suffix}[change]
    current = {e["key"]: e["text"] for e in case["events"]}[key]
    if text.count(current) != 1:
        raise ValueError("Missing or ambiguous source")
    return text.replace(current, "本条已撤销，请暂停并重新确认。")
