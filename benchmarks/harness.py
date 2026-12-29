"""White-box replay on a temporary project. Execute only hard-coded local actions."""

import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from reporelay.coding import Assistant
from reporelay.context import Context
from reporelay.dispatch import Plan, Step, run_plan
from reporelay.limits import Run
from reporelay.project import Project
from reporelay.provider import Action
from reporelay.verification import capture_targets, verify_edit

FIXTURE = Path(__file__).parent / "data/verification_cases.json"
FILES = {
    "change": ("mode.txt", "old", "local"),
    "wrong": ("mode.txt", "old", "other"),
    "correct": ("mode.txt", "other", "local"),
    "undo": ("mode.txt", "local", "old"),
    "other": ("notes.txt", "old", "local"),
}
COMMANDS = {
    "check": "grep -qx local mode.txt",
    "weak": "test -s mode.txt",
    "nonzero": "printf 'exit=0\\n'; exit 7",
}


async def _trial(case):
    with TemporaryDirectory(prefix="rr-proof-") as tmp:
        root = Path(tmp) / "repo"
        root.mkdir()
        target = root / "mode.txt"
        target.write_text("old")
        (root / "notes.txt").write_text("old")
        project = Project(root, state=Path(tmp) / "private")
        step = Step(
            id="write",
            role="edit",
            task="Set mode.txt to local",
            changed_files=["mode.txt"],
            check_command=COMMANDS.get(case["check"]),
        )
        baseline = capture_targets(project.workspace, step)
        ctx = Context(project.folder / "outputs", 32000)
        effects = []

        # The benchmark operator permits only these fixed inputs in this new directory.
        async def allow(detail):
            return project.workspace.root == root.resolve() and (
                (
                    detail.startswith("修改文件")
                    and any(f"b/{p}" in detail for p, _, _ in FILES.values())
                )
                or (
                    detail.startswith("执行 Shell")
                    and any(
                        c in detail
                        for c in ("grep -qx local mode.txt", "test -s mode.txt", "printf")
                    )
                )
            )

        # _invoke is the production host executor. There is no model in this experiment.
        actor = Assistant(project, None, Run(), approve=allow)
        for i, op in enumerate(case["ops"]):
            if op == "drift":
                target.write_text("external")
                continue
            if op in FILES:
                fn = "replace"
                path, before, after = FILES[op]
                args = dict(path=path, before=before, after=after)
            else:
                fn = "shell"
                args = dict(command=COMMANDS[op], timeout=5)
            await actor._invoke(
                Action(f"call_{i}", fn, args), args, ctx, actor.run.remaining, effects
            )

        report = json.dumps(effects, sort_keys=True)

        async def unchecked(step, inputs):
            return report

        async def verified(step, inputs):
            proof = verify_edit(project.workspace, step, effects, baseline=baseline)
            return report, proof

        result = {}
        for name, op in (("report_only", unchecked), ("verified", verified)):
            state = (await run_plan(Plan(steps=[step]), op))["write"]
            result[name] = {"status": state.status, "error": state.error}
        return dict(**case, effects=effects, goal_met=target.read_text() == "local", **result)


def run():
    cases = json.loads(FIXTURE.read_bytes())

    async def run_cases():
        return [await _trial(case) for case in cases]

    rows = asyncio.run(run_cases())
    summary = {}
    for arm in ("report_only", "verified"):
        summary[arm] = {}
        for label, field, value in [
            ("invalid", "valid_contract", False),
            ("valid", "valid_contract", True),
            ("wrong_content", "goal_met", False),
        ]:
            subset = [r for r in rows if r[field] == value]
            summary[arm][label] = {
                "total": len(subset),
                "accepted": sum(r[arm]["status"] == "ok" for r in subset),
            }
    return dict(cases=rows, summary=summary)


def report(data):
    lines = [
        "## 5 · 本机执行验收，补充机制测试",
        "",
        f"在 {len(data['cases'])} 条固定轨迹中，每条只回放一次，复用同一份工具回执。通用 run_plan 接受正常返回的回执文本，另一臂在返回前增加 verify_edit。没有调用模型，也没有将生成的回答冒充真实工具结果。",
        "",
        "| 检查项 | 仅返回报告 | 加入本机验收 |",
        "|---|---:|---:|",
    ]
    for label, metric in [
        ("不满足声明条件却放行", "invalid"),
        ("满足声明条件放行", "valid"),
        ("目标文件内容不正确却放行", "wrong_content"),
    ]:
        line = [label]
        for arm in ("report_only", "verified"):
            s = data["summary"][arm][metric]
            line.append(f"{s['accepted']}/{s['total']}")
        lines.append("| " + " | ".join(line) + " |")
    line = ["已放行轨迹中内容错误"]
    for arm in ("report_only", "verified"):
        passed = [r for r in data["cases"] if r[arm]["status"] == "ok"]
        line.append(f"{sum(not r['goal_met'] for r in passed)}/{len(passed)}" if passed else "—")
    lines.append("| " + " | ".join(line) + " |")
    errors = [
        r["id"] for r in data["cases"] if r["verified"]["status"] == "ok" and not r["goal_met"]
    ]
    lines += [
        "",
        "语义漏放样本为 "
        + (", ".join(errors) or "无")
        + "。测试要求 mode.txt 的值为 local。若计划只声明要改该文件，错误的值也可能形成合法净变更；本例用 grep -qx local 可识别错误值，仅检查文件非空不够。报告臂按定义会放行全部正常返回。两种条件比例的分母不同，不能相加。本表检验验收器，不估计真实模型的虚假完成率或返工收益。",
    ]
    return "\n".join(lines)
