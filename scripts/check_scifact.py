"""Small paired retrieval check on BEIR SciFact. No generated queries, no LLM."""

import hashlib
import json
import math
import os
import sys
from collections import defaultdict
from pathlib import Path
from statistics import mean
from zipfile import ZipFile

from reporelay.memory.ranking import rank
from reporelay.ranking import Retrieval

SHA256 = "536e14446a0ba56ed1398ab1055f39fe852686ecad24a6306c80c490fa8e0165"


def scores(order, relevant):
    top = [i for i, d in enumerate(order[:10], 1) if d in relevant]

    def dcg(indices):
        return sum(1 / math.log2(i + 1) for i in indices)

    return {
        "recall@5": sum(i <= 5 for i in top) / len(relevant),
        "mrr@10": 1 / top[0] if top else 0,
        "ndcg@10": dcg(top) / dcg(range(1, min(10, len(relevant)) + 1)),
    }


def main(archive, models):
    if hashlib.sha256(archive.read_bytes()).hexdigest() != SHA256:
        raise ValueError("Check BEIR SciFact archive digest")
    with ZipFile(archive) as z:

        def rows(name):
            return map(json.loads, z.read("scifact/" + name + ".jsonl").splitlines())

        docs = {r["_id"]: r["title"] + "\n" + r["text"] for r in rows("corpus")}
        questions = {r["_id"]: r["text"] for r in rows("queries")}
        gold = defaultdict(set)
        for line in z.read("scifact/qrels/test.tsv").decode().splitlines()[1:]:
            q, doc, value = line.split()
            if int(value) > 0:
                gold[q].add(doc)
    ids = sorted(gold, key=lambda s: hashlib.sha256(s.encode()).digest())[:12]
    queries = [questions[q] for q in ids]
    baseline = [rank(q, docs) for q in queries]
    hybrid = Retrieval(models / "bi", None, "scifact-v1", postgres=True)
    fused = hybrid.rank_many(queries, docs)
    full = Retrieval(models / "bi", models / "cross", "scifact-v1", postgres=True, redis=True)
    final = full.rank_many(queries, docs)
    if full.cache.read(queries, docs) != dict(zip(queries, final, strict=True)):
        raise RuntimeError("Redis orders do not match")
    variants = {"bm25": baseline, "rrf": fused, "rrf_cross": final}
    result = {
        "archive_sha256": SHA256,
        "corpus_size": len(docs),
        "test_queries": len(gold),
        "sample_size": len(ids),
        "encoder": full.encoder.fingerprint(),
        "reranker": full.cross.fingerprint(),
        "summary": {},
        "ranks": {},
    }
    for name, orders in variants.items():
        records = [scores(order, gold[q]) for q, order in zip(ids, orders, strict=True)]
        result["summary"][name] = {k: round(mean(r[k] for r in records), 4) for k in records[0]}
        result["ranks"][name] = {
            q: [i for i, key in enumerate(order[:10], 1) if key in gold[q]]
            for q, order in zip(ids, orders, strict=True)
        }
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(os.environ["REPORELAY_MODELS"]))
