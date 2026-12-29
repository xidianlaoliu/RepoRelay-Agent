import os
from pathlib import Path
from unittest.mock import patch

import pytest

from reporelay.project import Project
from reporelay.ranking import CrossEncoder, Retrieval
from reporelay.retrieval_store import RankCache


def test_explicit_configuration():
    for key in ("postgres", "redis"):
        with pytest.raises(ValueError, match="--semantic"):
            Retrieval(None, None, "dev", **{key: True})


def test_score_pairs_only_within_depth_and_stable_ties():
    np = pytest.importorskip("numpy")
    scorer = object.__new__(CrossEncoder)

    class Tokenizer:
        def encode(self, question, doc):
            assert question == "query"
            return doc

    scorer._np = np
    scorer._tokenizer = Tokenizer()
    scorer.config = type("Config", (), {"batch_size": 2})
    scorer._infer = lambda batch, _: (np.array(batch), None)
    docs = {"a": 0, "b": 3, "c": 3, "outside": 4}
    assert scorer.rerank("query", docs, list(docs), 3) == ["b", "c", "a", "outside"]
    for logits in [np.array([[1, 2]]), np.array([np.nan])]:
        scorer._infer = lambda batch, _, x=logits: (x, None)
        with pytest.raises(ValueError, match="finite"):
            scorer.rerank("query", docs, ["a"])


def test_cache_does_not_accept_foreign_ids_or_partial_order(monkeypatch):
    pytest.importorskip("redis")
    monkeypatch.setenv("REPORELAY_REDIS_URL", "redis://localhost")
    cache = RankCache("a")
    docs = {"alpha": "policy", "beta": "command"}
    for payload in (b"[0,0]", b"[-1,1]", b"[false,1]", b"[0]", b"null", b"not-json", b"[0,2]"):
        with patch.object(cache.client, "mget", return_value=[payload]):
            assert cache.read(["q"], docs) == {}
    with patch.object(cache.client, "mget", return_value=[b"[1,0]"]):
        assert cache.read(["q"], docs) == {"q": ["beta", "alpha"]}
    with patch.object(cache.client, "mget", side_effect=cache.error("offline")):
        with pytest.warns(RuntimeWarning, match="Redis"):
            assert cache.read(["q"], docs) == {}


@pytest.mark.skipif(
    os.getenv("REPORELAY_TEST_STORES") != "1",
    reason="needs isolated pgvector, Redis and ONNX weights",
)
def test_real_stores_and_revision_invalidation(tmp_path):
    import psycopg

    from reporelay import cli

    models = Path(os.environ["REPORELAY_MODELS"])
    root = tmp_path / "project"
    root.mkdir()
    p = Project(
        root,
        state=tmp_path / "state",
        model_dir=models / "bi",
        rerank_dir=models / "cross",
        postgres=True,
        redis=True,
    )
    b = p.book
    q = "What is the capital of France?"
    b.put("city", "The capital of France is Paris.", expected=0)
    b.put("country", "France is a country.", expected=0)
    b.publish("geo", ["city"], token=b.prepare(["city"])["token"], expected=0)
    r = b.ranker
    cache = r.cache
    index = r.encoder.index

    def count():
        with psycopg.connect(index.dsn) as c:
            return c.execute(
                "SELECT count(*) FROM reporelay_vectors WHERE namespace=%s", (index.namespace,)
            ).fetchone()[0]

    assert b.search(q)[0]["key"] == "city"
    assert count() == 2
    docs = {v["key"]: v["key"] + "\n" + v["text"] for v in b.list_current()}
    key = cache._keys([q], docs)[0]
    assert 0 < cache.client.ttl(key) <= 300
    assert cache.client.get(key) == b"[0, 1]"
    with patch.object(index, "rank", side_effect=AssertionError("unexpected vector query")):
        assert b.search(q)[0]["key"] == "city"
    assert b.discover([q])[0]["group"] == "geo"
    assert count() == 2
    with patch.object(r.encoder, "_encode", wraps=r.encoder._encode) as encode:
        b.search("country in Europe")
        assert encode.call_count == 1 and encode.call_args.kwargs["query"]
    assert b.search("zzzz", literal=True) == []
    b.put("city", "The city is Lyon.", expected=1)
    assert count() == 2
    assert "Paris" not in str(b.search(q))
    assert count() == 3 and b.discover([q]) == []
    b.drop("city", expected=2)
    assert [v["key"] for v in b.search(q)] == ["country"]
    assert (
        cli.main(
            [
                "--root",
                str(root),
                "--state",
                str(p.folder.parent),
                "--semantic",
                str(models / "bi"),
                "--rerank",
                str(models / "cross"),
                "--pgvector",
                "--redis",
                "brief",
                q,
            ]
        )
        == 0
    )
    with psycopg.connect(index.dsn) as c:
        c.execute("DELETE FROM reporelay_vectors WHERE namespace=%s", (index.namespace,))


@pytest.mark.parametrize("uri", ["postgresql://u:dummy@localhost/db", "redis://:demo@localhost/0"])
def test_no_database_credentials_in_observations(uri):
    from reporelay.privacy import require_safe

    with pytest.raises(ValueError):
        require_safe("error connecting to " + uri)
