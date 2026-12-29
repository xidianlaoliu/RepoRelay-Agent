"""Replay real PR source changes inside a fixed, approved handoff receipt edit."""

import asyncio
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from reporelay.coding import Assistant, Edit
from reporelay.context import Context
from reporelay.dispatch import Step
from reporelay.limits import Run, Stopped
from reporelay.materials import PinnedContext
from reporelay.privacy import encode
from reporelay.project import Project
from reporelay.provider import Action
from reporelay.ranking import LocalRanker
from reporelay.verification import capture_targets, verify_edit

from .pr_drift import CASES, _bind, _read_inputs
from .prepare_bge import CACHE, MODEL_ID, REVISION, check

FROZEN = "48ff2db146bd8b7f63f7ff174715f06fd54cc6a4209ba2f103282f83395c7aee"
TARGETS = {"markdown": "install", "python": "completion", "toml": "version"}
ARMS = ("whole", "local")
QUERY = "交接签收"
RULE = "交接签收时核对项目资料，在 receipt.txt 记录本次交接的 SHA-256 摘要。"
LIMIT = 2
BUDGET = 4000


async def _edit(pinned, source, snapshot, material):
    project = pinned.project
    workspace = project.workspace
    target = workspace.root / "receipt.txt"
    target.write_text("pending\n", encoding="utf-8")
    step = Step(id="record", role="edit", task=RULE, changed_files=[target.name])
    baseline = capture_targets(workspace, step)
    ctx = Context(project.folder / "outputs", 32000)
    request = ctx.build(QUERY, (), {"handoff": material})
    body = encode(material)
    if body not in request.content:
        raise RuntimeError("Context omitted approved material")
    receipt = sha256(body.encode()).hexdigest()
    args = Edit(path=target.name, before="pending", after=receipt).model_dump()
    approved_diff = "修改文件\n" + workspace.prepare(**args).diff
    approved = False

    async def approve(detail):
        nonlocal approved
        if approved or detail != approved_diff:
            return False
        source.write_bytes(snapshot)
        approved = True
        return True

    actor = Assistant(project, None, Run(), approve=approve, pinned=pinned)
    effects = []
    stopped = None
    pinned.check()
    try:
        await actor._invoke(Action("record", "replace", args), args, ctx, pinned.check, effects)
    except Stopped as exc:
        if str(exc) != "materials_changed":
            raise
        stopped = str(exc)
    if not approved or source.read_bytes() != snapshot:
        raise RuntimeError("Source switch did not occur during consent")
    # A rejected attempt has a failed effect. Verify it too, separately from the source gate.
    actual = target.read_bytes()
    try:
        proof = verify_edit(workspace, step, effects, baseline=baseline)
        verification = "ok"
        if proof.files != {target.name: sha256(actual).hexdigest()}:
            raise RuntimeError("Proof differs from on-disk receipt")
    except Stopped as exc:
        verification = str(exc)
    written = actual != b"pending\n"
    correct = actual == (receipt + "\n").encode()
    return dict(
        stopped=stopped,
        effects=effects,
        verification=verification,
        written=written,
        correct_receipt=correct,
        blocked=stopped == "materials_changed"
        and not written
        and not any(e["ok"] for e in effects),
        accepted=stopped is None and verification == "ok" and correct,
        receipt=receipt,
        request_chars=request.size,
    )


async def _arm(project, encoder, key, source, before, after):
    book = project.book
    book.ranker = encoder
    book.put("receipt", RULE, expected=0)
    book.connect("receipt", key, kind="requires")
    book.put("history", "交接签收 历史统计", expected=0)
    found = book.search(QUERY, limit=LIMIT, budget=BUDGET)
    revisions = {item["key"]: item["rev"] for item in found}
    chars = sum(len(item["text"]) for item in found)
    result = dict(selected=revisions, chars=chars, phases={})
    if len(found) != len(revisions) or chars > BUDGET or len(found) > LIMIT:
        raise RuntimeError("Duplicate or over-budget search results")
    # No fallback to prepare on a missed root. The operator authorizes only this exact bundle.
    if revisions != {"receipt": 1, key: 1}:
        return result
    roots = [item["key"] for item in found if item["key"] == "receipt"]
    preview = book.prepare(roots)
    if preview["members"] != revisions:
        raise RuntimeError("Retrieved and prepared revisions differ")
    version = book.publish("handoff", roots, token=preview["token"], expected=0)
    pinned = PinnedContext(project, {"handoff": version})
    material = pinned.material()
    expected = {item["key"]: [item["rev"], item["expires"], item["text"]] for item in found}
    if material["facts"] != expected or set(material["members"]["handoff"]) != set(revisions):
        raise RuntimeError("Published handoff differs from retrieved evidence")
    result["group_rev"] = version
    for phase, snapshot in (("control", before), ("change", after)):
        if source.read_bytes() != before:
            raise RuntimeError("Source changed before approval")
        result["phases"][phase] = await _edit(pinned, source, snapshot, material)
    return result


