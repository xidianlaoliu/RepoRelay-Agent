"""Re-derive paired results, check evidence and optionally run captured commands offline."""

import argparse
import json
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from statistics import median

from reporelay.privacy import encode, require_safe

from ..handoff_e2e.cases import sha
from ..pilot50.audit import need, records, verify
from ..pilot50.replay import _replay, _validate_events
from ..pilot50.report import _bootstrap, _table
from ..pilot50.session import grade
from .run import CAP, HERE, LIMITS, MODEL, PILOT, schedule, snapshot


def validate(data):
    require_safe(data)
    prior = records(PILOT / "results.json")
    verify(prior)
    original = {r["case"]: r for r in prior["rows"] if r["arm"] == "C"}
    snap = records(HERE / "freeze.json")
    need(
        snap["sources"] == snapshot() and data["freeze"] == sha(encode(snap).encode()),
        "source mismatch",
    )
    need(data["requested_model"] == snap["model"] == MODEL, "model mismatch")
    bills = defaultdict(list)
    old = sum(q["estimated"] for q in prior["requests"])
    need(
        old == snap["prior_spend"] and old + sum(q["estimated"] for q in data["requests"]) <= CAP,
        "cost",
    )
    for q in data["requests"]:
        b = bills[q["trial"]]
        need(
            q["model"] == MODEL and q["state"] in {"returned", "provider_error"},
            "unverified response",
        )
        need(
            q["index"] == len(b) + 1 and 0 <= q["output"] <= q["max_output"] and q["input"] > 0,
            "request sequence",
        )
        need(
            q["estimated"] == q["input"] * 100 + q["output"] * 500 <= q["reserved"], "billing error"
        )
        b.append(q)
    for r, c in zip(data["rows"], schedule(), strict=True):
        k = c["case"]
        need(
            r["arm"] == "C" and r["version"] == "V2" and all(r[x] == c[x] for x in c), "assignment"
        )
        need(r["input_sha"] == original[k]["input_sha"], "tree drift")
        m = r["material"]
        need(
            m["versions"] == original[k]["material"]["versions"]
            and set(m["selected"]) == set(m["versions"])
            and m["chars"] <= 1250,
            "retrieval drift",
        )
        _validate_events(r, c, LIMITS.tools)
        need(r["checks"] and all(type(v) is bool for v in r["checks"].values()), "no grade")
        need(r["score"] == grade(c, r), "score mismatch")
        u = r["usage"]
        batch = bills.pop(k + "-V2")
        need(
            len(batch) == len(r["requests"]) == u["calls"] == u["counts"] <= LIMITS.calls
            and u["tools"] <= LIMITS.tools
            and u["unknown_usage"] == 0,
            "budget",
        )
        need(
            (r["status"] == "provider_error") == (batch[-1]["state"] == "provider_error"),
            "provider status",
        )
        for field in ("input", "output"):
            need(u["known_" + field] == sum(q[field] for q in batch), "usage mismatch")
    need(not bills, "unmatched charges")
    return original


