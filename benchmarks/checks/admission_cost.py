"""Compare single-query policy overhead on identical SQLite files, in alternating order."""

import importlib.util
import json
import platform
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from reporelay.memory import Notebook
from reporelay.ranking import LocalRanker

from ..comparison import BASE, ROOT
from ..prepare_bge import CACHE, check
from ..transfer import FROZEN, HOLDOUT, HOLDOUT_SHA, _panels


def _original(folder):
    # Only the notebook and its lexical scorer differ by import. Both arms use
    # one resident encoder and the same SQLite data, query, limit and budget.
    for name in ("__init__.py", "ranking.py"):
        source = subprocess.check_output(
            ["git", "show", f"{BASE}:src/reporelay/memory/{name}"], cwd=ROOT.parent
        )
        (folder / name).write_bytes(source)
    spec = importlib.util.spec_from_file_location("_baseline_notebook", folder / "__init__.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module.Notebook


def run():
    check()
    encoder = LocalRanker(CACHE)
    findings = {}
    with tempfile.TemporaryDirectory() as tmp:
        base = _original(Path(tmp))
        for label, ranker in (("bm25", None), ("hybrid", encoder)):
            jobs = []
            for i, panel in enumerate([*_panels(), *_panels(HOLDOUT, HOLDOUT_SHA)]):
                db = Path(tmp) / f"{label}-{i}.db"
                new = Notebook(db, "case", ranker=ranker, clock=lambda: 1)
                for k, (*_, text) in panel["facts"].items():
                    new.put(k, text, expected=0)
                for left, right in panel["requires"]:
                    new.connect(left, right)
                old = base(db, "case", ranker=ranker, clock=lambda: 1, readonly=True)
                jobs.extend((old, new, q) for q in panel["queries"])

            def sweep(index, tasks=jobs):
                times = []
                for old, new, q in tasks:
                    start = time.perf_counter_ns()
                    (old, new)[index].search(q["query"], limit=q["limit"], budget=q["budget"])
                    times.append(time.perf_counter_ns() - start)
                return times

            sweep(0)
            sweep(1)
            arms = ("before", "after")
            trials = [{arms[i]: sweep(i) for i in ((r % 2), 1 - (r % 2))} for r in range(10)]
            values = {
                key: statistics.median(sum(t[key]) / len(jobs) / 1e6 for t in trials)
                for key in arms
            }
            findings[label] = dict(median_round_mean_ms=values, elapsed_ns=trials)
    return {
        "base": BASE,
        "source": subprocess.check_output(
            ["git", "rev-parse", "HEAD:src"], cwd=ROOT.parent, text=True
        ).strip(),
        "python": platform.python_version(),
        "inputs": [FROZEN, HOLDOUT_SHA],
        "order": [q["id"] for _, _, q in jobs],
        "arms": findings,
    }


if __name__ == "__main__":
    data = run()
    (ROOT / "results" / "admission_cost.json").write_text(json.dumps(data, indent=2) + "\n")
    for name, result in data["arms"].items():
        print(name, result["median_round_mean_ms"])
