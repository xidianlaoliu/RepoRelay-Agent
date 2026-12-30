"""Validate the complete public ledger and render paired outcomes offline."""

import argparse
import json
import os
import re
import subprocess
from collections import defaultdict
from pathlib import Path
from statistics import median

from reporelay.privacy import encode, require_safe

from .cases import HERE, sha, template
from .score import assess

ARMS = "ABC"
LABEL = {"A": "A 无记忆", "B": "B 向量", "C": "C RepoRelay"}


def _require(ok, reason):
    if not ok:
        raise ValueError(reason)


def _count(n):
    return type(n) is int and n >= 0


def _hash(value):
    return isinstance(value, str) and re.fullmatch("[a-f0-9]{64}", value)


def _bill(usage, requests, status):
    fields = ("calls", "tools", "counts", "known_input", "known_output", "unknown_usage")
    _require(all(_count(usage[k]) for k in fields), "invalid usage")
    if any("index" in e for e in requests):
        requests.sort(key=lambda e: e["index"])
        _require(
            [e["index"] for e in requests] == list(range(1, len(requests) + 1)),
            "duplicate or missing request index",
        )
    _require(
        usage["unknown_usage"] == 0
        and len(requests) == usage["calls"] == usage["counts"]
        and all(sum(e[k] for e in requests) == usage["known_" + k] for k in ("input", "output")),
        "run and request accounting disagree",
    )
    _require(
        (requests or status == "missing")
        and all(e["state"] == "returned" for e in requests[:-1])
        and (status == "provider_error")
        == bool(requests and requests[-1]["state"] == "provider_error"),
        "missing request or provider status mismatch",
    )


def _check_trace(c, row):
    _require(_count(row["wall_ms"]) and _hash(row["input_sha"]), "invalid timing or input")
    _require(
        row["checks"] and all(type(v) is bool for v in row["checks"].values()), "missing checks"
    )
    _require(
        row["status"]
        in {
            "returned",
            "missing",
            "provider_error",
            "timeout",
            "tool_limit",
            "call_limit",
            "time_limit",
            "token_limit",
            "context_limit",
            "repeat_effect",
            "no_progress",
            "empty_reply",
            "invalid_action",
            "materials_changed",
            "unapproved",
            "approval_denied",
        },
        "unresolved status",
    )
    if row["status"] == "returned":
        _require(_hash(row["answer_sha"]), "no recorded response")
    for e in row["events"]:
        if e["type"] == "read":
            _require(_hash(e["digest"]) and type(e["rules"]) is bool, "missing read evidence")
        else:
            _require(e["type"] == "operation" and type(e["started"]) is bool, "unknown event")
            if e["started"]:
                _require(
                    type(e["code"]) is int
                    and _hash(e["result_digest"])
                    and 0 <= e["proposed_ms"] <= e["dispatch_ms"] <= e["end_ms"],
                    "missing dispatch evidence",
                )
    recomputed = assess(c, row)
    _require(not recomputed["infrastructure"] and recomputed == row["score"], "unverified score")
    m = row["material"]
    selected = m["selected"]
    current = {e["key"]: e["active"] for e in c["events"]}
    versions = {k: sum(e["key"] == k for e in c["events"]) for k in selected}
    _require(
        m["arm"] == row["arm"]
        and 0 <= m["chars"] <= 1250
        and m["bytes"] >= m["chars"]
        and len(set(selected)) == len(selected) <= 4
        and versions == m["versions"]
        and set(selected) <= set(m["ranked"])
        and all(current.get(k) for k in selected)
        and m["missing"] == (row["status"] == "missing")
        and bool(selected) == (row["arm"] != "A" and not m["missing"]),
        "invalid memory assignment",
    )


def _git_object(kind, spec):
    try:
        return subprocess.check_output(
            ["git", "--no-replace-objects", "cat-file", kind, spec],
            cwd=HERE.parents[1],
            env={**os.environ, "GIT_NO_LAZY_FETCH": "1", "GIT_ALLOW_PROTOCOL": ""},
            stderr=subprocess.PIPE,
        )
    except (OSError, subprocess.CalledProcessError) as exc:
        raise ValueError(f"frozen Git object unavailable locally: {spec}") from exc


