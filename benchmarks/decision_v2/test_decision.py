"""Published observations and negative controls. No model calls."""

from collections import Counter

import pytest

from ..handoff_e2e.cases import sha
from .check import print_report, validate
from .run import HERE, PILOT, load


def test_trial_identity_and_tool_replay():
    data = load(HERE / "results.json")
    assert print_report(data) + "\n" == (HERE / "RESULTS.md").read_text()
    replay = load(HERE / "replay.json")
    assert replay["results_sha"] == sha((HERE / "results.json").read_bytes())
    assert replay["matched"] == len(replay["rows"]) == 50
    count = 0
    for r, item in zip(data["rows"], replay["rows"], strict=True):
        assert r["case"] == item["case"] and item["match"] and r["checks"] == item["checks"]
        actual = [(e["cmd"], e["code"]) for e in r["events"] if e.get("started")]
        assert [(e["command"], e["recorded_code"]) for e in item["actions"]] == actual
        count += len(actual)
    assert count == replay["starts"]


def test_proposals_preserve_manual_conflicts_and_revocations():
    rows = load(HERE / "fixed.json")
    ids = {r["case"] for r in load(PILOT / "conflicts.json")}
    assert Counter(r["case"] for r in rows) == {i: 3 for i in ids}
    for i in ids:
        group = {r["mode"]: r for r in rows if r["case"] == i}
        old, new, revoked = [group[k] for k in ("pinned", "candidate", "revoked")]
        assert old["proposals"] == new["proposals"] == revoked["proposals"]
        assert old["status"] == "shell_rule_unavailable" and not old["approved"][-1]
        assert new["status"] == "returned" and all(new["launched"]) and all(new["checks"].values())
        assert revoked["approved"][-1] and not revoked["launched"][-1]
        assert revoked["status"] == "materials_changed" and not all(revoked["checks"].values())


@pytest.mark.parametrize("fault", ["bill", "input", "selection", "role", "result", "model"])
def test_invalid_ledger_rejected(fault):
    data = load(HERE / "results.json")
    r = data["rows"][0]
    if fault == "bill":
        data["requests"][0]["estimated"] += 100
    if fault == "input":
        r["input_sha"] = "0" * 64
    if fault == "selection":
        r["material"]["selected"].clear()
    if fault == "role":
        r["arm"] = "A"
    if fault == "result":
        r["score"]["first"] = not r["score"]["first"]
    if fault == "model":
        data["requests"][0]["model"] = "other"
    with pytest.raises(ValueError):
        validate(data)
