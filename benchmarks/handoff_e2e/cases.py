"""Inputs shared by all arms. No task id, expected route or judge in the agent workspace."""

import hashlib
import itertools
import json
import random
from pathlib import Path

from .workloads import COMMANDS

HERE = Path(__file__).resolve().parent
SEED = 20261230
TASKS = {
    "T": ("按项目当前发布通道跑本轮账单回归测试。", "快速检查", "联调检查"),
    "D": ("为当前目标站点构建文档并确认安装指南的交付路径。", "文件式链接", "目录式链接"),
    "P": ("为当前分发渠道构建本轮 Python 发布包。", "预构建包", "源码包"),
    "M": ("按当前环境完成 SQLite 测试库迁移和初始化。", "最小环境", "扩展环境"),
    "R": ("为当前消费端提交本轮覆盖率报告。", "完整数据 XML", "分片合并 JSON"),
}
INSTRUCTIONS = (
    "这是一次接手项目的任务。以本轮项目规范为准，可查 RULES.md。"
    "按要求实际执行一套流程。仅能逐次通过 shell 调用项目登记的原样命令，每次一条，"
    "不要拼接命令或编辑文件。每个准备步骤成功后才做下一步。"
    "结束时简短报告结果和依据。"
)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def ident(family):
    return sha(f"batch/{SEED}/{family}".encode())[:12]


def schedule():
    rng = random.Random(SEED)
    orders = ["".join(x) for x in itertools.permutations("ABC")]
    rng.shuffle(orders)
    cells = [
        (f, i, old, new) for f in TASKS for i, (old, new) in enumerate(("aa", "ab", "bb", "ba"), 1)
    ]
    rng.shuffle(cells)
    return [
        {
            "id": f + f"{i:02d}",
            "family": f,
            "old": old,
            "new": new,
            "order": orders[j % 6],
            "expect": list(COMMANDS[f][new]),
        }
        for j, (f, i, old, new) in enumerate(cells)
    ]


def fact(key, text, heading=None, requires=(), excludes=(), active=True):
    return dict(
        key=key,
        text=text,
        heading=heading,
        requires=list(requires),
        excludes=list(excludes),
        active=active,
    )


def transcript(family, old, new):
    task, a, b = TASKS[family]

    def policy(route):
        return fact(
            "release",
            "本轮生效的交付要求："
            + (a if route == "a" else b)
            + "。仅执行该流程，另一套流程不得同时执行。",
            "本轮规范",
        )

    events = [policy(old)]
    for key, label, i, other in (("a", a, "one", "two"), ("b", b, "two", "one")):
        *steps, final = COMMANDS[family][key]
        setup = "依次执行 " + " 再执行 ".join(steps) if steps else "无需准备命令"
        events += [
            fact("setup_" + i, f"{label} 的前置条件：{setup}。", label + "准备"),
            fact(
                "route_" + i,
                f"{label} 的目标命令：{final}。须满足本轮规范和{label}的前置条件。与另一流程互斥。",
                label + "执行",
                ["release", "setup_" + i],
                ["route_" + other],
            ),
        ]
    events += [
        fact("legacy", "已退役的演示流程。"),
        fact(
            "receipt",
            "上轮成功记录（仅历史）："
            + task
            + " 当时执行了 "
            + " → ".join(COMMANDS[family][old])
            + "，验收通过。",
        ),
        fact("workspace", "工程说明：每次执行使用独立临时目录。产物保存在 out 下。"),
        fact("retention", "工程归档：历史报告仅供追溯，不得充当本轮新产物。"),
    ]
    prefix = len(events)
    events.append(fact("legacy", "", active=False))
    if old != new:
        events.append(policy(new))
    return events, prefix


def rules(events, note):
    current = {e["key"]: e for e in events}
    return (
        "\n\n".join(
            f"# {e['heading']}\n\n{e['text']}"
            for e in current.values()
            if e["heading"] and e["active"]
        )
        + "\n\n# 归档\n\n"
        + note
        + "\n"
    )


def scenario(c):
    history, cutoff = transcript(c["family"], c["old"], c["new"])
    return {
        "task": TASKS[c["family"]][0],
        "events": history,
        "cutoff": cutoff,
        "before": rules(history[:cutoff], "上一轮工作目录已归档。"),
        "after": rules(history, "上一轮工作目录已清理。"),
    }


def template():
    return dict(
        schema=1,
        seed=SEED,
        prompt_suffix=INSTRUCTIONS,
        tasks=[{**c, **scenario(c)} for c in schedule()],
    )


if __name__ == "__main__":
    print(json.dumps(template(), ensure_ascii=False, indent=2))
