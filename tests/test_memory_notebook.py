import sqlite3
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from reporelay.memory import Notebook


@pytest.fixture
def book(tmp_path):
    return Notebook(tmp_path / "test.db", "work")


def publish(book, name, *keys):
    preview = book.prepare(list(keys))
    return book.publish(name, list(keys), expected=0, token=preview["token"])


def test_retry_is_scoped_and_survives_restart(book):
    other = Notebook(book.db, "other")
    for b in [book, other]:
        assert b.put("k", "v", expected=0, request_id="op") == 1
    assert book.drop("k", expected=1, request_id="d") == 2
    again = Notebook(book.db, "work")
    assert again.put("k", "v", expected=0, request_id="op") == 1
    assert again.drop("k", expected=1, request_id="d") == 2
    with pytest.raises(ValueError):
        again.put("j", "v", expected=0, request_id="op")
    assert again.list_current()[0]["status"] == "dropped"
    assert "text" not in again.get("k")
    assert other.get("k")["text"] == "v"


def test_compare_and_swap(book):
    start = Barrier(2)

    def write(n):
        start.wait()
        try:
            return book.put("k", str(n), expected=0)
        except ValueError:
            return 0

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(write, [1, 2])) == [0, 1]
    assert len(book.history("k")) == 1


def test_time_and_evidence(book):
    now = 10
    book.clock = lambda: now
    with pytest.raises(ValueError):
        book.put("test", "local", expected=0, evidence="ref")
    with pytest.raises(ValueError):
        book.put("test", "ci", expected=0, temporary=True, ttl=2)
    book.verify = lambda ref: ref == "ref"
    book.put("test", "local", expected=0, evidence="ref", ttl=8)
    book.put("test", "ci", expected=1, temporary=True, ttl=4)
    now = 12
    with pytest.raises(ValueError):
        book.put("test", "fast", expected=2, temporary=True, ttl=2)
    with pytest.raises(ValueError):
        book.restore("test", expected=2, base=1)
    now = 14
    assert book.at("test", 9)["rev"] == 0
    assert book.at("test", 11)["text"] == "ci"
    assert book.at("test", 14)["status"] == "expired"
    assert book.get("test")["status"] == "expired"
    assert not book.search("ci")
    book.verify = None
    with pytest.raises(ValueError):
        book.restore("test", expected=2, base=1)
    book.verify = lambda ref: ref == "ref"
    assert book.restore("test", expected=2, base=1) == 3
    assert book.get("test")["expires"] == 18
    now = 18
    assert book.get("test")["status"] == "expired"


def test_graph_and_search(book):
    for key, text in zip("abc", ["本地测试", "CI runner", "python"], strict=True):
        book.put(key, text, expected=0)
    book.connect("a", "b")
    book.connect("b", "c")
    with pytest.raises(ValueError):
        book.connect("c", "a")
    assert len(book.edges()) == 2
    assert not book.search("本地", limit=2)
    assert not book.search("本地", budget=2)
    assert len(book.search("本地")) == 3
    assert len(book.search("runner missing")) == 2
    assert not book.search("runner missing", literal=True)
    assert len(book.search("run", literal=True)) == 2
    book.connect("c", "a", kind="excludes")
    assert not book.search("本地")
    book.connect("a", "c", kind="excludes", expected=1, active=False)
    assert len(book.search("本地")) == 3
    book.drop("c", expected=1)
    assert not book.search("本地")


def test_pin_graph_and_withdraw(book):
    for k in "abc":
        book.put(k, k, expected=0)
    book.connect("a", "b")
    token = book.prepare(["a"])["token"]
    with pytest.raises(ValueError):
        book.publish("dev", ["a", "b"], token=token, expected=0)
    publish(book, "dev", "a")
    assert book.catalog() == {"dev": 1}
    assert {r["key"] for r in book.resolve({"dev": 1})} == {"a", "b"}
    book.connect("a", "b", expected=1, active=False)
    book.connect("a", "b", expected=2)
    with pytest.raises(ValueError):
        book.resolve({"dev": 1})
    book.withdraw("dev", expected=1)
    assert book.catalog() == {}
    assert book.publish("dev", ["a"], token=book.prepare(["a"])["token"], expected=2) == 3
    with pytest.raises(ValueError):
        book.resolve({"dev": 1})
    book.put("b", "b2", expected=1)
    with pytest.raises(ValueError):
        book.resolve({"dev": 3})


def test_cross_group(book):
    for k in "ab":
        book.put(k, "hello", expected=0)
    book.connect("a", "b", kind="excludes")
    for k in "ab":
        publish(book, k, k)
    with pytest.raises(ValueError):
        book.resolve(book.catalog())
    with pytest.raises(ValueError):
        book.resolve({"a": 1}, budget=4)
    assert len(book.search("hello")) == 1


def test_guard_rollback(book):
    now = 0
    book.clock = lambda: now
    book.put("k", "v", ttl=1, expected=0)
    publish(book, "x", "k")
    with book.resolve_guard({}) as (conn, _):
        conn.execute("CREATE TABLE events(event TEXT)")
    with pytest.raises(ValueError):
        with book.resolve_guard({"x": 1}) as (conn, rows):
            conn.execute("INSERT INTO events VALUES(?)", (rows[0]["text"],))
            now = 1
    with sqlite3.connect(book.db) as conn:
        assert not conn.execute("SELECT * FROM events").fetchall()


def test_ranker(book):
    book.verify = lambda ref: True
    book.put("a", "hidden", evidence="no", expected=0)
    book.verify = None
    book.put("b", "visible", expected=0)

    def ranker(query, docs):
        assert docs == {"b": "b\nvisible"}
        return ["a", "b", "unknown"]

    book.ranker = ranker
    assert [r["key"] for r in book.search("other")] == ["b"]
    assert not book.search("other", literal=True)


