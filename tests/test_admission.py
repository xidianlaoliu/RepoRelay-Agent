"""Force known rankings to isolate graph admission from embedding order."""

import pytest

from reporelay.memory import Notebook


@pytest.fixture
def book(tmp_path):
    order = ["a_memo", "command", "policy", "other"]
    b = Notebook(tmp_path / "notes.db", "project", ranker=lambda q, docs: order)
    for key, body in {
        "a_memo": "build log",
        "command": "build package",
        "policy": "isolated network",
        "other": "notes",
    }.items():
        b.put(key, body, expected=0)
    b.connect("command", "policy")
    return b


def keys(book, q, **options):
    return [row["key"] for row in book.search(q, **options)]


def test_complete_bundle_when_two_direct_hits_compete(book):
    assert keys(book, "build", limit=2) == ["command", "policy"]
    assert keys(book, "build", limit=3) == ["a_memo", "command", "policy"]
    assert keys(book, "build", limit=1) == ["a_memo"]


def test_both_character_and_item_limits_are_hard(book):
    width = len("build packageisolated network")
    assert keys(book, "build", limit=4, budget=width) == ["command", "policy"]
    smaller = keys(book, "build", limit=4, budget=width - 1)
    assert "command" not in smaller and smaller[0] == "a_memo"


def test_exact_lookup_or_explicit_conflict_retains_original_hit(book):
    assert keys(book, "build log", limit=2)[0] == "a_memo"
    assert keys(book, "a_memo", limit=2)[0] == "a_memo"
    assert keys(book, "build", limit=2, literal=True) == ["a_memo"]
    book.connect("a_memo", "policy", kind="excludes")
    assert keys(book, "build", limit=2) == ["a_memo", "other"]


def test_stale_dependency_cannot_be_admitted(book):
    book.put("policy", "network unavailable", expected=1)
    assert "command" not in keys(book, "build", limit=2)
