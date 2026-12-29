"""Optional CPU-only ranking over an already authorized set of documents."""

import hashlib
import warnings
from collections import Counter
from itertools import batched
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .memory.ranking import rank
from .privacy import require_safe


class _Config(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)
    query_prefix: str = "query: "
    passage_prefix: str = "passage: "
    max_tokens: int = Field(default=512, ge=8, le=512)
    batch_size: int = Field(default=8, ge=1, le=32)
    pooling: Literal["mean", "cls"] = "mean"


def rrf(*rankings: list[str]) -> list[str]:
    """Each distinct key contributes at most once per source, using one-based ranks."""
    scores = Counter()
    for order in rankings:
        for position, key in enumerate(dict.fromkeys(order), 1):
            scores[key] += 1 / (60 + position)
    return sorted(scores, key=lambda key: (-scores[key], key))


class _Onnx:
    """Shared tensor validation and padding for two different scoring tasks."""

    def __init__(self, directory: Path):
        path = self.path = Path(directory)
        model = path / "model.onnx"
        tokenizer = path / "tokenizer.json"
        if not model.is_file() or not tokenizer.is_file():
            raise ValueError("local ranking requires model.onnx and tokenizer.json")
        config = path / "ranking.json"
        self.config = (
            _Config.model_validate_json(config.read_bytes()) if config.exists() else _Config()
        )
        try:
            import numpy as np
            import onnxruntime as ort
            from tokenizers import Tokenizer
        except ImportError as exc:
            raise ValueError("local ranking requires numpy, onnxruntime and tokenizers") from exc
        self._np = np
        try:
            self._tokenizer = Tokenizer.from_file(str(tokenizer))
            padding = self._tokenizer.padding or {}
            pad_id = padding.get("pad_id")
            if pad_id is None:
                pad_id = self._tokenizer.token_to_id("<pad>")
            if pad_id is None:
                pad_id = self._tokenizer.token_to_id("[PAD]")
            self._pad_id = pad_id or 0
            self._tokenizer.no_padding()
            self._tokenizer.enable_truncation(max_length=self.config.max_tokens)
            self._session = ort.InferenceSession(str(model), providers=["CPUExecutionProvider"])
        except Exception as exc:
            raise ValueError("cannot load local tokenizer or ONNX model") from exc
        self._inputs = {v.name: v.type for v in self._session.get_inputs()}
        required = {"input_ids", "attention_mask"}
        if not required <= self._inputs.keys() <= required | {"token_type_ids"} or not set(
            self._inputs.values()
        ) <= {"tensor(int64)", "tensor(int32)"}:
            raise ValueError(
                "expected integer input_ids, attention_mask and optional token_type_ids"
            )

    def fingerprint(self):
        digest = hashlib.sha256(self.config.model_dump_json().encode())
        for path in sorted(self.path.iterdir()):
            if path.is_file() and (
                path.name in ("model.onnx", "tokenizer.json")
                or path.suffix in (".data", ".onnx_data")
            ):
                with path.open("rb") as stream:
                    digest.update(hashlib.file_digest(stream, "sha256").digest())
        return digest.hexdigest()

    def _infer(self, encoded, label):
        np = self._np
        limit = self.config.max_tokens
        truncated = sum(bool(item.overflowing) for item in encoded)
        if truncated:
            warnings.warn(
                f"{truncated} {label} input(s) truncated at {limit} tokens",
                RuntimeWarning,
                stacklevel=3,
            )
        width = max(len(x.ids) for x in encoded)
        if width > limit or not all(x.ids for x in encoded):
            raise ValueError("invalid encoded sequence length")
        inputs = {}
        for name, dtype in self._inputs.items():
            field = {
                "input_ids": "ids",
                "attention_mask": "attention_mask",
                "token_type_ids": "type_ids",
            }[name]
            array = np.full(
                (len(encoded), width),
                self._pad_id if name == "input_ids" else 0,
                dtype=np.int64 if dtype == "tensor(int64)" else np.int32,
            )
            for i, item in enumerate(encoded):
                row = getattr(item, field)
                array[i, : len(row)] = row
            inputs[name] = array
        try:
            hidden = self._session.run([self._output], inputs)[0].astype(np.float32)
        except Exception as exc:
            raise ValueError("local ONNX inference failed") from exc

        return hidden, inputs["attention_mask"]