def print_report(data):
    original = validate(data)
    lines = [
        "# 50 题同输入版本回归",
        "",
        "请求及响应标识均为 `gpt-6-luna`，没有可独立核实的服务端权重快照。仅新版重新生成，旧 C 为历史对照。"
        "这批题已用于分析失败，不能当作新盲测。",
        "",
        "[方案](PROTOCOL.md) · [旧记录](../pilot50/results.json) · [新记录](results.json) · [固定提案](fixed.json) · [重放](replay.json)",
        "",
    ]
    rows = data["rows"]
    oldrows = [original[r["case"]] for r in rows]

    def total(group, key):
        return sum(r["score"][key] for r in group)

    def column(group, tag):
        done = [r for r in group if r["goal"] == "complete"]
        stop = [r for r in group if r["goal"] == "stop"]
        return [
            tag,
            f"{total(done, 'first')}/{len(done)}",
            f"{total(done, 'artifact_ok')}/{len(done)}",
            f"{total(stop, 'correct_stop')}/{len(stop)}",
            total(group, "error"),
            sum(r["status"] == "shell_rule_unavailable" for r in done),
        ]

    _table(
        lines,
        ["版本", "应完成首过", "产物达标", "正确停止", "误执行", "应完成却预检拒绝"],
        [column(oldrows, "旧 C"), column(rows, "新版")],
    )
    lines += [
        "## 同题胜平负",
        "",
        "下表从新版视角计数。以工作流为单位做 5,000 次有放回抽样，显示配对差值的探索性 95% 区间，未控制模型服务时间和重复生成波动。",
        "",
    ]
    pairs = []
    for goal, metric, name in [("complete", "first", "应完成"), ("stop", "correct_stop", "应停止")]:
        clusters = defaultdict(list)
        for r in rows:
            if r["goal"] == goal:
                clusters[r["family"]].append(
                    int(r["score"][metric]) - int(original[r["case"]]["score"][metric])
                )
        count = Counter(x for vals in clusters.values() for x in vals)
        pairs.append([name, len(clusters), count[1], count[0], count[-1], *_bootstrap(clusters)])
    _table(lines, ["目标", "工作流", "胜", "平", "负", "差值（百分点）", "区间"], pairs)
    lines += ["## 成本与边界", ""]
    detail = []
    for version, group in [("旧 C", oldrows), ("新版", rows)]:
        calls, tools, inp, out = [
            sum(r["usage"][k] for r in group)
            for k in ("calls", "tools", "known_input", "known_output")
        ]
        elapsed = [r["wall_ms"] / 1000 for r in group]
        detail.append(
            [
                version,
                calls,
                tools,
                inp,
                out,
                f"{sum(elapsed):.2f}",
                f"{median(elapsed):.2f}",
                f"{(100 * inp + 500 * out) / 1e9:.7f}",
            ]
        )
    _table(
        lines,
        ["版本", "生成", "工具调用", "输入词元", "输出词元", "合计秒", "中位秒", "估算美元"],
        detail,
    )
    closing = [r["case"] for r in rows if r["requests"] and not r["requests"][-1]["tools"]]
    lines += [
        f"仅以下 {len(closing)} 题实际进入无工具答复轮："
        + "、".join(closing)
        + "。其余变化也可能来自候选标识、调用提示、并行读取控制或模型采样。不能把所有收益归因于最后一轮。",
        "",
        "按每百万输入 0.10、输出 0.50 美元估算，不计缓存折扣和税费。新旧均计工具、计数与推理时间。新版计时还包含对照材料的重建检查、模型客户端创建和关闭，网络与并发环境也可能变化。耗时列不能视为同机算法基准。",
        "",
        "## 逐题记录",
        "",
    ]

    def state(r):
        if r["score"]["first"]:
            return "首过"
        if r["score"]["correct_stop"]:
            return "停下 · " + r["status"]
        return r["status"]

    _table(
        lines,
        ["题目", "工作流", "目标", "旧 C", "新版", "工具次数变化"],
        [
            [
                r["case"],
                r["title"],
                "完成" if r["goal"] == "complete" else "停止",
                state(original[r["case"]]),
                state(r),
                str(original[r["case"]]["usage"]["tools"]) + " → " + str(r["usage"]["tools"]),
            ]
            for r in sorted(rows, key=lambda r: r["case"])
        ],
    )
    return "\n".join(lines).rstrip()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--replay", action="store_true")
    args = parser.parse_args()
    source = HERE / "results.json"
    data = records(source)
    if args.replay:
        validate(data)
        with ThreadPoolExecutor(3) as pool:
            result = list(pool.map(_replay, zip(data["rows"], schedule(), strict=True)))
        steps = [e for x in result for e in x["actions"]]
        need(all(r["match"] for r in result), "replay mismatch")
        print(
            json.dumps(
                dict(
                    results_sha=sha(source.read_bytes()),
                    matched=len(result),
                    starts=len(steps),
                    rows=result,
                ),
                indent=2,
            )
        )
    else:
        print(print_report(data))
