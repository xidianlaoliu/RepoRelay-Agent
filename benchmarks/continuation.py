"""3C. Compare full history and two production reference projections, replaying fixed citation choices."""

import json

from reporelay.briefing import Briefing, Topic
from reporelay.context import Context
from reporelay.limits import Stopped
from reporelay.privacy import encode
from reporelay.project import Project

from .context_cases import fixture, ledger, ref


def _all_visible(brief):
    brief.preview()
    loaded = []
    while True:
        choices, visible = brief._choices(loaded)
        if not choices:
            if set(loaded) != set(brief.pins) or not visible:
                raise ValueError("follow-up fixture exceeds input budget")
            return visible
        loaded.append(choices[0])


def _attempt(brief, parts, visible):
    before = brief.project.sessions.read("evidence", brief.topic.session)
    brief._check()
    try:
        result = brief._deliver(parts, visible)
    except Stopped as exc:
        if str(exc) not in {"shared_only", "focus_not_cited"}:
            raise
        if before != brief.project.sessions.read("evidence", brief.topic.session):
            raise ValueError("rejected attempt changed the session") from exc
        return str(exc), None
    after = brief.project.sessions.read("evidence", brief.topic.session)
    if result["status"] != "delivered" or after.version != before.version + 1:
        raise ValueError("delivery was not committed")
    return "delivered", result


def _full_history(project, case, delivery, follow, wanted, other_roots):
    """Replay one prior turn in full through the actual chat history serializer."""
    name = "full-history"
    question = encode(case["questions"])
    answer = encode(delivery)
    project.sessions.chat(name, project.sessions.read("chat", name), question, answer)
    reopened = Project(project.workspace.root, state=project.folder.parent)
    history = reopened.sessions.read("chat", name).data
    ctx = Context(reopened.folder / "outputs", 48000)
    request = ctx.build(case["follow_up"], history, {})
    empty = ctx.build(case["follow_up"], (), {})
    _, raw = request.content.split("\n", 1)
    body = json.loads(raw.removeprefix("<untrusted-data>").removesuffix("</untrusted-data>"))
    if "omitted_turns" in body or body["history"] != [{"question": question, "answer": answer}]:
        raise ValueError("the complete prior turn must survive assembly")
    records = json.loads(body["history"][0]["answer"])["records"]

    def identity(row):
        return tuple(row[k] for k in ("group", "group_rev", "key", "rev"))

    by_identity = {identity(row): rid for rid, row in follow.rows.items()}
    ids = [by_identity[identity(row)] for row in records]
    selected = [rid for rid, row in zip(ids, records, strict=True) if row["selected"]]
    return {
        "history_chars": len(encode(body["history"])),
        "added_input_chars": request.size - empty.size,
        "input_chars": request.size,
        "records": len(ids),
        "mapped_refs": [[follow.rows[r]["group"], follow.rows[r]["key"]] for r in selected],
        "unrelated": len(other_roots.intersection(selected)),
        "targets": len(wanted),
        "retained": len(wanted.intersection(selected)),
    }


def _follow(case, project, pins, *, focus, shared_only):
    session = f"topic-{int(focus)}-{int(shared_only)}"
    first = Briefing(project, case["questions"], pins, topic=Topic(session))
    visible = _all_visible(first)
    parts = [[ref(first, g, g)] for g in pins]
    if case["prior_cites_shared"]:
        for g, part in zip(pins, parts, strict=True):
            part.append(ref(first, g, "common"))
    first_status, delivery = _attempt(first, parts, visible)
    if first_status != "delivered":
        raise ValueError("valid first turn rejected")
    # Use a new Project over the persisted DB and reverse pin order. Bare rN numbers
    # are transient. Compare canonical identities, never the previous turn's numbers.
    reopened = Project(project.workspace.root, state=project.folder.parent)
    topic = Topic(session, part=case["part"] if focus else None)
    follow = Briefing(
        reopened, [case["follow_up"]], dict(reversed(list(pins.items()))), topic=topic
    )
    preview = follow.preview()
    target = case["groups"][case["part"] - 1]
    previous = preview["previous_refs"]
    target_keys = [target] + (["common"] if case["prior_cites_shared"] else [])
    wanted = {ref(follow, target, k) for k in target_keys}
    other_roots = {ref(follow, g, g) for g in pins if g != target}
    # A shared prerequisite remains useful. A root belonging to a different
    # question is the only kind of unrelated evidence in this fixture.
    contamination = other_roots.intersection(previous)
    choice = ref(follow, target, "common" if shared_only else target)
    outcome, _ = _attempt(follow, [[choice]], _all_visible(follow))
    result = {
        "mapped_refs": [[follow.rows[r]["group"], follow.rows[r]["key"]] for r in previous],
        "first_choices": preview["first_choices"],
        "targets": len(wanted),
        "retained": len(wanted.intersection(previous)),
        "unrelated": len(contamination),
        "outcome": outcome,
    }

    if not focus and not shared_only:
        result["full_history"] = _full_history(project, case, delivery, follow, wanted, other_roots)
    return result


