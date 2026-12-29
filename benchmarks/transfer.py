"""Fixed, PR-derived retrieval questions. No generated answers or private project data."""

import json
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from reporelay.memory import Notebook
from reporelay.ranking import LocalRanker

from .pr_drift import _read_inputs
from .prepare_bge import CACHE, MODEL_ID, REVISION, check

DATA = Path(__file__).parent / "data" / "admission_transfer.json"
FROZEN = "87fe242a79703018730f6d9fb011fbc3bdad048ecba7d7865d0c472e0b60dccd"
HOLDOUT = DATA.with_name("admission_holdout.json")
HOLDOUT_SHA = "05853084148502b4f8421bbef63763d0044cd2bdf32ece106b70600890be8a15"
MODES = {"bm25": "BM25", "bge": "BM25 + BGE + RRF"}


def _panels(path=DATA, expected=FROZEN):
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != expected:
        raise ValueError("Transfer fixture changed. Version the protocol before re-running.")
    manifest, blobs = _read_inputs()
    sources = {case["id"]: case for case in manifest["cases"]}
    panels = json.loads(raw)["panels"]
    for panel in panels:
        source = sources[panel["source"]]
        for side, start, stop, _ in panel["facts"].values():
            if not 1 <= start <= stop <= len(blobs[source[side]].decode().splitlines()):
                raise ValueError(f"Invalid source range in {panel['id']}")
    return panels


def _search(book, panel, case):
    # No target keys, oracle sentences, or graph hints are passed to search.
    rows = book.search(case["query"], limit=case["limit"], budget=case["budget"])
    keys = [row["key"] for row in rows]
    chars = sum(len(row["text"]) for row in rows)
    violations = []
    if len(keys) != len(set(keys)):
        violations.append("duplicate")
    if chars > case["budget"] or len(keys) > case["limit"]:
        violations.append("budget")
    for row in rows:
        if row["rev"] != 1 or row["text"] != panel["facts"][row["key"]][-1]:
            violations.append("body")
    for src, dst in panel["requires"]:
        if src in keys and dst not in keys:
            violations.append(f"missing {src} -> {dst}")
    tight = case["kind"] == "tight"
    if tight and set(case["roots"]).intersection(keys):
        violations.append("impossible root returned")
    return {
        "selected": keys,
        "chars": chars,
        "missing": sorted(set(case["must"]) - set(keys)),
        "complete": None if tight else not violations and set(case["must"]) <= set(keys),
        "violations": violations,
    }


def _summary(cases, mode):
    groups = {
        "all": {"dependent", "shared", "single"},
        "dependent": {"dependent", "shared"},
        "shared": {"shared"},
        "single": {"single"},
        "tight": {"tight"},
    }
    summary = {}
    for name, kinds in groups.items():
        rows = [case["result"][mode] for case in cases if case["kind"] in kinds]
        hits = sum(not r["violations"] if name == "tight" else r["complete"] for r in rows)
        summary[name] = {"hits": hits, "total": len(rows)}
    summary["missed"] = [c["id"] for c in cases if c["result"][mode]["complete"] is False]
    summary["violations"] = [c["id"] for c in cases if c["result"][mode]["violations"]]
    return summary


def run(*, heldout: bool = False) -> dict:
    path, digest = (HOLDOUT, HOLDOUT_SHA) if heldout else (DATA, FROZEN)
    panels = _panels(path, digest)
    check()
    encoders = {"bm25": None, "bge": LocalRanker(CACHE)}
    cases = []
    with TemporaryDirectory() as tmp:
        for panel in panels:
            books = {}
            for mode, ranker in encoders.items():
                book = Notebook(
                    Path(tmp) / f"{mode}.db", panel["id"], ranker=ranker, clock=lambda: 1
                )
                for key, (_, _, _, text) in panel["facts"].items():
                    book.put(key, text, expected=0)
                for left, right in panel["requires"]:
                    book.connect(left, right, kind="requires")
                books[mode] = book

            for question in panel["queries"]:
                targets = question["must"]
                chars = sum(len(panel["facts"][k][-1]) for k in targets)
                fits = len(targets) <= question["limit"] and chars <= question["budget"]
                if fits != (question["kind"] != "tight"):
                    raise ValueError(f"Incorrect budget label for {question['id']}")
                # The fixture defines correctness. Explicit lookup is a separate diagnostic.
                explicit = books["bm25"].prepare(question["roots"])["members"]
                row = {
                    **question,
                    "panel": panel["id"],
                    "source": panel["source"],
                    "target_chars": chars,
                    "explicit_matches": set(explicit) == set(targets),
                    "result": {
                        mode: _search(book, panel, question) for mode, book in books.items()
                    },
                }
                cases.append(row)
    return {
        "fixture_sha256": digest,
        "model": {"id": MODEL_ID, "revision": REVISION},
        "summary": {mode: _summary(cases, mode) for mode in MODES},
        "cases": cases,
    }


def report(data: dict) -> str:
    def cell(metric):
        return f"{metric['hits']}/{metric['total']} ({metric['hits'] / metric['total']:.1%})"

    split = "留出集" if data["fixture_sha256"] == HOLDOUT_SHA else "开发集"
    lines = [
        f"## 有限预算下的检索对照 · {split}",
        "",
        "取自 uv 和 pytest 三份公开 PR 的文件快照。中文转述、问题、依赖与必要材料均为评测标注。[来源与口径](transfer.md)",
        "",
        "| 检索方式 | 可容纳题齐备 | 含依赖齐备 | 其中共享前提 | 单项目标保留 | 放不下时未返回目标根 |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for mode, label in MODES.items():
        s = data["summary"][mode]
        cells = [cell(s[key]) for key in ("all", "dependent", "shared", "single", "tight")]
        lines.append(f"| {label} | " + " | ".join(cells) + " |")
    lines.extend(["", "只统计所需材料能否共同进入返回集。单项允许额外材料，预算不足题单列。"])
    for mode, label in MODES.items():
        s = data["summary"][mode]
        missed = "、".join(s["missed"]) or "无"
        violations = "、".join(s["violations"]) or "无"
        lines.append(f"\n- {label} 缺项题为 {missed}。契约违规题为 {violations}。")
    return "\n".join(lines)