class LocalRanker(_Onnx):
    """Synchronous bi-encoder. Reuse the instance across searches."""

    def __init__(self, directory, *, index=None):
        super().__init__(directory)
        self.index = index
        outputs = [o.name for o in self._session.get_outputs() if len(o.shape) == 3]
        if "last_hidden_state" in outputs:
            self._output = "last_hidden_state"
        elif len(outputs) == 1:
            self._output = outputs[0]
        else:
            raise ValueError("expected a token embedding output [batch, tokens, dimensions]")

    def _encode(self, texts: list[str], *, query: bool):
        np = self._np
        prefix = self.config.query_prefix if query else self.config.passage_prefix
        encoded = [self._tokenizer.encode(prefix + text) for text in texts]
        hidden, mask = self._infer(encoded, "query" if query else "passage")
        width = mask.shape[1]
        if hidden.ndim != 3 or hidden.shape[:2] != (len(texts), width):
            raise ValueError("unexpected embedding shape")
        if self.config.pooling == "cls":
            vectors = hidden[:, 0]
        else:
            mask = mask[:, :, None].astype(np.float32)
            vectors = (hidden * mask).sum(axis=1) / mask.sum(axis=1)
        norms = np.linalg.norm(vectors, axis=1, keepdims=True)
        if not np.isfinite(norms).all() or (norms == 0).any():
            raise ValueError("non-finite or zero embedding")
        return vectors / norms

    def __call__(self, query: str, texts: dict[str, str]) -> list[str]:
        return self.rank_many([query], texts)[0]

    def rank_many(self, queries: list[str], docs: dict[str, str]) -> list[list[str]]:
        active = list(dict.fromkeys(q for q in queries if q.strip()))
        if not active or not docs:
            return [[] for _ in queries]
        # Quantized encoders can change a query's vector when its batch mates change.
        # Share passage encoding, keeping each query identical to a standalone search.
        vectors = self._np.concatenate([self._encode([q], query=True) for q in active])
        if self.index:
            orders = self.index.rank(self, vectors, docs)
        else:
            orders = self._local(vectors, docs)
        results = {q: rrf(rank(q, docs), order) for q, order in zip(active, orders, strict=True)}
        return [results.get(q, []).copy() for q in queries]

    def _local(self, vectors, docs):
        size = self.config.batch_size
        scores = [{} for _ in vectors]
        for keys in batched(docs, size):
            passages = self._encode([docs[key] for key in keys], query=False)
            # Use the same dot-product shape even for nearly tied candidates.
            for i, row in enumerate(scores):
                similarities = (vectors[i : i + 1] @ passages.T)[0]
                row.update(zip(keys, similarities, strict=True))
        return [sorted(row, key=lambda key: (-row[key], key)) for row in scores]


class CrossEncoder(_Onnx):
    """A pair classifier, not a second embedding model."""

    def __init__(self, directory):
        super().__init__(directory)
        outputs = [o.name for o in self._session.get_outputs() if len(o.shape) in (1, 2)]
        if "logits" not in outputs and len(outputs) != 1:
            raise ValueError("expected single-score logits from a cross encoder")
        self._output = "logits" if "logits" in outputs else outputs[0]

    def rerank(self, query, docs, order, depth=16):
        head = order[:depth]
        scores = {}
        for keys in batched(head, self.config.batch_size):
            pairs = [self._tokenizer.encode(query, docs[key]) for key in keys]
            logits, _ = self._infer(pairs, "pair")
            if (
                logits.shape not in {(len(keys),), (len(keys), 1)}
                or not self._np.isfinite(logits).all()
            ):
                raise ValueError("expected one finite score per query-document pair")
            scores.update(zip(keys, logits.reshape(-1), strict=True))
        return sorted(head, key=lambda key: -scores[key]) + order[depth:]


class Retrieval:
    """Optional remote rank data, always confined to the caller's current candidate set."""

    def __init__(self, model_dir, rerank_dir, scope, *, postgres=False, redis=False):
        if (postgres or redis) and not model_dir:
            raise ValueError("--pgvector / --redis 需要 --semantic")
        self.encoder = LocalRanker(model_dir) if model_dir else None
        self.cross = CrossEncoder(rerank_dir) if rerank_dir else None
        self.cache = None
        if postgres or redis:
            from .retrieval_store import RankCache, VectorIndex, digest

            namespace = digest(["v1", scope, self.encoder.fingerprint()])
            if postgres:
                self.encoder.index = VectorIndex(namespace)
            if redis:
                # Retire rankings computed with mixed query batches, not passage vectors.
                cross = self.cross.fingerprint() if self.cross else None
                self.cache = RankCache(digest(["rank-v2", namespace, postgres, cross]))

    def rank_many(self, queries, docs):
        if not docs:
            return [[] for _ in queries]
        active = list(dict.fromkeys(q for q in queries if q.strip()))
        results = {}
        if self.cache or (self.encoder and self.encoder.index):
            require_safe([active, docs])
        if self.cache:
            results = self.cache.read(active, docs)
        missing = [q for q in active if q not in results]
        if missing:
            orders = (
                self.encoder.rank_many(missing, docs)
                if self.encoder
                else [rank(q, docs) for q in missing]
            )
            for q, order in zip(missing, orders, strict=True):
                if self.cross:
                    order = self.cross.rerank(q, docs, order)
                results[q] = order
            if self.cache:
                self.cache.write({q: results[q] for q in missing}, docs)
        return [results.get(q, []).copy() for q in queries]
