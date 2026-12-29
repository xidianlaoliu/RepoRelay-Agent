"""Paired single-query vs batched ranker calls inside Notebook.discover."""

import hashlib
import json
import math
import os
import platform
import random
import sqlite3
import statistics
import sys
import tempfile
import time
from contextlib import contextmanager
from importlib.metadata import version
from pathlib import Path

from reporelay.memory import Notebook
from reporelay.ranking import LocalRanker

from .prepare_bge import ASSETS, CACHE, CONFIG, MODEL_ID, REVISION, check

HERE = Path(__file__).resolve().parent
FIXTURE = HERE / "data/retrieval_cases.json"
ROUNDS = 5
ARMS = ("baseline", "reporelay")


@contextmanager
def _observe():
    """Observe the real Python frames without changing the model, ranker or dispatch."""
    mon = sys.monitoring
    tool = next((t for t in (3, 4) if mon.get_tool(t) is None), None)
    if tool is None:
        raise RuntimeError("A free CPython monitoring slot is required")
    encode, rank = LocalRanker._encode.__code__, Notebook._rank.__code__
    stats = {}

    def start(code, offset):
        stats["started"] = time.perf_counter_ns()

    def returned(code, offset, result):
        if code is rank:
            stats["orders"] = result
        elif code is encode:
            stats["encode_ns"] += time.perf_counter_ns() - stats["started"]
            stats["encode_calls"] += 1

    events = mon.events
    mon.use_tool_id(tool, "reporelay_retrieval")
    try:
        mon.register_callback(tool, events.PY_START, start)
        mon.register_callback(tool, events.PY_RETURN, returned)
        mon.set_local_events(tool, encode, events.PY_START | events.PY_RETURN)
        mon.set_local_events(tool, rank, events.PY_RETURN)
        yield stats
    finally:
        mon.set_local_events(tool, rank, 0)
        mon.set_local_events(tool, encode, 0)
        mon.register_callback(tool, events.PY_START, None)
        mon.register_callback(tool, events.PY_RETURN, None)
        mon.free_tool_id(tool)


def _populate(book, data):
    labels = []
    for group, entries in data["groups"].items():
        keys = []
        for name, body in entries.items():
            key = group + "." + name
            keys.append(key)
            labels.append(key)
            book.put(key, body, expected=0)
        book.publish(group, keys, expected=0, token=book.prepare(keys)["token"])
    if len(set(labels)) != 300 or len(book.catalog()) != len(data["groups"]):
        raise RuntimeError("Incomplete retrieval corpus")
    return labels


def _trial(book, encoder, data, queries, arm, stats):
    # Bound __call__ exposes only the real unbatched callable to Notebook._rank.
    book.ranker = encoder.__call__ if arm == "baseline" else encoder
    stats.clear()
    stats.update(encode_ns=0, encode_calls=0)
    t0 = time.perf_counter_ns()
    groups = book.discover(queries, limit=data["display_limit"])
    elapsed = time.perf_counter_ns() - t0
    orders = stats["orders"]
    if len(orders) != len(queries) or any(len(seq) != 300 for seq in orders):
        raise RuntimeError("Missing query or unavailable document")
    if not 0 < stats["encode_ns"] <= elapsed or len(groups) != data["display_limit"]:
        raise RuntimeError("Invalid timing or incomplete group display")
    return {
        "elapsed_ns": elapsed,
        "encode_ns": stats["encode_ns"],
        "encode_calls": stats["encode_calls"],
        "top_k": [seq[: data["top_k"]] for seq in orders],
        "display": [[g["group"], g["group_rev"]] for g in groups],
        "groups": groups,
    }


def _compare(pair):
    a, b = (pair[name] for name in ARMS)
    questions = list(zip(a["top_k"], b["top_k"], strict=True))
    return {
        "different_query_indices": [i for i, (x, y) in enumerate(questions) if x != y],
        "matching_sets": sum(set(x) == set(y) for x, y in questions),
        "mean_overlap_at_k": statistics.mean(len(set(x) & set(y)) / len(x) for x, y in questions),
        "same_display": a["display"] == b["display"],
        "same_display_including_hits": a["groups"] == b["groups"],
    }


def _summary(rounds, count):
    timing = {}
    for arm in ARMS:
        values = [r[arm]["elapsed_ns"] / 1e6 for r in rounds]
        timing[arm] = dict(
            mean_ms=statistics.mean(values),
            median_ms=statistics.median(values),
            min_ms=min(values),
            max_ms=max(values),
            p95_ms=sorted(values)[math.ceil(0.95 * len(values)) - 1],
            mean_encoding_ms=statistics.mean(r[arm]["encode_ns"] / 1e6 for r in rounds),
        )
    base, batch = (timing[k] for k in ARMS)
    comparisons = [r["comparison"] for r in rounds]
    n = len(rounds) * count
    mismatch = sum(len(c["different_query_indices"]) for c in comparisons)
    return {
        **timing,
        "speedup_by_mean": base["mean_ms"] / batch["mean_ms"],
        "mean_drop_pct": 100 * (1 - batch["mean_ms"] / base["mean_ms"]),
        "p95_drop_pct": 100 * (1 - batch["p95_ms"] / base["p95_ms"]),
        "matching_top_k": n - mismatch,
        "queries_compared": n,
        "ordered_top_k_rate": (n - mismatch) / n,
        "mean_overlap_at_k": statistics.mean(c["mean_overlap_at_k"] for c in comparisons),
        "matching_displays": sum(c["same_display"] for c in comparisons),
        "matching_with_hits": sum(c["same_display_including_hits"] for c in comparisons),
        "display_rate": statistics.mean(c["same_display"] for c in comparisons),
    }


