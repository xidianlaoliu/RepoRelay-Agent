"""3A. Paired admission and lossless reconstruction on the production Briefing path."""

import json
from importlib.metadata import version

import tiktoken

from reporelay.briefing import Briefing
from reporelay.limits import Stopped
from reporelay.privacy import encode, observation

from .context_cases import fixture, ledger, ref

BUDGETS = (1000, 1500, 2000)
DELIVERY = 12000


def _parse(body):
    prefix, envelope = body.split("\n", 1)
    if not envelope.startswith("<untrusted-data>") or not envelope.endswith("</untrusted-data>"):
        raise ValueError("unexpected input envelope")
    return prefix, json.loads(
        envelope.removeprefix("<untrusted-data>").removesuffix("</untrusted-data>")
    )


def _separate(brief, groups):
    """Baseline change only: one fact dictionary per loaded group, in loaded order."""
    prefix, metadata = _parse(brief._body(groups))
    metadata["facts"] = [
        {
            key: [brief.rows[r]["rev"], brief.rows[r]["expires"], brief.rows[r]["text"]]
            for r, key in brief.catalog[group].items()
        }
        for group in groups
    ]
    return prefix + "\n" + observation(metadata)


def _roundtrip(brief, body, groups):
    prefix, data = _parse(body)
    facts = data.pop("facts")
    if json.loads(prefix) != {"questions": brief.questions} or data != {
        "catalog": brief.catalog,
        "versions": brief.pins,
        "prior": brief.prior_ids,
        "loaded": groups,
    }:
        raise ValueError("metadata lost")
    restored = {}
    for index, group in enumerate(groups):
        table = facts[index] if isinstance(facts, list) else facts
        for rid, key in data["catalog"][group].items():
            rev, expires, text = table[key]
            restored[rid] = dict(
                group=group,
                group_rev=data["versions"][group],
                key=key,
                rev=rev,
                expires=expires,
                text=text,
            )
    if restored != {rid: row for rid, row in brief.rows.items() if row["group"] in groups}:
        raise ValueError("lossy reconstruction")
    return restored


def _admit(brief, baseline):
    loaded = []
    for group in brief.pins:
        if baseline:
            allowed = len(_separate(brief, [*loaded, group])) <= brief.budget
        else:
            allowed = group in brief._choices(loaded)[0]
        if allowed:
            loaded.append(group)
    body = _separate(brief, loaded) if baseline else brief._body(loaded)
    rows = _roundtrip(brief, body, loaded)
    if loaded and len(body) > brief.budget:
        raise ValueError("admission exceeded input budget")
    result = {"groups": loaded, "input_chars": len(body), "delivered": [], "delivery_chars": 0}
    if loaded:
        # One aggregate question requests every admitted root. Output policy is identical.
        visible = brief._choices(loaded)[1]
        parts = [[ref(brief, g, g) for g in loaded]]
        try:
            output = brief._deliver(parts, visible)
        except Stopped as exc:
            if str(exc) != "delivery_limit":
                raise
            result["rejection"] = str(exc)
            return result
        records = output["records"]
        expected = [dict(row, id=rid, selected=rid in parts[0]) for rid, row in rows.items()]
        if records != expected or output["parts"] != parts:
            raise ValueError("lost member or changed selection")
        result.update(
            delivered=list(dict.fromkeys(row["group"] for row in records)),
            delivery_chars=len(encode(output)),
        )
    return result


def _case(case, tokenizer):
    with ledger(case) as (project, pins):
        groups = list(pins)
        full = Briefing(project, case["questions"], pins, budget=128000, delivery=DELIVERY)
        bodies = {"baseline": _separate(full, groups), "relay": full._body(groups)}
        full_sizes = {}
        for variant, body in bodies.items():
            decoded = _roundtrip(full, body, groups)
            if len(decoded) != len(groups) * (1 + len(case["shared"])) or any(
                case["facts"][r["key"]] != r["text"] for r in decoded.values()
            ):
                raise ValueError("unexpected fixture coverage")
            full_sizes[variant] = {
                "chars": len(body),
                "tokens": len(tokenizer.encode_ordinary(body)),
            }
        detail = []
        for budget in BUDGETS:
            brief = Briefing(project, case["questions"], pins, budget=budget, delivery=DELIVERY)
            try:
                brief.preview()
                blocked = False
            except Stopped as exc:
                if str(exc) != "context_limit":
                    raise
                blocked = True
            relay = _admit(brief, False)
            if blocked != (not relay["groups"]):
                raise ValueError("preview disagrees with admission")
            detail.append(dict(budget=budget, baseline=_admit(brief, True), relay=relay))
        return dict(
            id=case["id"],
            groups=groups,
            shared=case["shared"],
            full=full_sizes,
            roundtrip_ok=True,
            by_budget=detail,
        )


