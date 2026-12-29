"""Lifecycle invariants. Clock and operation sequences are inputs, never model outputs."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory

from reporelay.memory import Notebook
from reporelay.ranking import LocalRanker

from .prepare_bge import CACHE, check

DATA = Path(__file__).parent / "data/lifecycle.json"
MODES = ("flat", "ttl", "relay")


def replay(db, case, encoder):
    now = 0
    book = Notebook(db, case["id"], ranker=encoder, clock=lambda: now)
    versions = {}
    pins = {}
    expected = case["expect"]
    for i, (op, key, *args) in enumerate(case["events"]):
        old = versions.get(key, 0)
        if op == "put":
            versions[key] = book.put(key, args[0], expected=old)
        elif op == "override":
            versions[key] = book.put(key, args[0], expected=old, temporary=True, ttl=args[1])
        elif op == "restore":
            now = case["at"]
            versions[key] = book.restore(key, expected=old, base=args[0])
        elif op == "drop":
            versions[key] = book.drop(key, expected=old)
        elif op == "publish":
            token = book.prepare([key])["token"]
            pins[key] = book.publish(key, [key], token=token, expected=0)
        elif op == "edge":
            prior = book.edges()
            try:
                book.connect(key, args[0], kind=args[1])
            except ValueError as exc:
                if not expected["edge_error"] or i != len(case["events"]) - 1:
                    raise
                return {"edge_error": str(exc), "rolled_back": book.edges() == prior}
        else:
            raise ValueError(op)
    if expected["edge_error"]:
        return {"edge_error": None, "rolled_back": False}
    now = case["at"]
    # All three arms share revisions, withdrawals, query, ranker, k and text budget.
    # history is the intentionally time-blind, last-version-only projection.
    latest = {k: book.history(k)[-1] for k in sorted(versions)}
    flat = {k: v for k, v in latest.items() if "text" in v}
    ttl = {v["key"]: v for v in book.list_current() if v["status"] == "ok"}
    q, k = case["query"], case["limit"]
    result = {}
    for label, projection in (("flat", flat), ("ttl", ttl)):
        if sum(len(row["text"]) for row in projection.values()) > 4000:
            raise ValueError("case exceeds common search budget")
        order = book._rank([q], projection, False)[0]
        result[label] = [projection[key] for key in order[:k]]
    result["relay"] = book.search(q, limit=k, budget=4000)
    rows = {"flat_candidates": len(flat), "ttl_candidates": len(ttl), "limit": k}
    for mode, items in result.items():
        ids = [f"{v['key']}@{v['rev']}" for v in items]
        bad = expected["forbidden_together"]
        rows[mode] = {
            "selected": ids,
            "unsafe": set(bad) <= {v["key"] for v in items} if bad else None,
            "complete": set(expected["must"]) <= set(ids) if expected["must"] else None,
        }
    if case["kind"] in ("override_active", "restore"):
        expected_body = case["events"][1 if case["kind"] == "override_active" else 0][2]
        rows["content_matches"] = book.get("run").get("text") == expected_body
        if not rows["content_matches"]:
            raise ValueError("Incorrect temporary or restored body")
    if expected["must"]:
        try:
            ready = book.prepare(["run"])["members"]
            rows["specified_target"] = [f"{key}@{value}" for key, value in ready.items()]
        except ValueError as exc:
            rows["specified_target"] = []
            rows["prepare_error"] = str(exc)
    if pins:
        try:
            book.resolve(pins)
            rows["pinned_error"] = None
        except ValueError as exc:
            rows["pinned_error"] = str(exc)
    return rows


def run():
    check()
    encoder = LocalRanker(CACHE)
    cases = json.loads(DATA.read_text(encoding="utf-8"))
    if len(cases) != 50 or len({c["id"] for c in cases}) != len(cases):
        raise ValueError("expected 50 different case IDs")
    with TemporaryDirectory() as tmp:
        rows = [
            dict(
                id=c["id"],
                kind=c["kind"],
                expect=c["expect"],
                result=replay(Path(tmp) / f"case-{i}.db", c, encoder),
            )
            for i, c in enumerate(cases)
        ]
    graphs = [r for r in rows if r["expect"]["edge_error"]]
    danger = [r for r in rows if r["expect"]["forbidden_together"]]
    normal = [r for r in rows if r["expect"]["must"]]
    needs = [r for r in normal if len(r["expect"]["must"]) > 1]
    conflicts = [r for r in danger if r["kind"] == "excludes"]
    summary = {}
    for mode in MODES:
        summary[mode] = dict(
            unsafe=sum(r["result"][mode]["unsafe"] for r in danger),
            incomplete=sum(not r["result"][mode]["complete"] for r in normal),
            prerequisites=sum(r["result"][mode]["complete"] for r in needs),
            with_command=sum("run@1" in r["result"][mode]["selected"] for r in needs),
            by_kind={
                key: sum(r["result"][mode]["unsafe"] for r in danger if r["kind"] == key)
                for key in sorted({r["kind"] for r in danger})
            },
        )
    return dict(
        summary=summary,
        explicit_ok=sum(
            set(r["result"]["specified_target"]) == set(r["expect"]["must"]) for r in normal
        ),
        missed=[r["id"] for r in normal if not r["result"]["relay"]["complete"]],
        negative=len(danger),
        all_fit=sum(r["result"]["flat_candidates"] <= r["result"]["limit"] for r in danger),
        body_checks=sum(r["result"].get("content_matches", False) for r in normal),
        positive=len(normal),
        needs=len(needs),
        edge_errors=sum(
            r["result"]["edge_error"] == r["expect"]["edge_error"] and r["result"]["rolled_back"]
            for r in graphs
        ),
        edges=len(graphs),
        pin_blocks=sum(r["result"]["pinned_error"] == "incompatible groups" for r in conflicts),
        conflicts=len(conflicts),
        cases=rows,
    )


def report(data):
    def ratio(n, k):
        return f"{n}/{k} ({n / k:.1%})" if k else "—"

    out = [
        "## 3B · 记忆时效与依赖契约",
        "",
        "五个研发主题各回放十条预设轨迹。各组共用相同的最新版本、查询、BGE + BM25 + RRF、名额与充足的文本预算。Flat 只取未删除的最新正文，TTL 组再按真实账本状态过滤。完整组走 Notebook.search。前两组没有图约束，仅用来定位机制贡献。",
        "",
        "| 检查项 | Flat Top-K | 最新版 + TTL | RepoRelay |",
        "|---|---:|---:|---:|",
    ]
    for key, label, total in [
        ("unsafe", "负例违规返回 ↓", "negative"),
        ("incomplete", "正例所需材料未齐 ↓", "positive"),
        ("prerequisites", "有效的命令与前提全部找齐 ↑", "needs"),
    ]:
        out.append(
            "| "
            + label
            + " | "
            + " | ".join(ratio(data["summary"][m][key], data[total]) for m in MODES)
            + " |"
        )
    out.append(
        "| 在已选中命令的前提下，前提全部齐备 ↑ | "
        + " | ".join(
            ratio(data["summary"][m]["prerequisites"], data["summary"][m]["with_command"])
            for m in MODES
        )
        + " |"
    )
    for key, label in [
        ("expiry_boundary", "恰好到期仍返回命令"),
        ("requires_drop", "前提被撤销仍返回命令"),
        ("requires_revised", "前提换版未重绑仍返回命令"),
        ("excludes", "两项互斥内容同时出现"),
    ]:
        n = sum(r["kind"] == key for r in data["cases"])
        out.append(
            "| "
            + label
            + " | "
            + " | ".join(ratio(data["summary"][m]["by_kind"][key], n) for m in MODES)
            + " |"
        )
    out += [
        "",
        f"负例中 {data['all_fit']}/{data['negative']} 例的候选数没有超过 K，扁平组会自然取回全部候选。这个差距是刻意施加的约束压力，不是生产环境违规频率。另核对了 {data['body_checks']} 个临时生效与确认恢复的正文。",
        "",
        f"单独指定有效目标，直接调用 prepare 的闭包正确 {data['explicit_ok']}/{data['positive']}。检索未齐的正例为 "
        + ("、".join(data["missed"]) or "无")
        + "。若无关候选先占用名额，即使命令本身被检索到，也可能无法连同必需前提一起装入。",
        "",
        f"另外，建边时缺端点或出现环，正确拒绝并保持原图 {data['edge_errors']}/{data['edges']}。同时请求两份互斥交接时，resolve 整包阻断 {data['pin_blocks']}/{data['conflicts']}。该检查复用互斥场景，不重复计入样本量。",
        "",
        "正例包含临时覆盖生效、人工恢复、一步与两步前提。未齐可能来自检索漏召或预算选择，不能统称错误拒绝。负例以违规键实际出现在返回中为准；检索跳过某项不代表整次请求被拒绝。这些是已声明关系的契约检查，不能推断未知项目的自动约束发现能力。",
    ]
    return "\n".join(out)
