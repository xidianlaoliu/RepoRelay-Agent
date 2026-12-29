"""Untimed query-batching diagnostic. Keep the production document path and RRF."""

import hashlib
import json
import sys
import tempfile
from itertools import combinations
from pathlib import Path

import numpy as np

from reporelay.memory import Notebook
from reporelay.memory.ranking import rank
from reporelay.ranking import LocalRanker, rrf

from .prepare_bge import CACHE, check
from .retrieval import FIXTURE, HERE, _populate


def _semantic(encoder, vectors, docs):
    # Keep a reference to each actual document batch returned inside _local.
    # Observe the outputs without changing model methods, inputs, or return values.
    mon = sys.monitoring
    tool = next((t for t in (3, 4) if mon.get_tool(t) is None), None)
    if tool is None:
        raise RuntimeError("A free CPython monitoring slot is required")
    encode = LocalRanker._encode.__code__
    batches = []

    def observe(code, offset, rows):
        batches.append(rows)

    mon.use_tool_id(tool, "reporelay_batch_diagnostic")
    try:
        mon.register_callback(tool, mon.events.PY_RETURN, observe)
        mon.set_local_events(tool, encode, mon.events.PY_RETURN)
        orders = encoder._local(vectors, docs)
    finally:
        mon.set_local_events(tool, encode, 0)
        mon.register_callback(tool, mon.events.PY_RETURN, None)
        mon.free_tool_id(tool)

    # Diagnostic magnitudes only. Ordering always comes from _local and rrf.
    cosines = np.concatenate(
        [
            np.concatenate([vectors[i : i + 1] @ batch.T for i in range(len(vectors))])
            for batch in batches
        ],
        axis=1,
    )
    fingerprint = hashlib.sha256(np.concatenate(batches).tobytes()).hexdigest()
    return orders, cosines, fingerprint


def _compare(query, docs, vectors, single, batch, i, k):
    lexical = rank(query, docs)
    before, after = (rrf(lexical, source[0][i]) for source in (single, batch))
    candidates = list(dict.fromkeys(before[:k] + after[:k]))
    column = {name: j for j, name in enumerate(docs)}
    detail = {}
    for key in candidates:
        detail[key] = {
            "lexical_rank": lexical.index(key) + 1 if key in lexical else None,
            "semantic_ranks": [source[0][i].index(key) + 1 for source in (single, batch)],
            "fused_ranks": [order.index(key) + 1 for order in (before, after)],
            "cosines": [float(source[1][i, column[key]]) for source in (single, batch)],
        }
    swaps = []
    for a, b in combinations(candidates, 2):
        if before.index(a) > before.index(b):
            a, b = b, a
        if after.index(a) < after.index(b):
            continue
        swaps.append(
            {
                "pair": [a, b],
                "crossed_k": before.index(b) >= k and after.index(a) >= k,
                "cosine_gap_a_minus_b": [
                    x - y for x, y in zip(detail[a]["cosines"], detail[b]["cosines"], strict=True)
                ],
            }
        )
    return {
        "query": query,
        "single_top_k": before[:k],
        "batch_top_k": after[:k],
        "query_vector_l2_delta": float(np.linalg.norm(vectors[0][i] - vectors[1][i])),
        "max_absolute_cosine_delta": float(np.abs(single[1][i] - batch[1][i]).max()),
        "top_k_order_equal": before[:k] == after[:k],
        "top_k_set_equal": set(before[:k]) == set(after[:k]),
        "details": detail,
        "swaps": swaps,
    }


