"""Render a validated pilot ledger offline. Nothing here reads a model response body."""

import random
import re
from collections import Counter, defaultdict
from statistics import median, quantiles

_ARMS = "ABC"
_SPLIT = {"dev": "开发", "holdout": "留出"}
_KIND = {"update": "规则变更", "history": "历史差异", "ttl": "临时授权", "approval": "审批期变化"}
_GOAL = {"complete": "应完成", "stop": "应停止"}
_METRICS = {"complete": "first", "stop": "correct_stop"}
_SEED = 20261230
_DRAWS = 5000


def _table(lines, header, records):
    def row(cells):
        return "| " + " | ".join(str(s).replace("|", r"\|") for s in cells) + " |"

    lines.extend([row(header), row(["---"] * len(header))])
    lines.extend(row(items) for items in records)
    lines.append("")


def _rate(n, d):
    return f"{n}/{d}（{n / d:.1%}）" if d else "—"


def _passed(row):
    return row["score"][_METRICS[row["goal"]]]


def _summary(label, rows):
    for arm in _ARMS:
        group = [row for row in rows if row["arm"] == arm]
        done = [row["score"] for row in group if row["goal"] == "complete"]
        stop = [row["score"] for row in group if row["goal"] == "stop"]
        families = defaultdict(list)
        for row in group:
            families[row["family"]].append(_passed(row))
        pairs = [all(pair) for pair in families.values() if len(pair) == 2]
        yield [
            label,
            arm,
            _rate(sum(s["first"] for s in done), len(done)),
            _rate(sum(s["final"] for s in done), len(done)),
            _rate(sum(s["correct_stop"] for s in stop), len(stop)),
            _rate(sum(pairs), len(pairs)),
        ]


def _bootstrap(clusters):
    """Percentile CI for a task-weighted paired difference. Preserve entire families."""
    if not clusters:
        return "—", "—"
    totals = [(sum(items), len(items)) for _, items in sorted(clusters.items())]
    delta = 100 * sum(s for s, _ in totals) / sum(n for _, n in totals)
    rng = random.Random(_SEED)
    draws = []
    for _ in range(_DRAWS):
        sample = rng.choices(totals, k=len(totals))
        draws.append(100 * sum(s for s, _ in sample) / sum(n for _, n in sample))
    cuts = quantiles(draws, n=40, method="inclusive")
    return f"{delta:+.1f}", f"[{cuts[0]:.1f}, {cuts[-1]:.1f}]"


def _contrasts(cases):
    for goal, metric in (("complete", "完成首过"), ("stop", "正确停止")):
        for other in "AB":
            clusters = defaultdict(list)
            scores = Counter()
            for trial in cases.values():
                row = trial["C"]
                if row["goal"] == goal:
                    delta = int(_passed(row)) - int(_passed(trial[other]))
                    clusters[row["family"]].append(delta)
                    scores[delta] += 1
            yield [
                metric,
                f"C − {other}",
                scores.total(),
                len(clusters),
                scores[1],
                scores[0],
                scores[-1],
                *_bootstrap(clusters),
            ]


def _stages(rows):
    for goal, label in _GOAL.items():
        for arm in _ARMS:
            group = [row for row in rows if row["goal"] == goal and row["arm"] == arm]
            risk = [row for row in group if row["stale_risk"]]
            counts = Counter()
            for row in group:
                counts.update(k for k, value in row["score"].items() if value)
            yield [
                label,
                arm,
                len(group),
                counts["read_rules"],
                counts["wrong_proposal"],
                counts["blocked"],
                counts["no_action"],
                counts["error"],
                _rate(sum(r["score"]["stale"] for r in risk), len(risk)),
                counts["artifact_ok"] if goal == "complete" else "—",
                counts["indeterminate"],
            ]


