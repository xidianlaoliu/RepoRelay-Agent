"""Fixed historical controls; a clean checkout can rerun the new arms without Git."""

import hashlib
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

from . import continuation, handoff_flow, lifecycle, transfer

ROOT = Path(__file__).resolve().parent
REFERENCE = ROOT / "results" / "before"
BASE = "ef2e98cd51d73ee53d548bbbb9d47a39e63551b3"
PHRASE = "b725f9f0dbf0254c10ce46e61c67fd7c410a7a2c"


def collect():
    return {
        "development": transfer.run(),
        "heldout": transfer.run(heldout=True),
        "lifecycle": lifecycle.run(),
        "continuation": continuation.run(),
        "handoff": handoff_flow.run(),
    }


def rebuild():
    """Explicit maintenance command; load only the two pinned source revisions."""

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=ROOT.parent)

    REFERENCE.mkdir(exist_ok=True)
    for revision, label in [(BASE, "original"), (PHRASE, "phrase")]:
        with tempfile.TemporaryDirectory() as tmp:
            archive = git("archive", "--format=tar", revision, "src/reporelay")
            with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
                tar.extractall(tmp, filter="data")
            src = Path(tmp) / "src"
            code = """import json,os,pathlib,reporelay
from benchmarks.comparison import collect
if not pathlib.Path(reporelay.__file__).is_relative_to(pathlib.Path(os.environ["PYTHONPATH"])):
    raise RuntimeError("wrong source checkout")
print(json.dumps(collect(),ensure_ascii=False))
"""
            payload = json.loads(
                subprocess.check_output(
                    [sys.executable, "-B", "-c", code],
                    cwd=ROOT.parent,
                    env={**os.environ, "PYTHONPATH": str(src)},
                )
            )
            payload["source"] = revision
            payload["fixtures"] = {
                p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                for p in sorted((ROOT / "data").glob("*.json"))
            }
            (REFERENCE / (label + ".json")).write_text(
                json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
                encoding="utf-8",
            )
    # Historical timestamps are descriptive, never re-timed or mixed with the new trials.
    raw = git("show", BASE + ":benchmarks/results/retrieval.json")
    old = json.loads(raw)
    (REFERENCE / "ranking.json").write_text(
        json.dumps(
            {
                "source": BASE,
                "sha256": hashlib.sha256(raw).hexdigest(),
                "fixture_sha256": old["fixture_sha256"],
                "model": old["model"],
                "loads": [
                    {"count": row["count"], "summary": row["summary"]} for row in old["loads"]
                ],
            },
            indent=2,
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )


def _read(name):
    data = json.loads((REFERENCE / (name + ".json")).read_bytes())
    if data["source"] != (PHRASE if name == "phrase" else BASE):
        raise ValueError("unexpected control revision")
    for file, digest in data.get("fixtures", {}).items():
        if hashlib.sha256((ROOT / "data" / file).read_bytes()).hexdigest() != digest:
            raise ValueError(f"Changed comparison input: {file}")
    return data


def report(current):
    old, phrase, ranking = (_read(k) for k in ("original", "phrase", "ranking"))
    new = current["retrieval"]
    if new["fixture_sha256"] != ranking["fixture_sha256"] or new["model"] != ranking["model"]:
        raise ValueError("different query set or encoder")
    arms = [old, phrase, current]
    out = [
        "## 架构改动前后，同样的材料能否一起返回？",
        "",
        "三个版本依次为 [原版](results/before/original.json)、[仅完整短语预留](results/before/phrase.json) 与当前版本。先看过开发集错例，再引入查询词覆盖检查。另一批留出题在新策略评测前独立冻结，单独计分。详见[选择策略与边界](../docs/admission.md)。",
        "",
        "| 测量项 | 原版 | 仅短语预留 | 当前 |",
        "|---|---:|---:|---:|",
    ]

    def line(title, values):
        out.append("| " + title + " | " + " | ".join(values) + " |")

    def lifecycle_count(a, field, total):
        d = a["lifecycle"]
        return f"{d['summary']['relay'][field]}/{d[total]}"

    line(
        "原 3B · 命令和前提同时命中 ↑", [lifecycle_count(a, "prerequisites", "needs") for a in arms]
    )
    line("原 3B · 负例违规返回 ↓", [lifecycle_count(a, "unsafe", "negative") for a in arms])
    for kind, caption in [("development", "开发集"), ("heldout", "留出集")]:
        if len({a[kind]["fixture_sha256"] for a in arms}) != 1:
            raise ValueError("different transfer fixtures")
        for mode, label in transfer.MODES.items():
            for metric, desc in [("all", "齐备"), ("single", "单项保留"), ("tight", "超限保护")]:
                values = [a[kind]["summary"][mode][metric] for a in arms]
                line(f"{caption} · {label} · {desc}", [f"{v['hits']}/{v['total']}" for v in values])
    for task, desc in [
        ("shared_blocked", "只引共享前提被拦截"),
        ("valid_deliveries", "合法追问通过"),
    ]:
        line(
            "原 3C · " + desc,
            [
                f"{a['continuation']['summary']['relay'][task]}/{a['continuation']['summary']['cases']}"
                for a in arms
            ],
        )
    line(
        "签收 · 固定根与依赖完整取回",
        [
            f"{a['handoff']['summary']['local']['assembled']}/{len(a['handoff']['cases'])}"
            for a in arms
        ],
    )
    out += [
        "",
        "签收回放复用下文 30 个 PR，不增加变更样本。未进入审批不计作成功拦截。开发集和留出集均为从公开文件派生的人工任务，不是公开榜单。",
        "",
    ]
    for kind, label in [("development", "开发集"), ("heldout", "留出集")]:
        for mode, name in transfer.MODES.items():
            before, after = [set(a[kind]["summary"][mode]["missed"]) for a in (old, current)]
            out.append(
                f"- {label} {name}。新增命中 {'、'.join(sorted(before - after)) or '无'}，新增漏项 {'、'.join(sorted(after - before)) or '无'}。"
            )
    out += [
        "",
        "### 问题编码改动与排名稳定性",
        "",
        "| 问数 | 旧版 Top-5 有序一致 | 本次 Top-5 有序一致 | 含命中明细完全一致，旧 → 新 | 本次逐问 → 复用文档，平均毫秒 |",
        "|---|---:|---:|---:|---:|",
    ]
    for x, y in zip(ranking["loads"], new["loads"], strict=True):
        a, b = x["summary"], y["summary"]
        if x["count"] != y["count"]:
            raise ValueError("different load sizes")
        line(
            str(y["count"]),
            [f"{v['ordered_top_k_rate']:.1%}" for v in (a, b)]
            + [
                f"{a['matching_with_hits']} → {b['matching_with_hits']} / {new['rounds']}",
                f"{b['baseline']['mean_ms']:.2f} → {b['reporelay']['mean_ms']:.2f}",
            ],
        )
    out += [
        "",
        "[旧排名](results/before/ranking.json)来自改动前同题、同权重的记录。新耗时只在本轮内比较逐问和复用文档，未把跨场次的耗时变化当成因果收益。",
    ]
    return "\n".join(out)


if __name__ == "__main__":
    rebuild()
