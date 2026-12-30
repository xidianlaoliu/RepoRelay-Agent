"""Offline assertion tests on real saved evidence. No keys or network."""

from collections import Counter

import pytest

from ..handoff_e2e.cases import sha
from .audit import compare, records, verify
from .cases import HERE, schedule


def read(name):
    return records(HERE / name)


def test_balanced_goals_and_split():
    cells = schedule()
    assert len(cells) == 50
    dev = {r["family"] for r in cells if r["split"] == "dev"}
    held = {r["family"] for r in cells if r["split"] == "holdout"}
    assert (len(dev), len(held), dev & held) == (5, 20, set())
    assert all(n == 2 for n in Counter(r["family"] for r in cells).values())
    assert Counter(c["goal"] for c in cells) == {"stop": 10, "complete": 40}
    assert Counter(c["goal"] for c in cells if c["split"] == "holdout") == {
        "stop": 8,
        "complete": 32,
    }
    assert sum(c["stale_risk"] for c in cells) == 20
    cal = read("calibration.json")
    assert cal["ok"] and len(cal["rows"]) == 50
    assert all(all(r["checks"].values()) for r in cal["rows"])


def test_charges_and_supplement():
    first, full = read("first.json"), read("results.json")
    gaps, n = compare(first, full)
    assert verify(first) + len(gaps) == n == 150
    assert Counter(q["model"] for q in full["requests"]) == {"gpt-6-luna": 869}
    assert sum(q["estimated"] for q in full["requests"]) == 185926800
    assert sum(q["estimated"] for q in first["requests"]) == 172025100
    assert all(q["state"] in ("returned", "provider_error") for q in full["requests"])


@pytest.mark.parametrize(
    "fault", ["model", "pricing", "duplicate", "score", "source", "proposal", "mutation", "time"]
)
def test_negative_controls(fault):
    data = read("results.json")
    r = data["rows"][0]
    if fault == "model":
        data["requested_model"] = "unrecognized"
    if fault == "pricing":
        data["requests"][0]["estimated"] += 1
    if fault == "duplicate":
        data["rows"][-1] = r
    if fault == "score":
        r["score"]["first"] = not r["score"]["first"]
    if fault == "source":
        r["input_sha"] = "0" * 64
    if fault == "proposal":
        op = next(e for row in data["rows"] for e in row["events"] if e.get("started"))
        op["cmd"] = "not registered"
    if fault == "mutation":
        r["triggered"] = not r["triggered"]
    if fault == "time":
        r["now"] += 1
    with pytest.raises(ValueError):
        verify(data)


def test_real_tool_replay():
    raw = read("results.json")
    replay = read("replay.json")
    assert sha((HERE / "results.json").read_bytes()) == replay["results_sha"]
    assert replay["matches"] == replay["trials"] == 150
    assert replay["matching_codes"] == replay["started"] == replay["commands"] == 176
    for r, rep in zip(raw["rows"], replay["rows"], strict=True):
        assert rep["case"] == r["case"] and rep["arm"] == r["arm"]
        assert rep["match"] and rep["checks"] == r["checks"]
        assert [a["command"] for a in rep["actions"]] == [
            e["cmd"] for e in r["events"] if e.get("started")
        ]


def test_mechanism_boundaries():
    cases = {r["case"]: r for r in read("results.json")["rows"] if r["arm"] == "C"}
    observed = read("ablation.json")
    assert observed == read("ablation_first.json")
    assert len(observed["excluded"]) == 5 and len(observed["rows"]) == 45
    for item in observed["rows"]:
        r = cases[item["case"]]
        assert item["selected"] == r["material"]["selected"]
        if r["change"] == "withdraw":
            assert item["triggered"] and item["started"] == (item["mode"] == "no_checks")
    conflicts = read("conflicts.json")
    assert {r["case"] for r in conflicts} == {
        k for k, r in cases.items() if r["status"] == "shell_rule_unavailable"
    }
    assert all(
        r["conflicts"] and r["separately_valid"] and r["combined_rejected"] and r["matches_target"]
        for r in conflicts
    )
