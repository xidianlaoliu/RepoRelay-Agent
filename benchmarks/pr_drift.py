"""Replay curated first-parent snapshots. Fixtures are data, never imported or executed."""

import json
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from reporelay.project import Project

HERE = Path(__file__).resolve().parent
CASES = HERE / "data" / "pr_drift_cases.json"
FILES = HERE / "data" / "pr_files"
PATHS = {"markdown": "README.md", "python": "testing/test_parseopt.py", "toml": "pyproject.toml"}


def _read_inputs():
    manifest = json.loads(CASES.read_bytes())
    snapshots = {}
    commits, pulls = set(), set()
    for name, expected in manifest["licenses"].items():
        if name != Path(name).name or sha256((FILES / name).read_bytes()).hexdigest() != expected:
            raise ValueError("License file mismatch")
    for kind in PATHS:
        blobs = json.loads((FILES / f"{kind}.json").read_bytes())
        for digest, text in blobs.items():
            content = text.encode("utf-8")
            if sha256(content).hexdigest() != digest:
                raise ValueError(f"Source hash mismatch: {digest}")
            snapshots[digest] = content
    for case in manifest["cases"]:
        pull = (case["repo"], case["pr"])
        if (
            case["path"] != PATHS[case["kind"]]
            or case["before"] == case["after"]
            or case["head"] in commits
            or pull in pulls
            or case["split"] not in {"additional", "development"}
            or case["base_license"] not in manifest["licenses"]
            or case["head_license"] not in manifest["licenses"]
            or any(
                a["expected"] not in {"changed", "unrelated"} or a["panel"] not in {"main", "probe"}
                for a in case["anchors"]
            )
        ):
            raise ValueError(f"Invalid or duplicate sample: {case['id']}")
        commits.add(case["head"])
        pulls.add(pull)
    return manifest, snapshots


def _bind(project, case, anchor):
    evidence = project.evidence
    selector = anchor["selector"]
    if case["kind"] == "toml":
        item = evidence.scan().get(selector)
        if item is None:
            return "not_discovered"
        text, token = evidence.accept(selector, item["file_digest"])
    else:
        options = {"heading": selector} if case["kind"] == "markdown" else {"symbol": selector}
        item = evidence.preview(case["path"], **options)
        text, token = item["preview"], item["token"]
    project.book.put(anchor["name"], text, expected=0, evidence=token)
    return "bound"


def _replay(directory, case, snapshots):
    root = directory / "repo"
    source = root / case["path"]
    source.parent.mkdir(parents=True)
    source.write_bytes(snapshots[case["before"]])
    project = Project(root, state=directory / "state")
    # Baseline uses RepoRelay's own whole-file proof and the exact same revalidation path.
    whole = project.evidence.preview(case["path"])
    project.book.put("whole", case["path"], expected=0, evidence=whole["token"])
    rows = []
    for anchor in case["anchors"]:
        try:
            status = _bind(project, case, anchor)
        except ValueError:
            status = "binding_failed"
        rows.append({**anchor, "binding": status})
    for phase, side in (("control", "before"), ("changed_file", "after")):
        source.write_bytes(snapshots[case[side]])
        baseline = project.book.get("whole")["status"]
        # Independent SHA check catches accidental benchmark drift or a broken baseline.
        if (baseline == "stale") != (sha256(source.read_bytes()).hexdigest() != case["before"]):
            raise RuntimeError(f"Whole-file proof disagrees with SHA-256: {case['id']}")
        for row in rows:
            local = project.book.get(row["name"])["status"] if row["binding"] == "bound" else None
            row[phase] = {"whole": baseline, "local": local}
    return {**case, "anchors": rows}


def _summary(rows):
    def ratio(n, d):
        return {"n": n, "d": d, "rate": n / d if d else None}

    def measure(subset, phase, method):
        return ratio(sum(r[phase][method] == "stale" for _, r in subset), len(subset))

    def pairs(subset):
        return {name: measure(subset, "changed_file", name) for name in ("whole", "local")}

    paired = [(c, r) for c, r in rows if r["binding"] == "bound"]
    negatives = [(c, r) for c, r in paired if r["expected"] == "unrelated"]
    positives = [(c, r) for c, r in paired if r["expected"] == "changed"]
    fir = pairs(negatives)
    avoided = fir["whole"]["n"] - fir["local"]["n"]
    return {
        "commits": len({c["head"] for c, _ in rows}),
        "coverage": ratio(len(paired), len(rows)),
        "labels": {
            label: sum(r["expected"] == label for _, r in rows)
            for label in ("unrelated", "changed")
        },
        "false_invalidation": fir,
        "avoided": avoided,
        "relative_reduction": ratio(avoided, fir["whole"]["n"]),
        "true_drift_recall": pairs(positives),
        "control_false_invalidation": {
            name: measure(paired, "control", name) for name in ("whole", "local")
        },
        "affected_changes": len({c["head"] for c, _ in positives}),
        "false_alarm_changes": len(
            {c["head"] for c, r in negatives if r["changed_file"]["local"] == "stale"}
        ),
    }