def run(reference=None):
    check()
    source = FIXTURE.read_bytes()
    fixture = json.loads(source)
    if reference is None:
        reference = json.loads((HERE / "results" / "retrieval.json").read_text(encoding="utf-8"))
    if reference["fixture_sha256"] != hashlib.sha256(source).hexdigest():
        raise ValueError("Rerun retrieval before diagnosing a changed fixture")
    encoder = LocalRanker(CACHE)
    with tempfile.TemporaryDirectory(dir=HERE) as folder:
        book = Notebook(Path(folder) / "diagnosis.sqlite", "benchmark")
        _populate(book, fixture)
        with book._tx() as conn:
            _, items = book._published(conn)
        # Same key-prefixed input and insertion order as Notebook._rank.
        docs = {key: key + "\n" + row["text"] for key, row in items.items()}
    out = {
        "fixture_sha256": reference["fixture_sha256"],
        "model": reference["model"],
        "top_k": reference["top_k"],
        "document_order": list(docs),
        "loads": [],
    }
    for load in reference["loads"]:
        qs = load["queries"]
        vectors = (
            np.concatenate([encoder._encode([q], query=True) for q in qs]),
            encoder._encode(qs, query=True),
        )
        single, batch = (_semantic(encoder, mat, docs) for mat in vectors)
        if single[2] != batch[2]:
            raise RuntimeError(
                "Document vectors changed. Attribution to query encoding is invalid."
            )
        details = [
            _compare(q, docs, vectors, single, batch, i, out["top_k"]) for i, q in enumerate(qs)
        ]
        comparisons = {}
        for arm, name in (("baseline", "single"), ("reporelay", "single")):
            comparisons[arm + "_matches"] = sum(
                d[name + "_top_k"] == pair[arm]["top_k"][i]
                for pair in load["rounds"]
                for i, d in enumerate(details)
            )
        out["loads"].append(
            {
                "count": len(qs),
                "document_vectors_sha256": single[2],
                "query_vector_changes": sum(d["query_vector_l2_delta"] > 0 for d in details),
                "order_changes": sum(not d["top_k_order_equal"] for d in details),
                "set_changes": sum(not d["top_k_set_equal"] for d in details),
                "main_comparisons_per_arm": len(qs) * len(load["rounds"]),
                **comparisons,
                "details": details,
            }
        )
    return out


def report(data):
    k = data["top_k"]
    lines = [
        "### 实验 2 的反事实检查 · 如果仍将问题拼批会怎样？",
        "",
        "固定候选、文档批次、逐行点积形状与 BM25。两侧都只编码一遍文档，逐字节核对文档向量摘要。对照问题单独编码与假设重新开启问题拼批。最后两列检验单独编码能否复现本轮主表的两种路径。本诊断不纳入计时。",
        "",
        f"| 问数 | 问题向量变化 | Top-{k} 次序变化 | Top-{k} 集合变化 | 单编复现逐问 | 单编复现文档复用 |",
        "| ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    example = None
    for load in data["loads"]:
        n = load["count"]
        total = load["main_comparisons_per_arm"]
        lines.append(
            f"| {n} | {load['query_vector_changes']}/{n} | {load['order_changes']}/{n} | "
            f"{load['set_changes']}/{n} | {load['baseline_matches']}/{total} | "
            f"{load['reporelay_matches']}/{total} |"
        )
        if example is None:
            example = next(
                ((n, d, s) for d in load["details"] for s in d["swaps"] if s["crossed_k"]), None
            )
    if example is not None:
        n, d, s = example
        a, b = s["pair"]
        ag, bg = s["cosine_gap_a_minus_b"]
        lo, hi = (d["details"][key]["fused_ranks"] for key in (a, b))
        lines += [
            "",
            f"例如 {n} 问中的“{d['query']}”在反事实拼批时发生跨界换位。`{a}` 从第 {lo[0]} 名变为第 {lo[1]} 名，"
            f"`{b}` 从第 {hi[0]} 名变为第 {hi[1]} 名。两条记录的余弦相似度之差（前者减后者）"
            f"由 {ag:+.6f} 变为 {bg:+.6f}。名次来自 RRF 融合，不能仅从余弦差计算。",
        ]
    lines += [
        "",
        "复现列的分母包括主表重复测量。控制实验可以定位当前模型对问题分批方式的敏感性，无法单独区分动态量化、补齐和底层算子各自的影响。[查看逐问向量差、余弦差与换位](results/retrieval_diagnostic.json)。",
    ]
    return "\n".join(lines)


if __name__ == "__main__":
    data = run()
    (HERE / "results" / "retrieval_diagnostic.json").write_text(
        json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8"
    )
    print(report(data))