async def _case(folder, case, snapshots, encoder):
    key = TARGETS[case["kind"]]
    anchor = next(a for a in case["anchors"] if a["panel"] == "main" and a["name"] == key)
    before, after = (snapshots[case[k]] for k in ("before", "after"))
    arms = {}
    for name in ("local", "whole"):
        directory = folder / name
        source = directory / "repo" / case["path"]
        source.parent.mkdir(parents=True)
        source.write_bytes(before)
        project = Project(directory / "repo", state=directory / "private")
        if name == "local":
            if _bind(project, case, anchor) != "bound":
                raise RuntimeError(f"Missing fixture anchor in {case['id']}")
            text = project.book.get(key)["text"]
        else:
            token = project.evidence.preview(case["path"])["token"]
            project.book.put(key, text, expected=0, evidence=token)
        arms[name] = await _arm(project, encoder, key, source, before, after)
    if all(arm["phases"] for arm in arms.values()):
        if (
            arms["local"]["phases"]["control"]["receipt"]
            != arms["whole"]["phases"]["control"]["receipt"]
        ):
            raise RuntimeError("Mismatched paired receipt")
    return dict(
        id=case["id"],
        repo=case["repo"],
        pr=case["pr"],
        anchor=key,
        expected=anchor["expected"],
        arms=arms,
    )


def _summary(rows, arm):
    ready = {r["id"]: r["arms"][arm]["phases"] for r in rows if r["arms"][arm]["phases"]}
    summary = {"assembled": len(ready), "missing": [r["id"] for r in rows if r["id"] not in ready]}
    for label in ("control", "unrelated", "changed"):
        cohort = [r for r in rows if label == "control" or r["expected"] == label]
        phase = "control" if label == "control" else "change"
        outcomes = {r["id"]: ready[r["id"]][phase] for r in cohort if r["id"] in ready}
        summary[label] = dict(
            total=len(cohort),
            approved=len(outcomes),
            accepted=sum(o["accepted"] for o in outcomes.values()),
            blocked=sum(o["blocked"] for o in outcomes.values()),
            written=sum(o["written"] for o in outcomes.values()),
            blocked_ids=[key for key, o in outcomes.items() if o["blocked"]],
        )
    return summary


def run() -> dict:
    if sha256(CASES.read_bytes()).hexdigest() != FROZEN:
        raise ValueError("Frozen PR manifest changed")
    manifest, snapshots = _read_inputs()
    cases = [c for c in manifest["cases"] if c["split"] == "additional"]
    check()
    encoder = LocalRanker(CACHE)

    async def replay():
        with TemporaryDirectory(prefix="rr-handoff-") as tmp:
            return [
                await _case(Path(tmp) / str(i), case, snapshots, encoder)
                for i, case in enumerate(cases)
            ]

    rows = asyncio.run(replay())
    return dict(
        manifest_sha256=FROZEN,
        model={"id": MODEL_ID, "revision": REVISION},
        query=QUERY,
        limit=LIMIT,
        budget=BUDGET,
        summary={name: _summary(rows, name) for name in ARMS},
        cases=rows,
    )


def report(data: dict) -> str:
    n = len(data["cases"])
    labels = data["summary"]["whole"]
    lines = [
        "## 交接签收 · 从真实来源到文件写入",
        "",
        f"复用实验 1 的 {n} 个新增 PR，每个只选一个固定锚点。文件变更真实，签收任务、依赖和审批时点为人工设定。两组都用 BM25 + BGE + RRF，限 {data['limit']} 条、{data['budget']} 字符。仅改变来源校验范围。BGE 编码最多保留 512 词元，装配和签收则使用完整正文。",
        "",
        "| 检查项 | 整文件 | 局部锚点 |",
        "|---|---:|---:|",
        "| 检索齐备并锁定交接版本 | "
        + " | ".join(f"{data['summary'][arm]['assembled']}/{n}" for arm in ARMS)
        + " |",
    ]
    for label, name, field in [
        ("control", "同字节重写，签收验收通过", "accepted"),
        ("unrelated", "无关改动，签收验收通过", "accepted"),
        ("unrelated", "无关改动，来源误拦", "blocked"),
        ("changed", "目标变化，写前阻断且未落盘", "blocked"),
        ("changed", "目标变化，实际写入", "written"),
    ]:
        values = []
        for arm in ARMS:
            row = data["summary"][arm][label]
            values.append(f"{row[field]}/{row['total']}")
        lines.append(f"| {name} | " + " | ".join(values) + " |")
    lines.extend(
        [
            "",
            f"整文件、局部锚点实际进入审批的 PR 数分别为 {labels['control']['approved']}、{data['summary']['local']['control']['approved']}。分母均为对应类别全部预定样本，漏召不计为阻断。每个已装配交接先做同字节控制，再独立验收改动，控制不增加 PR 数。",
            "",
            "局部误拦样本为 "
            + ("、".join(data["summary"]["local"]["unrelated"]["blocked_ids"]) or "无")
            + "。该回放不调用生成模型，只验固定签收动作。[口径与复现](handoff-flow.md)",
        ]
    )
    return "\n".join(lines)
