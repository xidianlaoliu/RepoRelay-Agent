"""Run all local comparisons. Does not construct a network model or use the user's ledger."""

import argparse
import asyncio
import hashlib
import json
import os
import platform
import sqlite3
import subprocess
import tempfile
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path

from . import (
    assembly,
    comparison,
    continuation,
    eval_longmemeval,
    handoff_flow,
    harness,
    lifecycle,
    pr_drift,
    prepare_bge,
    retrieval,
    retrieval_diagnostic,
    transfer,
)

ROOT = Path(__file__).resolve().parent
RESULTS = ROOT / "results"
SEED = 20261229
BASE = comparison.BASE
MODULES = {
    "pr_drift": pr_drift,
    "retrieval": retrieval,
    "retrieval_diagnostic": retrieval_diagnostic,
    "development": transfer,
    "heldout": transfer,
    "handoff": handoff_flow,
    "assembly": assembly,
    "lifecycle": lifecycle,
    "continuation": continuation,
    "harness": harness,
    "longmemeval_smoke": eval_longmemeval,
}


def _hash(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _save(path, raw):
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as f:
        f.write(raw)
    Path(f.name).replace(path)


def _json(path, data):
    _save(path, json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n")


def environment():
    root = ROOT.parent

    def git(*args):
        return subprocess.check_output(
            ["git", *args], cwd=root, text=True, stderr=subprocess.DEVNULL
        ).strip()

    try:
        head = git("rev-parse", "HEAD")
        changed = bool(git("status", "--porcelain", "--", "src", "uv.lock", "pyproject.toml"))
    except (OSError, subprocess.CalledProcessError):
        head, changed = None, None
    cpu = platform.processor() or platform.machine()
    if platform.system() == "Darwin":
        cpu = subprocess.check_output(
            ["sysctl", "-n", "machdep.cpu.brand_string"], text=True
        ).strip()
    elif Path("/proc/cpuinfo").exists():
        cpu = next(
            (
                line.split(":", 1)[-1].strip()
                for line in Path("/proc/cpuinfo").read_text().splitlines()
                if line.startswith("model name")
            ),
            cpu,
        )
    paths = [
        p for p in sorted((ROOT / "data").rglob("*")) if p.is_file() and not p.name.startswith(".")
    ]
    paths += sorted(ROOT.glob("*.py")) + [
        ROOT / "PROTOCOL.md",
        root / "uv.lock",
        root / "pyproject.toml",
    ]
    paths += sorted((root / "src").rglob("*.py"))
    paths += sorted(comparison.REFERENCE.glob("*.json"))
    paths += [
        path
        for path in (
            RESULTS / "preflight" / "retrieval.json",
            RESULTS / "first_run" / "retrieval.json",
        )
        if path.is_file()
    ]
    return dict(
        started=datetime.now(UTC).isoformat(),
        seed=SEED,
        source_baseline=BASE,
        checkout=head,
        business_changes=changed,
        system=platform.system(),
        os_version=platform.mac_ver()[0] or platform.release(),
        cpu=cpu,
        logical_cpus=os.cpu_count(),
        python=platform.python_version(),
        arch=platform.machine(),
        sqlite=sqlite3.sqlite_version,
        versions={
            name: version(name)
            for name in (
                "reporelay",
                "numpy",
                "onnxruntime",
                "tokenizers",
                "tiktoken",
                "markdown-it-py",
                "pydantic",
            )
        },
        file_sha256={str(p.relative_to(root)): _hash(p) for p in paths},
    )


def render():
    env = json.loads((RESULTS / "run.json").read_bytes())
    if environment()["file_sha256"] != env["file_sha256"]:
        raise ValueError("Code or fixtures have changed. Re-run before rendering.")
    data = {}
    for key, expected in env["outputs"].items():
        path = RESULTS / (key + ".json")
        if _hash(path) != expected:
            raise ValueError(f"Mixed or modified results: {path.name}")
        data[key] = json.loads(path.read_bytes())
    prefix = [
        "# RepoRelay · 记忆与上下文对照评测",
        "",
        "真实开源变更用于验证来源校验。固定工作负载用于检验速度、上下文表示与执行约束。两类证据分开解读，均未测量真实模型的代码修复成功率。",
        "",
        f"本次运行 {env['started']}（UTC）。{env['system']} {env['os_version']} / {env['cpu']} / {env['arch']} / {env['logical_cpus']} 逻辑核。Python {env['python']}，SQLite {env['sqlite']}，tiktoken {env['versions']['tiktoken']}，固定种子 {env['seed']}。",
        "",
        f"检出提交 `{env['checkout'] or '未知'}`，业务源码或锁文件工作区修改标志 `{env['business_changes']}`。模型版本见检索表。[运行清单与摘要](results/run.json) · [预先约定](PROTOCOL.md) · [复现指南](README.md)",
        "",
        "# 版本对照",
    ]
    sections = [
        "\n".join(prefix),
        comparison.report(data),
        "# 外部真实变更回放",
        pr_drift.report(data["pr_drift"]),
        handoff_flow.report(data["handoff"]),
        "# 机制验证与性能微基准",
        transfer.report(data["development"]),
        transfer.report(data["heldout"]),
    ]
    for key in (
        "retrieval",
        "retrieval_diagnostic",
        "assembly",
        "lifecycle",
        "continuation",
        "harness",
    ):
        sections.append(MODULES[key].report(data[key]))
        if key == "retrieval":
            sections.append(timing_check(data[key]))
    sections.extend(["# 适配器自检", eval_longmemeval.report(data["longmemeval_smoke"])])
    if oracle := data.get("longmemeval_oracle"):
        sections.append(
            f"另用官方清洗版 Oracle 文件做了 {len(oracle['questions'])} 题 dry-run。它预先挑选了证据会话，只检查格式兼容性，不能报告为正式检索或问答成绩。"
        )
    sections.append("## 边界与复核\n\n" + boundaries(data))
    sections.append(
        "## 结构化结果\n\n" + " · ".join(f"[{k}](results/{k}.json)" for k in env["outputs"])
    )
    _save(ROOT / "RESULTS.md", "\n\n".join(sections) + "\n")


def timing_check(latest):
    lines = [
        "### 计时波动与复跑记录",
        "",
        "初测与首次总控属于改造前的查询拼批路径。本次总控独立编码查询，仍复用文档。每次均为同一批问题和相同的五轮流程，主表只使用本次总控结果。",
        "",
        "| 场次 | 3 问均值加速 | 5 问 | 8 问 |",
        "|---|---:|---:|---:|",
    ]
    for name, key in [("初测", "preflight"), ("首次总控", "first_run"), ("本次总控", None)]:
        path = RESULTS / key / "retrieval.json" if key else None
        if path and not path.exists():
            continue
        data = json.loads(path.read_bytes()) if path else latest
        if data["model"] != latest["model"] or data["fixture_sha256"] != latest["fixture_sha256"]:
            continue
        label = f"[{name}](results/{key}/retrieval.json)" if key else name
        lines.append(
            "| "
            + label
            + " | "
            + " | ".join(f"{row['summary']['speedup_by_mean']:.2f}×" for row in data["loads"])
            + " |"
        )
    return "\n".join(lines)


def boundaries(data):
    pr = data["pr_drift"]["summary"]["additional"]["main"]
    q = data["retrieval"]["loads"][-1]["summary"]
    c = data["continuation"]["summary"]["relay"]
    state = data["lifecycle"]
    return "\n".join(
        [
            f"- 目标未变时仍有 {pr['false_invalidation']['local']['n']} 个局部误失效。祖先前言属于产品校验范围，标签则聚焦显式区块。字段支持范围与语义漂移另见[来源说明](pr_drift.md)。",
            f"- 最大负载 Top-5 有序一致率为 {q['ordered_top_k_rate']:.1%}。不能仅根据展示组相同推断排序无损。",
            f"- {state['positive']} 个正常轨迹中有 {state['summary']['relay']['incomplete']} 个未找齐。这是已知开发集。另看留出集，显式目标能否展开与开放检索能否优先找到它需要分别衡量。",
            f"- 单点追问只引公共前提仍有 {data['continuation']['summary']['cases'] - c['shared_blocked']} 例放行。这里只检查上轮分问的引用结构，不能证明语义充分。",
            "- 验收只能确认计划声明的条件。未指定内容断言时，改成错误值仍可能通过。以上均保留实测结果，未为得分改动项目代码。",
        ]
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--render-only", action="store_true", help="verify saved JSON and rebuild Markdown"
    )
    parser.add_argument(
        "--oracle", type=Path, help="optional pinned cleaned LongMemEval oracle JSON"
    )
    parser.add_argument("--bge-source", type=Path, help="already downloaded BGE directory")
    args = parser.parse_args()
    if args.render_only:
        render()
        return
    RESULTS.mkdir(exist_ok=True)
    if args.oracle and _hash(args.oracle) != eval_longmemeval.ORACLE_SHA:
        parser.error("unexpected pinned oracle SHA-256")
    prepare_bge.prepare(args.bge_source)
    env = environment()
    results = {}
    for key, module in MODULES.items():
        print(f"Running {key}", flush=True)
        if key == "retrieval_diagnostic":
            results[key] = module.run(results["retrieval"])
        elif key == "heldout":
            results[key] = transfer.run(heldout=True)
        else:
            results[key] = module.run()
    if args.oracle:
        results["longmemeval_oracle"] = asyncio.run(eval_longmemeval.evaluate(args.oracle, limit=4))
    if environment()["file_sha256"] != env["file_sha256"]:
        raise ValueError("Code or fixtures changed during the run")
    prepare_bge.check()
    env["finished"] = datetime.now(UTC).isoformat()
    env["outputs"] = {}
    for key, value in results.items():
        path = RESULTS / (key + ".json")
        _json(path, value)
        env["outputs"][key] = _hash(path)
    _json(RESULTS / "run.json", env)
    render()
    print("Wrote benchmarks/RESULTS.md")


if __name__ == "__main__":
    main()
