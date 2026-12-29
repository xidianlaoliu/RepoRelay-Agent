"""Regression checks for the measurement protocol, distinct from reported workloads."""

import asyncio
import json
from copy import deepcopy

import pytest

from .eval_longmemeval import SMOKE, evaluate, retrieve, select
from .harness import run as run_harness
from .pr_drift import run as run_drift


def test_official_overlap_uses_suffix_once():
    rows = json.loads(SMOKE.read_bytes())
    groups = select(rows, "both", 2)
    assert [g for g, _ in groups] == ["knowledge-update", "abstention"]
    assert groups[1][1]["question_type"] == "knowledge-update"
    assert groups[1][1]["question_id"].endswith("_abs")
    assert len(select(rows, "knowledge-update", 5)) == 1
    with pytest.raises(ValueError):
        select(rows, "both", 0)


def test_gold_fields_cannot_affect_retrieval(tmp_path):
    original = json.loads(SMOKE.read_bytes())[0]
    variant = deepcopy(original)
    variant["answer"] = "hidden answer marker"
    variant["answer_session_ids"] = ["gold"]
    variant["haystack_session_ids"] = ["x", "y", "z"]
    variant["question_id"] = "hidden_abs"
    for session in variant["haystack_sessions"]:
        for turn in session:
            turn["has_answer"] = not turn.get("has_answer", False)
    first = retrieve(original, tmp_path / "a", 5, 12000)
    second = retrieve(variant, tmp_path / "b", 5, 12000)
    assert first == second
    assert all("answer_" not in json.dumps(row["evidence"]) for row in first.values())


def test_dry_run_is_not_paid_answer_scoring(tmp_path):
    result = asyncio.run(evaluate())
    assert result["dry_run"] and result["model"] is None
    for row in result["questions"]:
        for arm in row["arms"].values():
            assert "hypothesis" not in arm and "session_hits" in arm
    duplicate = tmp_path / "copy.json"
    duplicate.write_bytes(SMOKE.read_bytes())
    with pytest.raises(ValueError, match="dry runs"):
        asyncio.run(evaluate(duplicate, online=True))


def test_source_replay_separates_unbound_anchors():
    result = run_drift()
    assert len({(r["repo"], r["pr"]) for r in result["cases"]}) == result["distinct_prs"]
    for split in result["summary"].values():
        for panel in ("main", "probe"):
            s = split[panel]
            assert (
                s["false_invalidation"]["local"]["d"] + s["true_drift_recall"]["local"]["d"]
                == s["coverage"]["n"]
            )


def test_observed_evidence_does_not_ensure_intended_file_contents():
    result = run_harness()
    wrong = next(row for row in result["cases"] if row["id"] == "wrong_value_no_assertion")
    assert not wrong["goal_met"] and wrong["valid_contract"]
    assert result["summary"]["verified"]["invalid"]["accepted"] == 0