def _case(case):
    with ledger(case) as (project, pins):
        # One shared key attached to distinct group IDs must not masquerade as
        # independent evidence for several questions.
        probe = Briefing(project, case["questions"], pins, topic=Topic("probe"))
        common = [[ref(probe, g, "common")] for g in pins]
        structural, _ = _attempt(probe, common, _all_visible(probe))
        row = {key: case[key] for key in ("id", "part", "groups", "prior_cites_shared")}
        row["multi_shared_only"] = structural
        for variant in ("baseline", "relay"):
            focus = variant == "relay"
            positive = _follow(case, project, pins, focus=focus, shared_only=False)
            negative = _follow(case, project, pins, focus=focus, shared_only=True)
            if positive["mapped_refs"] != negative["mapped_refs"]:
                raise ValueError("independent session projections differ")
            row[variant] = {**positive, "single_shared_only": negative["outcome"]}
        row["full_history"] = row["baseline"].pop("full_history")
        return row


def run():
    meta, cases = fixture("continuation", 20)
    rows = [_case(case) for case in cases]
    summary = {
        "cases": len(rows),
        "multi_shared_blocked": sum(r["multi_shared_only"] == "shared_only" for r in rows),
    }
    for variant in ("baseline", "relay"):
        arms = [r[variant] for r in rows]
        by_prior = []
        for direct in (False, True):
            partition = [r[variant] for r in rows if r["prior_cites_shared"] == direct]
            by_prior.append(
                dict(
                    prior_cites_shared=direct,
                    cases=len(partition),
                    blocked=sum(a["single_shared_only"] != "delivered" for a in partition),
                )
            )
        summary[variant] = {
            "mixed_cases": sum(bool(a["unrelated"]) for a in arms),
            "unrelated": sum(a["unrelated"] for a in arms),
            "references": sum(len(a["mapped_refs"]) for a in arms),
            "retained": sum(a["retained"] for a in arms),
            "targets": sum(a["targets"] for a in arms),
            "valid_deliveries": sum(a["outcome"] == "delivered" for a in arms),
            "shared_blocked": sum(a["single_shared_only"] != "delivered" for a in arms),
            "by_prior": by_prior,
        }
    full = [r["full_history"] for r in rows]
    summary["full_history"] = {
        "mixed_cases": sum(bool(a["unrelated"]) for a in full),
        "references": sum(len(a["mapped_refs"]) for a in full),
        **{
            k: sum(a[k] for a in full)
            for k in (
                "records",
                "history_chars",
                "added_input_chars",
                "unrelated",
                "retained",
                "targets",
            )
        },
    }
    return dict(**meta, summary=summary, cases=rows)


def report(data):
    s = data["summary"]
    n = s["cases"]
    lines = [
        "## 3C · 跨轮引用隔离与共享前提检查",
        "",
        f"{n} 个合成会话模板各自建立临时账本，以固定引用提交首轮，再重新打开同一 SQLite 文件并反转组顺序。"
        "两组都使用真实交接协议，基线为整轮直接引用，处理组为指定问题的直接引用。",
        "",
        "| 指标 | 整轮引用 | 按题续接 |",
        "| --- | ---: | ---: |",
    ]

    def pair(k, denominator=None):
        result = []
        for arm in ("baseline", "relay"):
            a = s[arm]
            numerator = a[k]
            total = a[denominator] if denominator else n
            result.append(f"{numerator}/{total}（{numerator / total:.1%}）" if total else "无分母")
        return " | ".join(result)

    for title, key, denominator in [
        ("混入其他问题专属引用的会话", "mixed_cases", None),
        ("无关引用占所有映射引用的比例", "unrelated", "references"),
        ("目标直接引用保留率", "retained", "targets"),
        ("合法单问引用通过率", "valid_deliveries", None),
        ("单问只引共享前提的拒绝率", "shared_blocked", None),
    ]:
        lines.append(f"| {title} | {pair(key, denominator)} |")
    for idx, label in enumerate(("上轮未直接引用共享前提", "上轮直接引用了共享前提")):
        groups = [s[arm]["by_prior"][idx] for arm in ("baseline", "relay")]
        lines.append(
            f"| 单问拒绝率，{label} | "
            + " | ".join(
                f"{g['blocked']}/{g['cases']}（{g['blocked'] / g['cases']:.1%}）" for g in groups
            )
            + " |"
        )
    h = s["full_history"]
    lines.extend(
        [
            "",
            f"补充全量历史对照。将每个模板的全部首轮问题及真实交付结果写入聊天历史，重开后用 Context.build 组装追问。"
            f"{n} 次均保留完整历史，共 {h['history_chars']:,} 个序列化历史字符（含数组括号），其中 {h['records']} 条记录、"
            f"{h['references']} 条直接引用。混入其他问题专属根键的会话 {h['mixed_cases']}/{n}，"
            f"无关直接引用 {h['unrelated']}/{h['references']}，目标直接引用保留 {h['retained']}/{h['targets']}。"
            "该对照不执行引用拒绝，不把历史正文与引用索引的长度相除。",
            "",
            f"独立的首轮多问反例中，仅用同一个共享事实键回答所有问题，"
            f"触发 shared_only 的次数为 {s['multi_shared_blocked']}/{n}。两组共用此校验，不把它算作续接带来的提升。",
            "",
            "按问题追问须至少引用该问题一个独有的直接证据。共同前提仍可作为补充；按组续接保留原有组内焦点规则。"
            "此测试仅评估 previous_refs 及引用结构，不衡量答案语义正确性、整体上下文泄漏率或模型幻觉率。"
            "共享前提不算无关，其他问题的专属根键才算。以上均为确定性选证输入，不涉及模型生成。",
        ]
    )
    return "\n".join(lines)
