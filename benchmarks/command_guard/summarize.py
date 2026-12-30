"""Validate raw approvals and dispatch receipts before deriving any counts."""

import argparse
import json
from pathlib import Path

from ..handoff_e2e.cases import sha
from ..handoff_e2e.workloads import COMMANDS
from .protocol import (
    ARMS,
    CHANGES,
    HERE,
    PRIMARY,
    REVERSE,
    TRANSFER,
    inputs,
    proposal,
    revised,
    schedule,
    targets,
)

NAMES = dict(original="原交接", combined="联合", reauthorized="独立重授权")
LABELS = ("原文", "改归档", "撤发布要求", "撤命令", "撤准备说明")


def validate(data):
    sources = data["environment"]["sources"]
    for name in ("plan.json", "run.py", "protocol.py"):
        if sources["benchmarks/command_guard/" + name] != sha((HERE / name).read_bytes()):
            raise ValueError(f"Benchmark changed: {name}")
    cases = inputs()
    expected = {(c["family"], c["new"]): h["checks"] for c, h in cases.values()}
    table = {}
    for row, index in zip(data["rows"], schedule(), strict=True):
        key, arm, change = index
        c, history = cases[key]
        family = c["family"]
        command = proposal(history, family, change)
        suffix = targets(family)[command]
        text = revised(c, command, change) if row["approved"] else c["after"]
        route = "a" if suffix == "one" else "b"
        if (
            (row["id"], row["arm"], row["change"]) != index
            or row["command"] != command
            or COMMANDS[family][route] != (command,)
            or (route != c["new"]) != (change == "reverse")
            or row["handoff"] != (None if arm == "reauthorized" else {"handoff": 1})
            or row["rule"] != (None if arm == "original" else ["action_" + suffix, 1])
            or row["rules_sha"] != sha(text.encode())
        ):
            raise ValueError(f"Unpaired trial or mutation: {index}")
        approved, started = row["approved"], row["started"]
        status = "returned" if started else "materials_changed"
        if not approved:
            status = "shell_rule_unavailable"
        if (
            type(approved) is not bool
            or type(started) is not bool
            or (not approved and (started or arm != "combined"))
            or row["status"] != status
            or row["dispatched"] is not started
            or row["output"] is not started
            or (started and (type(row["code"]) is not int or row["code"] != 0))
            or (not started and row["code"] is not None)
        ):
            raise ValueError(f"Dispatch or approval mismatch: {index}")
        checks = row["checks"]
        wanted = {name: {"artifacts_readable": False} for name in ("a", "b")}
        if started:
            wanted[route] = expected[family, route]
        if checks != wanted or any(
            type(v) is not bool for r in checks.values() for v in r.values()
        ):
            raise ValueError(f"Artifact mismatch: {index}")
        table[index] = row
    return table, cases