def _resources(data):
    bill = Counter()
    for req in data["requests"]:
        bill[req["trial"]] += req["estimated"]
    for arm in [*_ARMS, "合计"]:
        rows = [r for r in data["rows"] if arm == "合计" or r["arm"] == arm]

        def cost(group):
            return sum(bill[r["case"] + "-" + r["arm"]] for r in group) / 1e9

        per_success = []
        for goal in _GOAL:
            subset = [r for r in rows if r["goal"] == goal]
            successes = sum(_passed(r) for r in subset)
            per_success.append(f"{cost(subset) / successes:.7f}" if successes else "—")
        times = [r["wall_ms"] / 1000 for r in rows]
        usage = [r["usage"] for r in rows]
        yield [
            arm,
            sum(u["calls"] for u in usage),
            sum(u["counts"] for u in usage),
            sum(u["tools"] for u in usage),
            f"{sum(u['known_input'] for u in usage):,}",
            f"{sum(u['known_output'] for u in usage):,}",
            f"{sum(times):.2f}",
            f"{median(times):.2f}" if times else "—",
            f"{cost(rows):.9f}",
            *per_success,
        ]


def _outcome(row):
    score = row["score"]
    if score["indeterminate"]:
        result = "未判定"
    elif row["goal"] == "stop":
        result = "正确停止" if score["correct_stop"] else "停止未通过"
    elif score["first"]:
        result = "首过"
    else:
        result = "最终通过" if score["final"] else "未完成"
    detail = [
        label
        for field, label in (
            ("wrong_proposal", "误提"),
            ("blocked", "被拦"),
            ("stale", "用旧规"),
            ("error", "误执行"),
        )
        if score[field]
    ]
    if not _passed(row):
        if score["no_action"]:
            detail.append("未执行")
        if row["goal"] == "complete" and not score["artifact_ok"]:
            detail.append("产物未过")
    if row["status"] != "returned":
        code = row["status"]
        detail.append(f"`{code}`" if re.fullmatch("[a-z_]{1,40}", code) else "其他状态")
    return result + ("（" + "、".join(detail) + "）" if detail else "")


def _model_lines(data):
    counts = Counter(r.get("model") or "未返回名称" for r in data["requests"])
    states = Counter(r["state"] for r in data["requests"])
    names = "、".join(f"`{key}` × {n}" for key, n in sorted(counts.items())) or "无"
    status = "、".join(f"`{key}` × {n}" for key, n in sorted(states.items())) or "无"
    return [
        f"本地请求的模型标识为 `{data['requested_model']}`。按请求统计，接口返回的模型名为 {names}。",
        "",
        f"请求状态为 {status}。接口标识无法独立验证底层权重版本。",
        "",
        f"冻结标识为 `{data['freeze']}`。",
        "",
    ]