def test_revalidate_evidence(book):
    valid = True
    book.verify = lambda ref: valid
    book.put("a", "v", expected=0, evidence="ref")
    publish(book, "dev", "a")
    with pytest.raises(ValueError):
        with book.resolve_guard({"dev": 1}):
            valid = False
    assert "text" not in book.get("a")
    assert not book.search("v")


def test_expiry_during_ranking(book):
    now = 0
    book.clock = lambda: now
    book.put("k", "test", expected=0, ttl=1)

    def slow_ranker(query, docs):
        nonlocal now
        now = 1
        return list(docs)

    book.ranker = slow_ranker
    with pytest.raises(ValueError):
        book.search("test")


def test_forget(book):
    book.verify = lambda ref: True
    book.put("k", "one", expected=0, evidence="x")
    book.put("k", "two", expected=1)
    book.drop("k", expected=2)
    assert [r["rev"] for r in book.history("k")] == [1, 2, 3]
    assert all("text" not in r and r["evidence"] is None for r in book.history("k"))


def test_reads_clock_after_verification(book):
    now = 10
    book.clock = lambda: now
    book.verify = lambda ref: True
    book.put("k", "one", expected=0, evidence="x", ttl=5)

    def verify(ref):
        nonlocal now
        now = 15
        return True

    book.verify = verify
    assert book.get("k")["status"] == "expired"
    now = 16
    with pytest.raises(ValueError):
        book.get("k")
    book.verify = None
    now = 9
    with pytest.raises(ValueError):
        book.get("k")
    now = 20
    for timestamp in [21, -1, float("nan"), float("inf"), "12", False]:
        with pytest.raises(ValueError):
            book.at("k", timestamp)
    now = float("nan")
    with pytest.raises(ValueError):
        book.get("k")


def test_requirements_need_reconfirmation(book):
    book.put("a", "first", expected=0)
    book.put("b", "second", expected=0)
    book.connect("a", "b")
    book.put("a", "first again", expected=1)
    assert not book.search("first")
    with pytest.raises(ValueError):
        book.prepare(["a"])
    book.connect("a", "b", expected=1)
    assert len(book.search("first")) == 2
    book.put("b", "second again", expected=1)
    assert not book.search("first")
    book.connect("a", "b", expected=2)
    assert len(book.search("first")) == 2
    book.connect("a", "b", kind="excludes")
    book.put("a", "new", expected=2)
    book.connect("a", "b", expected=3)
    assert not book.search("new")


def test_readonly(book, tmp_path):
    missing = tmp_path / "new" / "unused.db"
    with pytest.raises(ValueError):
        Notebook(missing, "work", readonly=True)
    assert not missing.parent.exists()
    book.put("a", "one", expected=0)
    publish(book, "group", "a")
    ro = Notebook(book.db, "work", readonly=True)
    assert ro.resolve({"group": 1})[0]["text"] == "one"
    with pytest.raises(ValueError):
        ro.drop("a", expected=1)
    with pytest.raises(ValueError), ro.resolve_guard({}):
        pass


def test_ranker_outside_transaction(book):
    book.put("a", "one", expected=0)

    def mutate(query, docs):
        book.put("a", "two", expected=1)
        return ["a"]

    book.ranker = mutate
    with pytest.raises(ValueError, match="snapshot"):
        book.search("one")


def test_discover_fair_and_scoped(book):
    for k in "abcde":
        book.put(k, "private text", expected=0)
        if k != "e":
            publish(book, k, k)
    book.put("d", "stale", expected=1)

    class Many:
        def rank_many(self, queries, docs):
            assert set(docs) == set("abc")
            return [["e", "a", "b", "c"], ["d", "c", "a"]]

    book.ranker = Many()
    assert book.discover(["one", "two"], limit=2) == [
        {"group": "a", "group_rev": 1, "hits": {"0": ["a"], "1": ["a"]}},
        {"group": "c", "group_rev": 1, "hits": {"0": ["c"], "1": ["c"]}},
    ]
    assert len(book.discover(["private"], literal=True)) == 3


def test_discover_discards_changed_group(book):
    book.put("a", "one", expected=0)
    publish(book, "alpha", "a")

    def mutate(query, docs):
        book.withdraw("alpha", expected=1)
        book.publish("alpha", ["a"], expected=2, token=book.prepare(["a"])["token"])
        return ["a"]

    book.ranker = mutate
    assert book.discover(["one"]) == []


def test_legacy_requires_is_untrusted_until_reconnected(book):
    book.put("a", "one", expected=0)
    book.put("b", "two", expected=0)
    book.connect("a", "b")
    with sqlite3.connect(book.db) as conn:
        for side in ("left_rev", "right_rev"):
            conn.execute(f"ALTER TABLE memory_edges DROP COLUMN {side}")
    reopened = Notebook(book.db, "work")
    with pytest.raises(ValueError):
        reopened.prepare(["a"])
    reopened.connect("a", "b", expected=1)
    assert reopened.prepare(["a"])["members"] == {"a": 1, "b": 1}


def test_base_expires_before_override(book):
    now = 5
    book.clock = lambda: now
    book.put("a", "base", expected=0, ttl=1)
    book.put("a", "override", expected=1, temporary=True, ttl=2)
    now = 7
    with pytest.raises(ValueError):
        book.restore("a", expected=2, base=1)
    assert book.get("a")["status"] == "expired"
    assert len(book.history("a")) == 2