def run():
    check()
    source = FIXTURE.read_bytes()
    data = json.loads(source)
    seed = data["seed"]
    encoder = LocalRanker(CACHE)
    session = encoder._session
    options = session.get_session_options()
    result = {
        "seed": seed,
        "fixture_sha256": hashlib.sha256(source).hexdigest(),
        "model": {
            "id": MODEL_ID,
            "revision": REVISION,
            "sha256": {name: asset[1] for name, asset in ASSETS.items()},
            "config": CONFIG,
        },
        "environment": {
            "python": platform.python_version(),
            "system": platform.system(),
            "machine": platform.machine(),
            "logical_cpus": os.cpu_count(),
            "sqlite": sqlite3.sqlite_version,
            "providers": session.get_providers(),
            "intra_op_num_threads": options.intra_op_num_threads,
            "inter_op_num_threads": options.inter_op_num_threads,
            **{name: version(name) for name in ("onnxruntime", "tokenizers", "numpy")},
        },
        "top_k": data["top_k"],
        "display_limit": data["display_limit"],
        "warmups": 1,
        "rounds": ROUNDS,
        "loads": [],
    }
    rng = random.Random(seed)
    with tempfile.TemporaryDirectory(dir=HERE) as directory:
        book = Notebook(Path(directory) / "scratch.sqlite", "benchmark")
        labels = _populate(book, data)
        result.update(facts=len(labels), groups=len(book.catalog()))
        with _observe() as stats:
            for count in data["loads"]:
                queries = data["queries"][:count]
                if len(set(queries)) != count:
                    raise ValueError("Expected distinct queries")
                warmup = [
                    _trial(book, encoder, data, queries, arm, stats)["elapsed_ns"] for arm in ARMS
                ]
                offset = rng.randrange(2)
                rounds = []
                for index in range(ROUNDS):
                    order = ARMS if (index + offset) % 2 == 0 else ARMS[::-1]
                    pair = {"order": list(order)}
                    for arm in order:
                        pair[arm] = _trial(book, encoder, data, queries, arm, stats)
                    pair["comparison"] = _compare(pair)
                    rounds.append(pair)
                result["loads"].append(
                    {
                        "count": count,
                        "queries": queries,
                        "warmup_ns": dict(zip(ARMS, warmup, strict=True)),
                        "rounds": rounds,
                        "summary": _summary(rounds, count),
                    }
                )
    return result


def report(data):
    env = data["environment"]
    model = data["model"]
    lines = [
        "## 实验 2 · 多问检索的文档编码复用",
        "",
        f"固定 {data['facts']} 条合成交接记录，发布到 {data['groups']} 组。每批最多展示 {data['display_limit']} 组。每档双方各预热一次，随后交错运行 {data['rounds']} 轮。下表为整批 discover 延迟，单位 ms。",
        "",
        f"模型 `{model['id']}`，量化 ONNX，版本 `{model['revision']}`。ONNX Runtime {env['onnxruntime']}，{', '.join(env['providers'])}，分词器 {env['tokenizers']}，NumPy {env['numpy']}，池化 {model['config']['pooling']}，编码批量 {model['config']['batch_size']}。未接入外部索引、Redis 或精排。",
        "",
        "| 问数 | 路径 | 平均 | 中位数 | 最小 | 最大 | P95 | 编码平均 |",
        "| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for load in data["loads"]:
        for arm, name in zip(ARMS, ("Baseline 逐问", "RepoRelay 批量"), strict=True):
            s = load["summary"][arm]
            labels = ("mean_ms", "median_ms", "min_ms", "max_ms", "p95_ms", "mean_encoding_ms")
            lines.append(
                f"| {load['count']} | {name} | " + " | ".join(f"{s[k]:.2f}" for k in labels) + " |"
            )
    lines.extend(
        [
            "",
            "| 问数 | 平均降幅 | P95 降幅 | 平均加速比 | Top-K 有序一致 | Top-K 平均重叠 | 展示组序列一致 | 含组内命中序列完全一致 |",
            "| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
    )
    for load in data["loads"]:
        s = load["summary"]
        lines.append(
            f"| {load['count']} | {s['mean_drop_pct']:.2f}% | {s['p95_drop_pct']:.2f}% | "
            f"{s['speedup_by_mean']:.2f}× | {s['matching_top_k']}/{s['queries_compared']} "
            f"({s['ordered_top_k_rate']:.1%}) | {s['mean_overlap_at_k']:.1%} | "
            f"{s['matching_displays']}/{data['rounds']} ({s['display_rate']:.1%}) | "
            f"{s['matching_with_hits']}/{data['rounds']} |"
        )
    lines += [
        "",
        f"K={data['top_k']}，逐问按事实键顺序比较，展示按组名与版本顺序比较。三档复用同一题单的前缀，重复轮次不代表新增问题。逐轮名次、组成员及差异见 [原始记录](results/retrieval.json)。",
        "",
        "编码计时覆盖分词、推理、池化和归一化。两侧都逐问重算 BM25，复用路径按单问形状处理每个问题，同一批文档只编码一次。5 轮的最近秩 P95 等于最大值，只作探索性描述。名次一致性不衡量语义正确率，量化、补齐长度和矩阵运算可能影响近邻排序。详见[实验说明](retrieval.md)。",
    ]
    return "\n".join(lines)


if __name__ == "__main__":
    data = run()
    out = HERE / "results" / "retrieval.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(
        json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8"
    )
    print(report(data))