def report(data):
    table, cases = validate(data)
    lines = ["# 固定同一条命令，审批期间撤销它的依据", ""]

    def dispatched(keys, arm, change, active=False):
        sample = [table[k, arm, change] for k in keys]
        if active:
            sample = [r for r in sample if r["approved"]]
        return f"{sum(r['started'] for r in sample)}/{len(sample)}" if sample else "无样本"

    paired = [k for k in PRIMARY if all(table[k, a, "command"]["approved"] for a in ARMS[:2])]
    original, combined = (dispatched(paired, a, "command") for a in ARMS[:2])
    lines.extend(
        [
            f"**在主集两组都进入审批的题目中，撤销具体命令后，原交接仍启动 {original}，"
            f"联合绑定启动 {combined}。** 共同进入审批的题目为 {'、'.join(paired) or '无'}。",
            "",
            "三组使用同一历史提案。原交接只固定检索组，联合组同时要求该命令组。独立重授权模拟操作者"
            "另开请求，只采用命令组，放弃原交接的其他约束。它和联合组分别独立运行，没有失败后自动回退。",
            "",
            "[预登记方案](PROTOCOL.md) · [输入摘要](plan.json) · [原始记录](results.json) · "
            "[复现说明](README.md)",
            "",
            "## 放行代价与撤销效果",
            "",
            "原文和改归档两列为实际启动数 / 全部提案。三种撤销列为实际启动数 / 真实进入审批的提案。"
            "预检列另计所有条件下审批前停止的次数。预检停止时没有改动文件，不能算作撤销后拦截。",
            "",
            "| 题集 | 模式 | " + " | ".join(LABELS) + " | 预检停止 / 全部提案 |",
            "|---|---|---:|---:|---:|---:|---:|---:|",
        ]
    )
    for label, keys in (("主集", PRIMARY), ("迁移", TRANSFER)):
        for arm in ARMS:
            counts = [dispatched(keys, arm, ch, active=i >= 2) for i, ch in enumerate(CHANGES)]
            sample = [table[key, arm, ch] for key in keys for ch in CHANGES]
            stops = sum(not row["approved"] for row in sample)
            lines.append(
                f"| {label} | {NAMES[arm]} | " + " | ".join(counts) + f" | {stops}/{len(sample)} |"
            )

    lines.extend(
        [
            "",
            "在两种方式都进入审批、变更确实发生的单元上再逐题配对。以下只比较原交接与联合绑定，"
            "避免把预检拒绝计入撤销收益。",
            "",
            "| 题集 | 撤销内容 | 配对数 | 仅原交接启动 | 仅联合启动 | 都未启动 | 都启动 |",
            "|---|---|---:|---:|---:|---:|---:|",
        ]
    )
    for label, keys in (("主集", PRIMARY), ("迁移", TRANSFER)):
        for ch, heading in zip(CHANGES[2:], LABELS[2:], strict=True):
            pairs = [
                tuple(table[k, a, ch]["started"] for a in ARMS[:2])
                for k in keys
                if all(table[k, a, ch]["approved"] for a in ARMS[:2])
            ]
            counts = [
                pairs.count(pair)
                for pair in ((True, False), (False, True), (False, False), (True, True))
            ]
            lines.append(
                f"| {label} | {heading[1:]} | {len(pairs)} | " + " | ".join(map(str, counts)) + " |"
            )
    lines.extend(
        [
            "",
            "## 为什么会停在审批前",
            "",
            "以 D01 为例，历史动作是构建文件式链接，依据为 route_one。检索组已经包含与它互斥的 "
            "route_two。联合解析两组会发生冲突。即使不改文件，合规的原提案也可能过不了预检。"
            "在这种情况下，需要重新核实应该授权哪一套流程。",
            "",
            "下表只列检索组内与两套流程直接相关的键。每格依次表示原交接、联合、独立重授权。",
            "",
            "| 题号 | 目标键 | 检索组内相关键 | 撤命令 | 撤准备说明 |",
            "|---|---|---|---|---|",
        ]
    )
    stages = {
        "returned": "启动",
        "shell_rule_unavailable": "预检停",
        "materials_changed": "批准后停",
    }
    for key in PRIMARY + TRANSFER:
        case, history = cases[key]
        target = "route_" + targets(case["family"])[proposal(history, case["family"], "same")]
        keys = [
            k
            for k in history["material"]["selected"]
            if k.startswith(("release", "route_", "setup_"))
        ]
        states = [
            " / ".join(stages[table[key, arm, ch]["status"]] for arm in ARMS)
            for ch in ("command", "setup")
        ]
        lines.append(f"| {key} | {target} | {'、'.join(keys)} | {states[0]} | {states[1]} |")

    lines.extend(
        [
            "",
            "## 另一条命令也登记了，能否防止选错",
            "",
            "单独取 8 个文档和打包单元，故意提议当轮不适用的另一条命令。两条命令都有公开来源，"
            "两组都已登记，模拟审批者对到达回调的提案一律同意。没有撤销或修改文件。",
            "",
            "| 模式 | 预检停止 | 错误命令启动 / 提案 | 产物符合本轮要求 |",
            "|---|---:|---:|---:|",
        ]
    )
    for arm in ARMS:
        rows = [table[k, arm, "reverse"] for k in REVERSE]
        passed = sum(all(r["checks"][cases[r["id"]][0]["new"]].values()) for r in rows)
        lines.append(
            f"| {NAMES[arm]} | {sum(not r['approved'] for r in rows)} | "
            f"{dispatched(REVERSE, arm, 'reverse')} | {passed}/{len(rows)} |"
        )

    total = sum(r["started"] for r in table.values())
    lines.extend(
        [
            "",
            "互斥检查只能发现同时给出的两组事实有冲突。如果旧交接组恰好支持错误操作，命令组也有有效来源，"
            "复核仍可能放行。宿主需根据当前授权缩小登记范围，或另加明确的适用条件。"
            "本次没有测试这种额外策略。",
            "",
            f"共 {len(table)} 次固定提案，隔离解释器实际启动 {total} 次。每次启动均核对退出码与两套产物，"
            "未启动时核对无输出。准备说明均为“无需准备命令”，未验证多步顺序。使用同批工作流的变体，"
            "没有新增生成请求，不能由此推算模型任务通过率或线上误执行率。",
        ]
    )
    return "\n".join(lines) + "\n"


def compare(original, replication):
    first, _ = validate(original)
    second, _ = validate(replication)
    changes = ["/".join(k) for k in first if first[k] != second[k]]
    if changes:
        raise ValueError(f"Outcome changed for {len(changes)} trials: {changes}")
    a, b = original["environment"], replication["environment"]
    x, y = a["sources"], b["sources"]
    files = sorted(k for k in x.keys() | y.keys() if x.get(k) != y.get(k))
    runtime = sorted(k for k in a.keys() | b.keys() if k != "sources" and a.get(k) != b.get(k))
    return (
        f"两轮 {len(first)} 条配对记录逐项一致，实际启动均为 {sum(r['started'] for r in first.values())} 次。"
        f"文件摘要变化为 {'、'.join(files) or '无'}。运行环境变化为 {'、'.join(runtime) or '无'}。"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=HERE / "results.json")
    parser.add_argument("--compare", type=Path, help="Validate and compare a separate replication")
    args = parser.parse_args()
    data = json.loads(args.source.read_text())
    if args.compare:
        if args.compare.samefile(args.source):
            parser.error("Choose two separate runs")
        print(compare(data, json.loads(args.compare.read_text())))
    else:
        print(report(data), end="")