def run():
    meta, cases = fixture("assembly", 30)
    tokenizer = tiktoken.get_encoding("o200k_base")
    rows = [_case(case, tokenizer) for case in cases]
    summary = {}
    for name in ("baseline", "relay"):
        totals = {
            unit: sum(row["full"][name][unit] for row in rows) for unit in ("chars", "tokens")
        }
        totals["by_budget"] = []
        for i, budget in enumerate(BUDGETS):
            attempts = [row["by_budget"][i][name] for row in rows]
            totals["by_budget"].append(
                dict(
                    budget=budget,
                    loaded=sum(len(a["groups"]) for a in attempts),
                    all_loaded=sum(
                        a["groups"] == row["groups"] for row, a in zip(rows, attempts, strict=True)
                    ),
                    delivered=sum(len(a["delivered"]) for a in attempts),
                    all_delivered=sum(
                        a["delivered"] == row["groups"]
                        for row, a in zip(rows, attempts, strict=True)
                    ),
                )
            )
        summary[name] = totals
    for unit in ("chars", "tokens"):
        summary[f"{unit}_saved_fraction"] = 1 - summary["relay"][unit] / summary["baseline"][unit]
    summary["groups"] = sum(len(r["groups"]) for r in rows)
    summary["cases"] = len(rows)
    return dict(
        **meta,
        encoding=tokenizer.name,
        tiktoken=version("tiktoken"),
        delivery_budget=DELIVERY,
        summary=summary,
        cases=rows,
    )


def report(data):
    s = data["summary"]
    a, b = s["baseline"], s["relay"]
    n, m = s["groups"], s["cases"]
    lines = [
        "## 3A · 共享正文与输入字符预算",
        "",
        f"固定 {m} 个合成交接组合，每档 {n} 个组。两组使用同一问题、目录、版本、读取顺序和封装格式。"
        "基线按组重复正文，RepoRelay 按事实键共享。装不下时跳过整组并继续尝试下一组。每格按基线 → RepoRelay 排列。",
        "",
        "| 输入字符上限 | 完整组装入率 | 变化（百分点） | 全组合装入 | 完整交付组数 | 全组合交付 |",
        "| ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for x, y in zip(a["by_budget"], b["by_budget"], strict=True):
        lines.append(
            f"| {x['budget']} | {x['loaded']}/{n} ({x['loaded'] / n:.1%}) → "
            f"{y['loaded']}/{n} ({y['loaded'] / n:.1%}) | {(y['loaded'] - x['loaded']) * 100 / n:+.1f} | "
            f"{x['all_loaded']}/{m} → {y['all_loaded']}/{m} | "
            f"{x['delivered']}/{n} → {y['delivered']}/{n} | "
            f"{x['all_delivered']}/{m} → {y['all_delivered']}/{m} |"
        )
    lines.extend(
        [
            "",
            f"不设紧缩限制时，逐条回解并核对 {m} 个组合中的引用、组版本、事实版本、时效和正文。"
            f"全量输入总字符 {a['chars']:,} → {b['chars']:,}（减少 {s['chars_saved_fraction']:.2%}），"
            f"本地 {data['encoding']} 词元 {a['tokens']:,} → {b['tokens']:,}（减少 {s['tokens_saved_fraction']:.2%}）。",
            "",
            f"输入只计单次完整 Briefing 正文，不含工具定义、指令和调用轮次，不能换算为实际 API 节省。"
            f"固定引用每个已装入组的根事实，再共用真实交付检查，交付预算另设为 {data['delivery_budget']:,} 字符。"
            "输出仍逐组保留公共前提。样本刻意包含共享正文，不代表任意仓库的平均收益。",
        ]
    )
    return "\n".join(lines)
