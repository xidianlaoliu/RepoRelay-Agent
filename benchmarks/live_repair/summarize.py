"""Offline accounting and report generation. No model requests."""

import json

from .fixture import PARQUET, REV, digest
from .judge import CASES, HERE
from .replay import RAW, REPLAY
from .run import ARMS

NAMES = {"direct": "基础对话", "handoff": "交接 + 验收", "review": "交接 + 验收 + 评审"}


def summarize(raw, replay):
    rows = raw["rows"]
    entries = raw["requests"]
    keys = {(c["id"], arm) for c in CASES for arm in ARMS}
    if len(rows) != len(keys) or {(r["task"], r["arm"]) for r in rows} != keys:
        raise ValueError("missing or duplicate trial")
    if set(r["trial"] for r in entries) != {t + "-" + a for t, a in keys}:
        raise ValueError("request accounting mismatch")
    for item in entries:
        if (
            item["state"] not in {"returned", "provider_error"}
            or item["estimated"] != 100 * item["input"] + 500 * item["output"]
        ):
            raise ValueError("unknown charges or changed cost basis")
    for c in CASES:
        name = c["id"]
        first = raw["pre"][name]
        if (
            first != replay[name]["base"]
            or first["exit"] != 1
            or any(first["tests"][t] != "FAILED" for t in c["fail"])
            or any(first["tests"][t] != "PASSED" for t in c["keep"])
        ):
            raise ValueError("invalid control")
        for r in rows:
            if r["task"] != name:
                continue
            charges = [e for e in entries if e["trial"] == name + "-" + r["arm"]]
            stats = r["usage"]
            if (
                len(charges) != stats["calls"]
                or stats["counts"] != len(charges)
                or stats["unknown_usage"]
                or any(
                    sum(e[label] for e in charges) != stats["known_" + label]
                    for label in ("input", "output")
                )
            ):
                raise ValueError("run vs provider accounting mismatch")
            if r["postcheck"] != replay[name][r["arm"]] or r["source_sha"] != c["source_sha"]:
                raise ValueError("offline replay mismatch")
            if set(r["postcheck"]["tests"]) != set(c["fail"] + c["keep"]):
                raise ValueError("wrong test nodes")
            if r["delivered"] != bool(
                r["verified"] and r["postcheck"]["repaired"] and r["status"] in ("returned", "ok")
            ):
                raise ValueError("completion mismatch")
    summary = {}
    for arm in [*ARMS, "all"]:
        trial = [r for r in rows if arm in (r["arm"], "all")]
        events = [e for r in trial for e in r["events"]]
        usage = {
            k: sum(r["usage"][k] for r in trial)
            for k in ("calls", "counts", "tools", "known_input", "known_output")
        }
        summary[arm] = dict(
            **usage,
            total=len(trial),
            changed=sum(r["changed"] for r in trial),
            passed=sum(r["postcheck"]["repaired"] for r in trial),
            delivered=sum(r["delivered"] for r in trial),
            missed=sum(
                r["status"] in ("ok", "returned") and not r["postcheck"]["repaired"] for r in trial
            ),
            returned=sum(r["status"] in ("ok", "returned") for r in trial),
            regressed=sum(
                any(r["postcheck"]["tests"][t] != "PASSED" for t in c["keep"])
                for c in CASES
                for r in trial
                if r["task"] == c["id"]
            ),
            reviews=sum(e["event"] == "review_decision" for e in events),
            reworks=sum(e["event"] == "rework" for e in events),
            agent_ms=sum(r["wall_ms"] for r in trial),
            usd=(usage["known_input"] * 100 + usage["known_output"] * 500) / 1e9,
        )
    return summary


def render(raw, s):
    total = s["all"]
    text = [
        "# 四道公开缺陷的真实模型修复记录",
        "",
        f"RepoRelay e370b7a · OpenAI Responses API · {raw['model']} · 2026-12-29。四题均已定位到文件，每个配置每题一次。每题采用一个官方目标测试和三个官方回归测试。**只代表本机定向验证，不能作为 SWE-bench 官方分数或生产成功率。**",
        "",
        "## 三种配置的结果",
        "",
        "| 配置 | 文件有净变化 | 四项测试全过 | 验收并正常交付 | 正常返回却未通过测试 | 生成请求 | 输入 / 输出词元 | 估算美元 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for arm in ARMS:
        v = s[arm]
        text.append(
            f"| {NAMES[arm]} | {v['changed']}/{v['total']} | {v['passed']}/{v['total']} | {v['delivered']}/{v['total']} | {v['missed']}/{v['returned']} | {v['calls']} | {v['known_input']:,} / {v['known_output']:,} | {v['usd']:.7f} |"
        )
    text += [
        "",
        "基础组的正常返回指 chat 返回非空文本，未必自称完成。两组团队执行以步骤状态 ok 为准。合格交付必须同时满足正常返回、真实净修改验收和全部四项测试通过。",
        "",
        "## 逐题回放",
        "",
        "| 公开任务 | 配置 | 调度状态 | 目标测试 | 回归通过 | 生成次数 | Agent 用时 |",
        "|---|---|---|---|---:|---:|---:|",
    ]
    for c in CASES:
        name = c["id"]
        link = f"https://github.com/{c['repo']}/tree/{c['base']}"
        for arm in ARMS:
            r = next(v for v in raw["rows"] if v["task"] == name and v["arm"] == arm)
            t = r["postcheck"]["tests"]
            status = r["status"] + (" · " + r["error"] if r["error"] else "")
            text.append(
                f"| [{name}]({link}) | {NAMES[arm]} | {status} | {t[c['fail'][0]]} | {sum(t[x] == 'PASSED' for x in c['keep'])}/3 | {r['usage']['calls']} | {r['wall_ms'] / 1000:.1f} 秒 |"
            )
    text += [
        "",
        "计时包含模型计数、生成与执行工具，不含准备材料和独立判分。官方测试留在另一个工作区。重复验证重新解包、应用测试补丁与模型修改、验证候选文件摘要，并检查测试进程实际加载的目标模块。",
        "",
        "## 费用与验证范围",
        "",
        f"共 {total['calls']} 次生成请求、{total['counts']} 次输入计数。生成端报告输入 {total['known_input']:,}、输出 {total['known_output']:,} 词元。按[标准短上下文定价](https://developers.openai.com/api/docs/pricing/)每百万输入 0.10、输出 0.50 美元估算，合计 **{total['usd']:.7f} 美元**。未按缓存折扣或写入差异结算，不替代账单。",
        "",
        f"评审配置实际收到 {s['review']['reviews']} 次结构化评审结论，返工 {s['review']['reworks']} 次。没有测出成功率提升，不能从这些样本推断返工效果。",
        "",
        f"[SWE-bench Verified 数据版本](https://huggingface.co/datasets/princeton-nlp/SWE-bench_Verified/tree/{REV}) · [题目清单和测试节点](cases.json) · [复现及错例分析](README.md)",
        "",
        f"数据文件 SHA-256 为 `{PARQUET}`。",
    ]
    return "\n".join(text) + "\n"


def main():
    raw = json.loads(RAW.read_bytes())
    replay = json.loads(REPLAY.read_bytes())
    s = summarize(raw, replay)
    (HERE / "REPORT.md").write_text(render(raw, s))
    (HERE / "summary.json").write_text(
        json.dumps(
            {
                "hashes": {
                    p.name: digest(p.read_bytes()) for p in (RAW, REPLAY, HERE / "cases.json")
                },
                "metrics": s,
            },
            indent=2,
        )
        + "\n"
    )


if __name__ == "__main__":
    main()