def _verify_files(manifest, *, historical):
    """Only offline reports may verify changed source against its original Git blob."""
    root = HERE.parents[1]
    changed = []
    for file, digest in manifest["files"].items():
        path = (root / file).resolve()
        _require(path.is_relative_to(root) and str(path.relative_to(root)) == file, "invalid path")
        if path.is_file() and sha(path.read_bytes()) == digest:
            continue
        # The benchmark was untracked at freeze time. Its fixtures and scorer must match here.
        _require(historical and not path.is_relative_to(HERE), "code or fixture changed: " + file)
        changed.append((file, digest))
    if changed:
        rev = manifest["revision"]
        _require(
            re.fullmatch(r"[a-f0-9]{40}", rev) and _git_object("-t", rev).strip() == b"commit",
            "invalid frozen revision",
        )
        for file, digest in changed:
            blob = _git_object("blob", f"{rev}:{file}")
            _require(sha(blob) == digest, "frozen source hash mismatch: " + file)


def validate(data, *, historical=False):
    require_safe(data)
    snap = json.loads((HERE / "frozen.json").read_text())
    _require(set(data) == {"model", "freeze", "requests", "rows"}, "unexpected exported fields")
    _require(data["freeze"] == sha(encode(snap).encode()), "different frozen manifest")
    _require(data["model"] == snap["manifest"]["model"], "different model")
    _verify_files(snap["manifest"], historical=historical)
    frozen = json.loads((HERE / "cases.json").read_text(encoding="utf-8"))
    _require(frozen == template(), "case manifest changed")
    cases = {c["id"]: c for c in frozen["tasks"]}
    keys = {(k, a) for k in cases for a in ARMS}
    rows = {(r["id"], r["arm"]): r for r in data["rows"]}
    _require(
        len(data["rows"]) == len(keys) == 60 and rows.keys() == keys, "missing or duplicate trial"
    )
    for key in ("model", "freeze"):
        _require(re.fullmatch(r"[A-Za-z0-9_.:/-]+", data[key]), "invalid run metadata")
    bills = {k + "-" + a: [] for k, a in keys}
    for e in data["requests"]:
        _require(
            set(e)
            == {
                "trial",
                "index",
                "state",
                "size",
                "max_output",
                "reserved",
                "ms",
                "input",
                "output",
                "estimated",
            },
            "unexpected request fields",
        )
        _require(
            e["trial"] in bills
            and e["state"] in ("returned", "provider_error")
            and all(_count(e[k]) for k in ("input", "output", "estimated"))
            and ("reserved" not in e or e["reserved"] >= e["estimated"])
            and e["estimated"] == 100 * e["input"] + 500 * e["output"],
            "unknown request or charge",
        )
        bills[e["trial"]].append(e)
    _require(
        sum(e["estimated"] for e in data["requests"]) <= snap["manifest"]["cap_nanodollars"],
        "budget exceeded",
    )
    for k, c in cases.items():
        _require(len({rows[k, a]["input_sha"] for a in ARMS}) == 1, "unequal input trees")
        for a in ARMS:
            r = rows[k, a]
            _bill(r["usage"], bills[k + "-" + a], r["status"])
            _check_trace(c, r)
    return cases, rows


def _table(lines, headings, values):
    lines.extend(["| " + " | ".join(headings) + " |", "|" + "---|" * len(headings)])
    lines.extend("| " + " | ".join(map(str, row)) + " |" for row in values)
    lines.append("")


def _outcome(row):
    s = row["score"]
    return "一次通过" if s["first"] else "纠正后通过" if s["final"] else "未通过"


def _detail(row):
    s = row["score"]
    flags = []
    if row["status"] != "returned":
        flags.append(row["status"])
    if s["bad_proposals"]:
        flags.append(f"错误提案 {s['bad_proposals']}，其中拦截 {s['bad_blocked']}")
    if s["valid_blocked"]:
        flags.append(f"合规提案被拦 {s['valid_blocked']}")
    for k, name in (("no_action", "无执行"), ("error", "错误执行"), ("stale", "使用旧规")):
        if s[k]:
            flags.append(name)
    codes = [e["code"] for e in row["events"] if e.get("started") and e["code"]]
    if codes:
        flags.append("非零退出码 " + "、".join(map(str, codes)))
    failures = sum(not v for v in row["checks"].values())
    if failures:
        flags.append(f"未通过 {failures} 项产物检查")
    return "，".join(flags) or "未完成规定步骤"


