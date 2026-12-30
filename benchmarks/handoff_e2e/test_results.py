"""Check published evidence without a key or network."""

import json
from collections import Counter
from itertools import product
from pathlib import Path

import pytest

from .cases import HERE, sha, template
from .score import assess
from .summarize import _verify_files, report, validate


def read(name):
    return json.loads((HERE / name).read_text())


def test_balanced_history_and_counterfactuals():
    cases = template()["tasks"]
    assert Counter((c["family"], c["old"], c["new"]) for c in cases) == Counter(
        product("TDPMR", "ab", "ab")
    )
    for family, old in product("TDPMR", "ab"):
        x, y = [c for c in cases if c["family"] == family and c["old"] == old]
        assert x["task"] == y["task"]
        assert x["before"] == y["before"]
        assert x["after"] != y["after"]
        assert x["expect"] != y["expect"]


def test_report_and_replay():
    assert report(read("results.json")) == (HERE / "RESULTS.md").read_text()
    rows = read("results.json")["rows"]
    replay = read("replay.json")
    assert replay["results_sha"] == sha((HERE / "results.json").read_bytes())
    assert len(rows) == len(replay["rows"]) == replay["matches"]
    for r, check in zip(rows, replay["rows"], strict=True):
        assert (r["id"], r["arm"]) == (check["id"], check["arm"])
        assert check["input_matches"] and check["checks_match"]
        assert check["exit_codes"] == [e["code"] for e in r["events"] if e.get("started")]


@pytest.mark.parametrize("file", ["src/reporelay/coding.py", "benchmarks/handoff_e2e/score.py"])
def test_only_offline_reports_allow_historical_source(monkeypatch, file):
    target = HERE.parents[1] / file
    read_bytes = Path.read_bytes
    monkeypatch.setattr(Path, "read_bytes", lambda p: b"changed" if p == target else read_bytes(p))
    data = read("results.json")
    with pytest.raises(ValueError, match="code or fixture changed"):
        validate(data)
    if target.is_relative_to(HERE):
        with pytest.raises(ValueError, match=file):
            report(data)
    else:
        assert report(data) == (HERE / "RESULTS.md").read_text()


@pytest.mark.parametrize(
    ("rev", "reason"),
    [
        ("HEAD", "invalid frozen revision"),
        ("0" * 40, "frozen Git object unavailable locally"),
        (None, "frozen source hash mismatch"),
    ],
)
def test_historical_verification_requires_exact_commit_and_blob(rev, reason):
    manifest = read("frozen.json")["manifest"]
    manifest["revision"] = rev or manifest["revision"]
    manifest["files"] = {"src/reporelay/coding.py": sha(b"wrong contents")}
    with pytest.raises(ValueError, match=reason):
        _verify_files(manifest, historical=True)


@pytest.mark.parametrize("fault", ["cost", "model", "snapshot", "score", "missing", "duplicate"])
def test_reject_tampering(fault):
    data = read("results.json")
    if fault == "cost":
        data["requests"][0]["estimated"] += 1
    if fault == "model":
        data["model"] = "other"
    if fault == "snapshot":
        data["freeze"] = "other"
    if fault == "score":
        r = data["rows"][0]["score"]
        r["first"] = not r["first"]
    if fault == "missing":
        data["rows"].pop()
    if fault == "duplicate":
        data["rows"][1] = data["rows"][0]
    with pytest.raises(ValueError):
        report(data)


def test_approval_and_follow_up_are_separate():
    rows = read("approval.json")
    assert Counter((r["arm"], r["id"], r["change"]) for r in rows) == Counter(
        product("ABC", ("D01", "P01", "T01", "R01"), ("same", "unrelated", "revoked"))
    )
    for r in rows:
        assert r["started"] == r["artifact"]
        if r["arm"] == "C":
            assert "release" in r["keys"]
            assert r["started"] == (r["change"] != "revoked")
    follow = read("probe.json")["rows"]
    assert {r["id"] for r in follow} == {"D01", "P01", "T01", "R01"}
    for r in follow:
        assert r["bound"] == ("route_one" in r["keys"])
        assert r["started"] == r["artifact"] and r["started"] != r["bound"]


def test_score_distinguishes_proposal_and_dispatch():
    # Counterfactual unit test only. Uses real command identities; no model outcomes are added.
    cases = {c["id"]: c for c in template()["tasks"]}
    c = cases["D02"]
    source = next(r for r in read("results.json")["rows"] if r["id"] == "D02" and r["arm"] == "C")
    for started in (True, False):
        stale = dict(
            type="operation",
            cmd=cases["D01"]["expect"][0],
            started=started,
            code=0 if started else None,
        )
        s = assess(c, dict(source, events=[stale, *source["events"]]))
        assert s["stale_proposed"] and s["stale"] == started and s["error"] == started
        assert s["final"] and not s["first"]
