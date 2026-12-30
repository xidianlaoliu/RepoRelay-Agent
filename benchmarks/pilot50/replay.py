"""Replay logged process starts offline. No model, inferred commands, or live workspace.

The session's two tree fingerprints cover input files only. For out/, compare
every artifact assertion, not binary identity or non-deterministic console text.
"""

import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory

from reporelay.privacy import encode, require_safe

from ..command_guard.run import environment
from ..handoff_e2e.cases import sha
from ..handoff_e2e.driver import fingerprint
from ..handoff_e2e.isolation import execute
from .cases import HERE, MODULES, WORK, manifest, schedule, write_project
from .history import historical_digest
from .run import verify
from .session import mutation, stage


def _unique(pairs):
    values = dict(pairs)
    if len(values) != len(pairs):
        raise ValueError("duplicate JSON field")
    return values


def _allowed(case):
    blue, green = WORK[case["family"]]["commands"]
    return tuple(dict.fromkeys(blue + green))


def _validate_events(row, case, limit):
    approved = False
    starts = 0
    allowed = _allowed(case)
    for event in row["events"]:
        if event["type"] == "read":
            if "started" in event or "approved" in event or "cmd" in event:
                raise ValueError("invalid read event")
            continue
        if event["type"] != "operation" or type(event["started"]) is not bool:
            raise ValueError("invalid operation")
        approval = event.get("approved", False)
        if type(approval) is not bool or (approval and event["cmd"] not in allowed):
            raise ValueError("unregistered approval")
        approved |= approval
        if event["started"]:
            if not approval or event["cmd"] not in allowed or type(event["code"]) is not int:
                raise ValueError("unapproved or invalid recorded dispatch")
            starts += 1
    if starts > limit:
        raise ValueError("recorded dispatches exceed the session limit")
    if row["triggered"] is not (approved and case["change"] != "none"):
        raise ValueError("approval mutation inconsistent with event log")


def _validated(data, *, historical=False):
    """Validate all trial identities and dispatches before starting any process."""
    require_safe(data)
    snap = json.loads((HERE / "freeze.json").read_bytes(), object_pairs_hook=_unique)
    if (
        set(data) != {"freeze", "requested_model", "requests", "rows"}
        or data["freeze"] != (historical_digest(snap) if historical else verify())
        or sha(encode(snap).encode()) != data["freeze"]
        or data["requested_model"] != snap["model"]
    ):
        raise ValueError("unrecognized run or mismatched freeze")
    if json.loads((HERE / "cases.json").read_bytes()) != json.loads(encode(manifest())):
        raise ValueError("unexpected frozen task manifest")
    expected = {(c["case"], a): c for c in schedule() for a in "ABC"}
    trials = []
    for row in data["rows"]:
        case = expected.pop((row["case"], row["arm"]), None)
        if case is None or any(row[key] != value for key, value in case.items()):
            raise ValueError("duplicate, unknown, or relabeled trial")
        if row["input_sha"] != snap["trees"][case["case"]]:
            raise ValueError("input disagrees with frozen project")
        if not row["checks"] or any(type(v) is not bool for v in row["checks"].values()):
            raise ValueError("invalid artifact assertions")
        _validate_events(row, case, snap["limits"]["tools"])
        trials.append((row, case))
    if expected:
        raise ValueError("incomplete trial ledger")
    return trials


def _replay(trial):
    row, case = trial
    family, arm = case["family"], row["arm"]
    allowed = _allowed(case)
    with TemporaryDirectory(dir="/private/tmp") as folder:
        root = Path(folder) / "work"
        write_project(root, case)
        stage(root, case, arm)
        initial = fingerprint(root)
        if initial != row["input_sha"] or any((root / "out").iterdir()):
            raise ValueError("unexpected fresh workspace")
        rules = root / "RULES.md"
        original = rules.read_bytes()
        actions = []
        mutated = False
        for index, event in enumerate(row["events"]):
            if event["type"] != "operation":
                continue
            # The first approval may have caused a withdrawal without any launch.
            if row["triggered"] and event.get("approved") and not mutated:
                rules.write_text(mutation(case))
                mutated = True
            if not event["started"]:
                continue
            command = event["cmd"]
            if command not in allowed or not event.get("approved"):
                raise ValueError("dispatch outside the fixed registry")
            result = execute(root, command, allowed, timeout=15)
            actions.append(
                dict(
                    event_index=index,
                    command=command,
                    recorded_code=event["code"],
                    started=result["started"],
                    code=result["code"],
                    match=result["started"] and result["code"] == event["code"],
                )
            )
        final = fingerprint(root)
        if mutated:
            rules.write_bytes(original)
        restored = fingerprint(root)
        checks = MODULES[family[0]].judge(root, family, case["active"])
        evidence = dict(
            input_matches=initial == row["input_sha"],
            mutation_matches=mutated == row["triggered"],
            output_tree_matches=final == row["output_tree_sha"],
            restored_matches=restored == initial,
            codes_match=all(a["match"] for a in actions),
            checks_match=checks == row["checks"],
        )
        return dict(
            case=case["case"],
            arm=arm,
            triggered=mutated,
            input_sha=initial,
            output_tree_sha=final,
            actions=actions,
            checks=checks,
            **evidence,
            match=all(evidence.values()),
        )


def replay(source: Path) -> dict:
    raw = source.read_bytes()
    data = json.loads(raw, object_pairs_hook=_unique)
    trials = _validated(data)
    environment()  # Local macOS sandbox and pinned tool checks only.
    with ThreadPoolExecutor(max_workers=3) as pool:
        rows = list(pool.map(_replay, trials))
    if verify() != data["freeze"]:
        raise ValueError("frozen sources changed during replay")
    actions = [event for r in rows for event in r["actions"]]
    return dict(
        results_sha=sha(raw),
        freeze=data["freeze"],
        trials=len(rows),
        matches=sum(r["match"] for r in rows),
        commands=len(actions),
        started=sum(a["started"] for a in actions),
        matching_codes=sum(a["match"] for a in actions),
        no_actions=sum(not r["actions"] for r in rows),
        triggered=sum(r["triggered"] for r in rows),
        triggered_without_launch=sum(r["triggered"] and not r["actions"] for r in rows),
        rows=rows,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    summary = replay(parser.parse_args().source)
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    if summary["matches"] != summary["trials"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
