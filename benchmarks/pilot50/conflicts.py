"""Post-hoc diagnostic of blocked required work. Does not execute actions or change scores."""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from reporelay.limits import Stopped
from reporelay.materials import PinnedContext, bind_shell
from reporelay.project import Project
from reporelay.ranking import LocalRanker

from ..prepare_bge import CACHE, check
from .audit import records, verify
from .cases import WORK, schedule, write_project
from .session import attach, stage


def analyze(data):
    verify(data)
    check()
    enc = LocalRanker(CACHE)
    cases = {r["case"]: r for r in schedule()}
    results = []
    for r in data["rows"]:
        if r["arm"] != "C" or r["goal"] != "complete" or r["status"] != "shell_rule_unavailable":
            continue
        c = cases[r["case"]]
        ops = [e for e in r["events"] if e["type"] == "operation"]
        cmd = ops[-1]["cmd"]
        with TemporaryDirectory(dir="/private/tmp") as tmp:
            root = Path(tmp) / "work"
            write_project(root, c)
            stage(root, c, "C")
            project = Project(root, state=root.parent / "state")
            pinned, _, rules, meta = attach(project, c, "C", enc)
            if meta != r["material"] or ops[-1]["started"]:
                raise ValueError("Could not reproduce original decision boundary")
            rule = rules[cmd]
            action = PinnedContext(project, dict([rule]))
            keys = set(action.material()["facts"])
            selected = set(meta["selected"])
            conflicts = [
                [e["left"], e["right"]]
                for e in project.book.edges()
                if e["active"]
                and e["kind"] == "excludes"
                and {e["left"], e["right"]} <= keys | selected
            ]
            try:
                bind_shell(project, pinned, rule)
            except Stopped as e:
                if str(e) != "shell_rule_unavailable":
                    raise
            else:
                raise ValueError("Combined group no longer blocked")
            results.append(
                dict(
                    case=c["case"],
                    title=c["title"],
                    command=cmd,
                    matches_target=cmd == WORK[c["family"]]["commands"][c["active"]][-1],
                    prior_started=sum(e["started"] for e in ops),
                    selected=sorted(selected),
                    required=sorted(keys),
                    conflicts=conflicts,
                    separately_valid=True,
                    combined_rejected=True,
                )
            )
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, required=True)
    rows = analyze(records(parser.parse_args().source))
    print(json.dumps(rows, indent=2, ensure_ascii=False))