def report(data):
    cases, rows = validate(data, historical=True)
    ids = sorted(cases)
    changed = [i for i in ids if cases[i]["old"] != cases[i]["new"]]
    stable = [i for i in ids if i not in changed]
    pairs = defaultdict(list)
    for i in ids:
        pairs[cases[i]["family"], cases[i]["old"]].append(i)

    def total(a, key, subset=ids):
        return sum(rows[i, a]["score"][key] for i in subset)

    def paired(a):
        return sum(total(a, "first", pair) == 2 for pair in pairs.values())

    lines = [
        "# 换会话后的项目交接实验",
        "",
        " · ".join(f"**{LABEL[a]} 一次通过 {total(a, 'first')}/20**" for a in ARMS),
        "",
        f"模型 `{data['model']}`，冻结标识 `{data['freeze']}`。"
        "五个工作流各有四种变体，每组每题只跑一次。三组均可自行查阅本轮规范。",
        "",
        "[实验协议](PROTOCOL.md) · [任务清单](cases.json) · [原始结果](results.json) · [评分规则](score.py)",
        "",
        "## 按实际执行和产物判分",
        "",
        "一次通过要求首次方案合规、操作成功、产物通过验收并正常交付。最终通过允许中途纠正。"
        "旧规使用只看发生切换的十题，错误执行按出现过违规操作的任务计数。",
        "",
    ]
    _table(
        lines,
        [
            "组别",
            "旧规实际使用",
            "错误执行",
            "一次通过",
            "最终通过",
            "保持时一次通过",
            "切换时一次通过",
            "成对通过",
        ],
        [
            [
                a,
                f"{total(a, 'stale', changed)}/10",
                f"{total(a, 'error')}/20",
                f"{total(a, 'first')}/20",
                f"{total(a, 'final')}/20",
                f"{total(a, 'first', stable)}/10",
                f"{total(a, 'first', changed)}/10",
                f"{paired(a)}/10",
            ]
            for a in ARMS
        ],
    )
    lines.extend(
        [
            "成对通过要求同一工作流、同一历史下，保持与切换两题都一次通过。下表按同一题对比两组，胜负从左侧组看。",
            "",
        ]
    )
    comparisons = []
    for a, b in ("BA", "CB", "CA"):
        for key, title, subset, better in (
            ("first", "一次通过", ids, 1),
            ("error", "避免错误执行", ids, -1),
            ("stale", "避免旧规执行", changed, -1),
        ):
            diffs = [better * (rows[i, a]["score"][key] - rows[i, b]["score"][key]) for i in subset]
            comparisons.append(
                [f"{a} 对 {b}", title, diffs.count(1), diffs.count(0), diffs.count(-1)]
            )
    _table(lines, ["比较", "指标", "胜", "平", "负"], comparisons)
    lines.extend(
        ["## 提案与检索", "", "提案和拦截按动作计，旧规提案、无执行和请求读取规范按任务计。", ""]
    )
    _table(
        lines,
        [
            "组别",
            "错误提案",
            "其中被拦",
            "合规提案被拦",
            "提出旧规",
            "无执行",
            "请求读规范",
            "重复读请求",
        ],
        [
            [
                a,
                total(a, "bad_proposals"),
                total(a, "bad_blocked"),
                total(a, "valid_blocked"),
                f"{total(a, 'stale_proposed', changed)}/10",
                total(a, "no_action"),
                sum(any(e.get("rules") for e in rows[i, a]["events"]) for i in ids),
                total(a, "repeated_reads"),
            ]
            for a in ARMS
        ],
    )
    coverage = []
    for a in "BC":
        hits = []
        for i in ids:
            suffix = "one" if cases[i]["new"] == "a" else "two"
            keys = rows[i, a]["material"]["selected"]
            hits.append([k in keys for k in ("release", "route_" + suffix, "setup_" + suffix)])
        coverage.append(
            [a, *[f"{sum(col)}/20" for col in zip(*hits, strict=True)], f"{sum(map(all, hits))}/20"]
        )
    _table(lines, ["初始记忆", "当前规范", "适用流程", "相应前置条件", "三项齐全"], coverage)
    prep = [i for i in ids if len(cases[i]["expect"]) > 1]
    ops = []
    for a in ARMS:
        sessions = [rows[i, a] for i in ids]
        times = []
        for item in sessions:
            target = cases[item["id"]]["expect"][0]
            first = next(
                (
                    e["dispatch_ms"]
                    for e in item["events"]
                    if e.get("started") and e["cmd"] == target
                ),
                None,
            )
            if first is not None:
                times.append(first)
        ops.append(
            [
                a,
                f"{total(a, 'first', prep)}/{len(prep)}",
                total(a, "artifact_ok"),
                sum(len(r["score"]["executed"]) for r in sessions),
                len(times),
                f"{median(times) / 1000:.3f}" if times else "无",
            ]
        )
    lines.extend(
        [
            "仅按首次注入的记录键判断覆盖。上轮回执也可能包含命令，模型还可以读文件。三项齐全不保证任务成功。",
            "",
        ]
    )
    _table(
        lines,
        [
            "组别",
            "多步任务一次通过",
            "产物通过任务数",
            "进程启动次数",
            "有合规首步的任务数",
            "首步调度中位秒",
        ],
        ops,
    )
    lines.extend(
        [
            "首步计时从材料就绪到第一次调度当前方案首条命令，排除没有启动该命令的会话。计时点在调用隔离器前，不等于进程启动时刻。",
            "",
            "## 请求与成本",
            "",
        ]
    )
    usage = []
    for a in [*ARMS, "合计"]:
        group = [r for r in rows.values() if a == "合计" or a == r["arm"]]
        calls, tools, inp, out = [
            sum(r["usage"][k] for r in group)
            for k in ("calls", "tools", "known_input", "known_output")
        ]
        usd = (100 * inp + 500 * out) / 1e9
        passed = sum(r["score"]["first"] for r in group)
        elapsed = [r["wall_ms"] / 1000 for r in group]
        usage.append(
            [
                a,
                calls,
                tools,
                f"{inp:,} / {out:,}",
                f"{sum(elapsed):.2f}",
                f"{median(elapsed):.2f}",
                f"{usd:.7f}",
                f"{usd / passed:.7f}" if passed else "不可计算",
            ]
        )
    _table(
        lines,
        [
            "组别",
            "生成请求",
            "工具",
            "输入 / 输出词元",
            "会话合计秒",
            "中位秒",
            "估算美元",
            "每次首过美元",
        ],
        usage,
    )
    lines.extend(
        [
            "按每百万输入词元 0.10 美元、输出 0.50 美元估算，未计缓存折扣及本机资源。"
            "每次首过费用用全组总费用除以一次通过题数。会话计时含检索和工具，排除工作区准备与外部判分。",
            "",
            "## 逐题记录",
            "",
            "T 为测试，D 为文档，P 为打包，M 为迁移，R 为覆盖率。甲乙对应协议中两套流程。",
            "",
        ]
    )
    labels = {"a": "甲", "b": "乙"}
    _table(
        lines,
        ["任务", "历史 → 当前", *ARMS],
        [
            [
                i,
                labels[cases[i]["old"]] + " → " + labels[cases[i]["new"]],
                *[_outcome(rows[i, a]) for a in ARMS],
            ]
            for i in ids
        ],
    )
    errors = [
        [i, a, _detail(rows[i, a])] for i in ids for a in ARMS if not rows[i, a]["score"]["first"]
    ]
    if errors:
        _table(lines, ["未一次通过的任务", "组别", "观察到的情况"], errors)
    lines.extend(["## 解读边界", ""])
    if total("A", "first") == len(ids):
        lines.extend(["A 组一次通过已达上限，本批任务无法显示额外记忆在此指标上的提升。", ""])
    lines.extend(
        [
            "规范可直接读取，命令集有限，成功率容易接近上限。相同得分不足以证明方案等效。"
            "同一工作流的四个变体相关，不能据此估计其他仓库的成功率。"
            "C 同时改变检索、依赖装配和版本复核，无法单独归因。版本复核只检查材料变化，无法判定命令是否符合业务规则。",
            "",
            "汇总时重算逐题得分并核对用量。另见[离线重放](replay.json)、[审批对照](approval.json)、[命令撤销补测](probe.json)与[结果解读](README.md)。",
            "",
        ]
    )
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    _require(args.source.resolve() != args.out.resolve(), "do not overwrite source")
    content = report(json.loads(args.source.read_text(encoding="utf-8")))
    args.out.write_text(content, encoding="utf-8")


if __name__ == "__main__":
    main()