def run() -> dict:
    manifest, snapshots = _read_inputs()
    with TemporaryDirectory(prefix="rr-drift-") as folder:
        cases = [
            _replay(Path(folder) / str(i), case, snapshots)
            for i, case in enumerate(manifest["cases"])
        ]
    summary = {}
    failures = []
    for split in ("additional", "development"):
        rows = [(c, a) for c in cases if c["split"] == split for a in c["anchors"]]
        main = [(c, a) for c, a in rows if a["panel"] == "main"]
        summary[split] = {
            "main": _summary(main),
            "probe": _summary([(c, a) for c, a in rows if a["panel"] == "probe"]),
            "by_kind": {
                kind: _summary([(c, a) for c, a in main if c["kind"] == kind]) for kind in PATHS
            },
        }
        for c, a in rows:
            observed = a["changed_file"]["local"]
            if observed is None:
                reason = a["binding"]
            elif a["control"]["local"] != "ok":
                reason = "control_failure"
            elif observed != ("stale" if a["expected"] == "changed" else "ok"):
                reason = "false_invalidation" if observed == "stale" else "miss"
            else:
                continue
            failures.append(
                dict(id=c["id"], anchor=a["name"], panel=a["panel"], split=split, reason=reason)
            )
    # The pre-labelled handling of trailing blanks is contested. Re-score
    # that one observation separately without redefining the primary target.
    strict = [
        (
            case,
            dict(anchor, expected="changed")
            if (case["id"], anchor["name"]) == ("markdown-05", "caching")
            else anchor,
        )
        for case in cases
        if case["split"] == "additional"
        for anchor in case["anchors"]
        if anchor["panel"] == "main"
    ]
    return dict(
        whitespace_sensitivity=_summary(strict),
        seed=manifest["seed"],
        manifest_sha256=sha256(CASES.read_bytes()).hexdigest(),
        distinct_prs=len(cases),
        distinct_snapshots=len(snapshots),
        summary=summary,
        failures=failures,
        cases=cases,
    )


def report(data: dict) -> str:
    def rate(r):
        return f"{r['n']}/{r['d']} ({r['rate']:.1%})" if r["d"] else "—"

    primary = data["summary"]["additional"]
    s = primary["main"]
    lines = [
        "## 1 · 真实 PR 中的来源漂移",
        "",
        f"共 {data['distinct_prs']} 个不同 PR，每个取一个提交与第一父版本，比对 {data['distinct_snapshots']} 份去重文件快照。开发样本与新增样本分开统计。计分单位为提交与锚点的组合，同一 PR 的观察不独立。比例只针对可绑定的配对样本。",
        "",
        "| 样本 | PR 数 | 局部绑定覆盖 | 整文件误失效 ↓ | 局部误失效 ↓ | 误失效相对降幅 | 整文件漂移召回 ↑ | 局部漂移召回 ↑ |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for name, row in [
        ("新增合计", s),
        *primary["by_kind"].items(),
        ("开发样本", data["summary"]["development"]["main"]),
    ]:
        f, t = row["false_invalidation"], row["true_drift_recall"]
        lines.append(
            f"| {name} | {row['commits']} | {rate(row['coverage'])} | {rate(f['whole'])} | {rate(f['local'])} | {rate(row['relative_reduction'])} | {rate(t['whole'])} | {rate(t['local'])} |"
        )
    control = s["control_false_invalidation"]
    probe = primary["probe"]
    sensitivity = data["whitespace_sensitivity"]
    lines.extend(
        [
            "",
            f"新增主样本含 {s['labels']['unrelated']} 个目标无关、{s['labels']['changed']} 个目标改变的观察，涉及目标改变的 PR 有 {s['affected_changes']} 个。局部校验比整文件少误失效 {s['avoided']} 次，仍有 {s['false_alarm_changes']} 个 PR 出现局部误失效。未改字节重写控制的误失效为整文件 {rate(control['whole'])}、局部 {rate(control['local'])}，不计为新 PR。",
            "",
            f"另测一项能力。新增 TOML 的 `project.dependencies` 绑定覆盖 {rate(probe['coverage'])}，含 {probe['labels']['changed']} 个字段改变、{probe['labels']['unrelated']} 个字段未变的观察。未绑定的观察没有校验结果，不能记作放行、拦截或主样本召回。",
            "",
            f"另一个口径将 uv [#1557](https://github.com/astral-sh/uv/pull/1557) 缓存节的行尾空白删除也当作目标原文变动。这时局部误失效为 {rate(sensitivity['false_invalidation']['local'])}，局部漂移召回为 {rate(sensitivity['true_drift_recall']['local'])}。主表沿用标注时的口径。",
            "",
            "整文件校验在同一文件确有变化的条件下必定失效。这里衡量固定文件与指定目标的局部原文保持能力，不能外推线上误拦率或业务语义正确率。见[固定窗口与标注](pr_drift.md)和[逐条结果](results/pr_drift.json)。",
        ]
    )
    failures = [i for i in data["failures"] if i["panel"] == "main"]
    if failures:
        lines += ["", "主面板失败明细（同一 PR 的多个目标合并展示）", ""]
        for row in data["cases"]:
            failed = [i for i in failures if i["id"] == row["id"]]
            if failed:
                targets = "、".join(f"`{i['anchor']}`" for i in failed)
                reasons = ", ".join(sorted({i["reason"] for i in failed}))
                lines.append(
                    f"- [{row['repo']} #{row['pr']}]({row['pr_url']}) · {targets} · {reasons}。{row['reason']}"
                )
    return "\n".join(lines)
