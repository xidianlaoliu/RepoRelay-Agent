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


def test_distributed_terms_can_replace_redundancy_but_not_distinct_matches(book):
    book.put("a_memo", "package archive", expected=1)
    # The answer spans the whole pair. No item contains the full question.
    assert keys(book, "package and network", limit=2) == ["command", "policy"]
    assert keys(book, "package archive and network", limit=2)[0] == "a_memo"
    assert keys(book, "unrelated", limit=2)[0] == "a_memo"


def test_preserve_earlier_bundle_and_charge_shared_key_once(tmp_path):
    order = ["a", "memo", "b", "c", "other", "shared"]
    b = Notebook(tmp_path / "db", "u", ranker=lambda *args: order)
    for key in order:
        b.put(key, "test " + key, expected=0)
    b.connect("a", "shared")
    b.connect("b", "shared")
    b.connect("c", "other")
    assert keys(b, "test", limit=3) == ["a", "shared", "b"]
    assert keys(b, "test", limit=2) == ["a", "shared"]
    assert keys(b, "test", limit=4) == ["a", "shared", "memo", "b"]


def test_never_displace_a_key_or_entire_text_equal_to_query(book):
    book.put("a_memo", "build", expected=1)
    assert keys(book, "BUILD", limit=2)[0] == "a_memo"


def test_failed_exchange_does_not_partially_remove_candidates(tmp_path):
    order = ["one", "two", "three", "four"]
    b = Notebook(tmp_path / "db", "u", ranker=lambda *args: order)
    for k, v in zip(
        order,
        ["build log", "build instructions", "build package", "isolated configuration"],
        strict=True,
    ):
        b.put(k, v, expected=0)
    b.connect("three", "four")
    # Dropping "two" alone is insufficient. The log is the unique match for "log".
    assert keys(b, "build log details", limit=2) == ["one", "two"]


def test_version_digit_and_contiguous_phrase_are_not_lost(tmp_path):
    b = Notebook(tmp_path / "notes", "p")
    b.put("release", "pytest 8 release notes", expected=0)
    b.put("old", "pytest 7 command", expected=0)
    b.put("dependency", "isolated runner", expected=0)
    b.connect("old", "dependency")
    assert keys(b, "pytest 8", limit=2)[0] == "release"
    b.put("old", "pytest migration from 8 to 7", expected=1)
    b.connect("old", "dependency", expected=1)
    assert "release" in keys(b, "pytest 8", limit=2)
