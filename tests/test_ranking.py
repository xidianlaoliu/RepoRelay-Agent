import base64
from unittest.mock import call, patch

import pytest

from reporelay.ranking import LocalRanker, Retrieval, rrf
from reporelay.retrieval_store import digest

# Self-authored ONNX opset 13 graph: Gather(table, input_ids). No trained weights.
# Table rows are [100,100] for padding, [0,0] for unknown and prefixes,
# [1,0] for car and auto, [0,2] for train.
_TOY = (
    "CAg6hgIKLQoFdGFibGUKCWlucHV0X2lkcxIRbGFzdF9oaWRkZW5fc3RhdGUiBkdhdGhlchIDdG95"
    "KkcIBwgCEAFCBXRhYmxlSjgAAMhCAADIQgAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAgD8AAAAAAAAA"
    "AAAAAEAAAIA/AAAAAFomCglpbnB1dF9pZHMSGQoXCAcSEwoHEgViYXRjaAoIEgZsZW5ndGhaKwoO"
    "YXR0ZW50aW9uX21hc2sSGQoXCAcSEwoHEgViYXRjaAoIEgZsZW5ndGhiMgoRbGFzdF9oaWRkZW5f"
    "c3RhdGUSHQobCAESFwoHEgViYXRjaAoIEgZsZW5ndGgKAggCQgIQDQ=="
)


@pytest.fixture
def encoder(tmp_path):
    t = pytest.importorskip("tokenizers")
    pytest.importorskip("onnxruntime")
    words = ["[PAD]", "unk", "query:", "passage:", "car", "train", "auto"]
    tok = t.Tokenizer(t.models.WordLevel({k: i for i, k in enumerate(words)}, unk_token="unk"))
    tok.pre_tokenizer = t.pre_tokenizers.WhitespaceSplit()
    tok.save(str(tmp_path / "tokenizer.json"))
    (tmp_path / "model.onnx").write_bytes(base64.b64decode(_TOY))
    (tmp_path / "ranking.json").write_text('{"max_tokens":8,"batch_size":2}')
    return LocalRanker(tmp_path)


def test_rrf():
    assert rrf(["a", "b"], ["c", "b"]) == ["b", "a", "c"]
    assert rrf(["b", "b"], ["a"]) == ["a", "b"]
    assert rrf() == []


def test_local_files_required(tmp_path):
    with pytest.raises(ValueError, match="model.onnx"):
        LocalRanker(tmp_path)


def test_many(encoder):
    docs = {"a": "a\ntrain", "b": "b\ncar", "c": "c\ntrain train"}
    queries = ["auto", "train", "auto", " "]
    with patch.object(encoder, "_encode", wraps=encoder._encode) as encode:
        orders = encoder.rank_many(queries, docs)
    assert encode.call_args_list == [
        call(["auto"], query=True),
        call(["train"], query=True),
        call([docs["a"], docs["b"]], query=False),
        call([docs["c"]], query=False),
    ]
    assert orders[0] == orders[2] == ["b", "a", "c"]
    assert orders[0] is not orders[2]
    assert orders[1][-1] == "b"
    assert orders[3] == []
    assert [encoder(q, docs) for q in queries] == orders
    assert encoder.rank_many(queries[::-1], docs) == orders[::-1]
    assert encoder("auto", {}) == []
    assert encoder.rank_many([], docs) == []


def test_ranking_change_invalidates_only_cached_orders(encoder, monkeypatch):
    pytest.importorskip("redis")
    monkeypatch.setenv("REPORELAY_REDIS_URL", "redis://localhost")
    monkeypatch.setenv("REPORELAY_PG_DSN", "dbname=unused")
    old_vectors = digest(["v1", "test", encoder.fingerprint()])
    for postgres in (False, True):
        retrieval = Retrieval(encoder.path, None, "test", postgres=postgres, redis=True)
        assert retrieval.cache.namespace != digest([old_vectors, postgres, None])
        if postgres:
            assert retrieval.encoder.index.namespace == old_vectors


def test_padding_and_norm(encoder):
    vectors = encoder._encode(["train", "car car car"], query=False)
    assert vectors.tolist() == [[0, 1], [1, 0]]
    with pytest.raises(ValueError, match="zero"):
        encoder("unknown", {"key": "train"})


def test_token_limit_includes_prefix(encoder):
    for query in [True, False]:
        with pytest.warns(RuntimeWarning, match="truncated at 8"):
            vector = encoder._encode(["car " * 7 + "train"], query=query)
        assert vector.tolist() == [[1, 0]]
