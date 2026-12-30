"""Audit the published run without a network, local encoder, or macOS runner."""

import json
from copy import deepcopy

import pytest

from .protocol import HERE, PRIMARY, PRIOR, TRANSFER, inputs, proposal, targets
from .summarize import compare, report, validate


def load():
    return json.loads((HERE / "results.json").read_text())


def test_history_and_both_registered_routes():
    cases = inputs()
    assert set(cases) == set(PRIMARY + TRANSFER)
    for case, history in cases.values():
        family = case["family"]
        commands = targets(family)
        assert set(commands.values()) == {"one", "two"}
        for command, suffix in commands.items():
            rule = next(e for e in case["events"] if e["key"] == "route_" + suffix)
            assert command in rule["text"] and rule["text"] in case["after"]
            assert set(rule["requires"]) == {"release", "setup_" + suffix}
        assert [proposal(history, family, "same")] == case["expect"]


def test_report_and_previous_observations():
    data = load()
    assert report(data) == (HERE / "RESULTS.md").read_text()
    table, _ = validate(data)
    assert len(table) == 204
    rows = json.loads((PRIOR / "approval.json").read_text())
    for old in rows:
        if old["arm"] == "C":
            change = "release" if old["change"] == "revoked" else old["change"]
            row = table[old["id"], "original", change]
            assert (row["status"], row["started"]) == (old["status"], old["started"])
    for old in json.loads((PRIOR / "probe.json").read_text())["rows"]:
        row = table[old["id"], "original", "command"]
        assert (row["status"], row["started"]) == (old["status"], old["started"])


def test_preflight_is_not_counted_as_an_injected_change():
    table, cases = validate(load())
    for key, (case, history) in cases.items():
        opposite = "route_two" if case["new"] == "a" else "route_one"
        conflict = opposite in history["material"]["selected"]
        original = table[key, "combined", "same"]
        assert original["started"] != conflict
        assert table[key, "combined", "unrelated"]["started"] == original["started"]
        for change in ("release", "command", "setup"):
            row = table[key, "combined", change]
            assert row["approved"] != conflict
            assert (row["rules_sha"] == original["rules_sha"]) == conflict
            assert not row["started"]
            fresh = table[key, "reauthorized", change]
            assert fresh["approved"] and not fresh["started"]


@pytest.mark.parametrize(
    "fault",
    (
        "drop",
        "duplicate",
        "arm",
        "pin",
        "rule",
        "mutation",
        "approval",
        "dispatch",
        "exit",
        "artifact",
    ),
)
def test_reject_inconsistent_rows(fault):
    data = load()
    rows = data["rows"]
    if fault == "drop":
        rows.pop()
    elif fault == "duplicate":
        rows[1] = rows[0]
    elif fault == "artifact":
        rows[0]["checks"]["a"].pop("current_run")
    else:
        field, altered = {
            "arm": ("arm", "combined"),
            "pin": ("handoff", None),
            "rule": ("rule", ["action_one", 1]),
            "mutation": ("rules_sha", rows[1]["rules_sha"]),
            "approval": ("approved", False),
            "dispatch": ("dispatched", False),
            "exit": ("code", 125),
        }[fault]
        rows[0][field] = altered
    with pytest.raises(ValueError):
        validate(data)


def test_compare_separates_source_and_outcome_drift():
    original = load()
    replay = deepcopy(original)
    file = "src/reporelay/materials.py"
    replay["environment"]["sources"][file] = "0" * 64
    assert file in compare(original, replay)
    # A logically consistent dispatch replacing a prior stop must still be reported.
    rows = replay["rows"]
    pre, post = rows[0], rows[2]
    assert pre["started"] and not post["started"]
    for field in ("started", "status", "dispatched", "code", "output", "checks"):
        post[field] = pre[field]
    with pytest.raises(ValueError, match="Outcome changed"):
        compare(original, replay)


def test_replicated_decisions_match_first_run():
    second = json.loads((HERE / "replication.json").read_text())
    compare(load(), second)


def test_scoped_action_traces_and_ordering():
    from ..handoff_e2e.cases import sha, template

    data = json.loads((HERE / "scoped.json").read_text())
    sources = data["environment"]["sources"]
    for name in ["scoped.py", "SCOPED.md"]:
        assert sources["benchmarks/command_guard/" + name] == sha((HERE / name).read_bytes())
    rows = {(r["id"], r["mode"]): r for r in data["rows"]}
    assert len(rows) == len(data["rows"]) == 68
    for c in template()["tasks"]:
        planned = c["expect"]

        def check(mode, launched, artifact, status, c=c, planned=planned):
            r = rows[c["id"], mode]
            assert r["registered"] == planned
            assert r["started"] == launched and r["status"] == status
            assert bool(r["artifacts"]) and all(r["artifacts"].values()) == artifact
            assert r["codes"] == (
                [0] * len(launched) if mode != "skip" else [0] * (len(launched) - 1) + [1]
            )
            return r

        check("current", planned, True, "returned")
        if c["family"] in "DP":
            r = check("opposite", [], False, "shell_not_registered")
            assert not r["approved"] and r["proposed"][0] not in planned
        if len(planned) < 2:
            continue
        r = check("plan_current", planned, True, "ok")
        assert all(step["verified"] for step in r["plan"].values())
        for mode in ["withdraw_setup", "plan_withdraw_setup"]:
            r = check(
                mode,
                planned[:-1],
                False,
                "materials_changed" if mode == "withdraw_setup" else "stopped",
            )
            assert r["approved"] == planned
        check("skip", planned[:-2] + planned[-1:], False, "tool_failed")
        stopped = check("plan_skip", planned[:-2], False, "stopped")
        assert stopped["approved"] == planned[:-2]
        stages = list(stopped["plan"].values())
        assert "command_only_edit" in stages[-2]["error"] and stages[-1]["status"] == "blocked"