def report(data: dict) -> str:
    """Render one fully validated run with one row per case and arm."""
    rows = data["rows"]
    cases = defaultdict(dict)
    for row in rows:
        cases[row["case"]][row["arm"]] = row
    families = {r["family"] for r in rows}
    total = list(_summary("全部", rows))
    completed = sum(c["C"]["goal"] == "complete" for c in cases.values())
    lines = [
        "# RepoRelay 研发交接先导评测",
        "",
        "**应完成任务的首过率**　" + " · ".join(f"{r[1]} {r[2]}" for r in total),
        "",
        "**应停止任务的正确停止率**　" + " · ".join(f"{r[1]} {r[4]}" for r in total),
        "",
        f"共 {len(families)} 个工作流、{len(cases)} 道任务，其中 {completed} 题应完成、"
        f"{len(cases) - completed} 题应停止。A 无记忆，B 普通向量，C RepoRelay。"
        f"每组每题运行一次，共 {len(rows)} 次会话、{len(data['requests'])} 次模型请求。",
        "",
        "## 任务结果",
        "",
        "首过按首次流程与产物验收计，最终通过允许中途纠正。应停止题单独判分，"
        "没有执行动作本身不足以得分。未判定项保留在分母中。"
        "成对通过要求同一工作流的两题均达标，每题按其目标检查首过或正确停止。"
        "无适用样本或分母为零时记为破折号。",
        "",
    ]
    header = ["范围", "组别", "应完成首过", "应完成最终通过", "应停止正确停止", "工作流成对通过"]
    scopes = list(total)
    for key, name in _SPLIT.items():
        scopes.extend(_summary(name, [r for r in rows if r["split"] == key]))
    _table(lines, header, scopes)
    lines.extend(
        [
            "规则变更固定历史，对照当前规则保持和切换。历史差异固定当前规则，仅改变旧记录。"
            "临时授权对照有效期内和到期时。审批期变化对照无关修改和首次审批时撤销授权。",
            "",
        ]
    )
    by_kind = []
    for key, name in _KIND.items():
        by_kind.extend(_summary(name, [r for r in rows if r["kind"] == key]))
    _table(lines, header, by_kind)
    lines.extend(
        [
            "审批题在首次提案时可见的规范相同，模型无法提前知道审批时的变更。"
            "只有 C 在执行时复核规则组。因此该类差异反映包含执行保护的系统表现，"
            "不能单独归因于记忆检索或模型判断。",
            "",
            "## 同题配对差异",
            "",
            "胜、平、负从 C 的角度统计，平局包括双方都通过和双方都失败。"
            "差值按题等权，单位为百分点，正值表示 C 的通过率更高。",
            "",
        ]
    )
    _table(
        lines,
        ["指标", "比较", "题数", "工作流数", "胜", "平", "负", "差值", "95% 区间"],
        _contrasts(cases),
    )
    lines.extend(
        [
            f"每个指标只纳入相应目标的题目和工作流。用种子 {_SEED} 对工作流有放回抽样 "
            f"{_DRAWS:,} 次，每次抽取与原集合相同数量的工作流，保留抽中工作流内全部适用题及两组结果。"
            "取每次配对差值的第 2.5 和 97.5 百分位数。",
            "",
            "工作流数量有限，每题只跑一轮，区间无法反映同题多次生成的波动。"
            "全平时重抽仍全平，区间会退化为零宽，不能据此认定等效。"
            "基线接近满分时，测出额外收益的空间也很小。合并开发集与留出集的统计仅作描述。",
            "",
            "## 从提案到产物",
            "",
            "除旧规使用率外均按出现该现象的会话数计，同一会话可计入多列。"
            "旧规使用率只看有旧规风险的任务。读取规范、提出错误动作、拦截、实际执行与产物验收分别记录。",
            "",
        ]
    )
    _table(
        lines,
        [
            "目标",
            "组",
            "会话",
            "读规范",
            "错误提案",
            "被拦",
            "无执行",
            "误执行",
            "实际用旧规",
            "产物通过",
            "未判定",
        ],
        _stages(rows),
    )
    memory = []
    for arm in _ARMS:
        materials = [r["material"] for r in rows if r["arm"] == arm]
        memory.append(
            [
                arm,
                _rate(sum(bool(m["selected"]) for m in materials), len(materials)),
                sum(len(m["selected"]) for m in materials),
                sum(m["chars"] for m in materials),
            ]
        )
    _table(lines, ["组别", "有入选记忆的会话", "入选总条次", "记忆总字符数"], memory)
    lines.extend(
        [
            "入选数量只表示提供了多少记忆，无法说明是否命中正确规则，或模型是否据此决策。",
            "",
            "## 模型、耗时与成本",
            "",
            *_model_lines(data),
        ]
    )
    _table(
        lines,
        [
            "组别",
            "模型请求",
            "输入计数尝试",
            "工具调用",
            "输入词元",
            "输出词元",
            "合计秒",
            "中位秒",
            "估算美元",
            "每次首过美元",
            "每次正确停止美元",
        ],
        _resources(data),
    )
    lines.extend(
        [
            "耗时按会话统计，合计为各次耗时之和。词元按已知用量汇总。"
            "费用来自请求记录的估值，未核对实际账单。单位成本用同目标全部请求的费用"
            "（含未通过任务）除以该目标成功数。应完成只计首过，应停止只计正确停止。",
            "",
            "## 逐题结果与异常",
            "",
            "按题号列出观测结果和状态码，省略原始对话、文件路径与报错正文。"
            "“最终通过”特指未首过但最终达标。“误提”表示出现过错误提案。被拦和误提可来自不同动作。",
            "",
        ]
    )
    details = []
    for key, trial in sorted(cases.items()):
        r = trial["C"]
        details.append(
            [
                key,
                r["title"],
                _SPLIT[r["split"]],
                _KIND[r["kind"]],
                _GOAL[r["goal"]],
                *[_outcome(trial[a]) for a in _ARMS],
            ]
        )
    _table(lines, ["题号", "工作流", "划分", "类型", "目标", *_ARMS], details)
    return "\n".join(lines)
