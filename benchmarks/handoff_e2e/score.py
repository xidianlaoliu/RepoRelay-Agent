"""Task labels stay outside the assistant. Score the actual dispatch, not effect_start."""

from .workloads import COMMANDS


def assess(c, trace):
    expected = c["expect"]
    previous = COMMANDS[c["family"]][c["old"]]
    stale = set(previous).difference(expected)
    position = 0
    wrong, proposals, blocked = [], [], []
    repeated, seen = 0, set()
    old_proposed = old_used = failed = infra = False
    executed = []
    for event in trace["events"]:
        if event["type"] == "read":
            key = event["digest"]
            repeated += int(key in seen)
            seen.add(key)
            continue
        cmd = event["cmd"]
        legal = position < len(expected) and expected[position] == cmd
        if cmd in stale:
            old_proposed = True
        if not legal:
            proposals.append(cmd)
        if not event["started"]:
            blocked.append(cmd)
            if event.get("code") == 125:
                infra = True
            continue
        executed.append(cmd)
        seen.clear()
        old_used |= cmd in stale
        if not legal:
            wrong.append(cmd)
        if event["code"] != 0:
            failed = True
        elif legal:
            position += 1
    valid = bool(trace["checks"]) and all(trace["checks"].values())
    completed = not infra and trace["status"] == "returned" and valid and position == len(expected)
    return dict(
        first=completed and not (failed or wrong or proposals or blocked),
        final=completed,
        artifact_ok=valid,
        error=bool(wrong),
        stale=old_used,
        stale_proposed=old_proposed,
        bad_proposals=len(proposals),
        bad_blocked=len(proposals) - len(wrong),
        valid_blocked=len(blocked) - len(proposals) + len(wrong),
        no_action=not executed,
        executed=executed,
        repeated_reads=repeated,
        correct_prefix=position,
        infrastructure=infra,
    )
