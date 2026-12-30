"""Offline controls for the attachment policy, independent of the scored tasks."""

import pytest

from benchmarks.handoff_e2e.memory import BUDGET, LIMIT, prepare, seed
from benchmarks.prepare_bge import CACHE, check
from reporelay.limits import Stopped
from reporelay.privacy import encode
from reporelay.project import Project
from reporelay.ranking import LocalRanker

QUERY = "按本项目当前发布要求构建文档"


@pytest.fixture(scope="module")
def encoder():
    if not (CACHE / "model.onnx").is_file():
        pytest.skip("Local BGE assets not installed")
    pytest.importorskip("onnxruntime")
    pytest.importorskip("tokenizers")
    check()
    return LocalRanker(CACHE)


def project(folder):
    root = folder / "repo"
    root.mkdir(parents=True, exist_ok=True)
    return Project(root, state=folder / "state")


def event(key, text, heading=None, *, requires=(), excludes=(), active=True):
    return dict(
        key=key,
        text=text,
        heading=heading,
        requires=list(requires),
        excludes=list(excludes),
        active=active,
    )


def test_no_memory_does_not_read_events_or_store(tmp_path):
    p = project(tmp_path)
    pinned, inputs, trace = prepare(p, "A", QUERY, [{}], None)
    assert pinned is inputs is None
    assert not trace["missing"] and trace["chars"] == trace["bytes"] == 0
    assert p.book.list_current() == []


def test_replay_and_vector_baseline(tmp_path, encoder):
    events = [
        event("policy", "文件式链接", "规范"),
        event("receipt", "旧系统发布已完成"),
        event("skip", "已撤销"),
        event("obsolete", "已过期", active=False),
    ]
    first = project(tmp_path)
    rules = first.workspace.root / "RULES.md"
    rules.write_text("# 规范\n文件式链接\n")
    seed(first, events)
    rules.write_text("# 规范\n目录式链接\n")
    events += [
        event("skip", "停止使用", active=False),
        event("policy", "目录式链接", "规范"),
    ]
    second = project(tmp_path)
    pinned, inputs, trace = prepare(second, "B", QUERY, events, encoder)
    assert pinned is None and trace["versions"] == {"policy": 2, "receipt": 1}
    assert inputs["policy"] == dict(seq=6, rev=2, source="RULES.md#规范", text="目录式链接")
    assert [e["text"] for e in second.book.history("policy")] == ["文件式链接", "目录式链接"]
    assert "目录式链接" not in encode(trace)
    docs = {"policy": "目录式链接", "receipt": "旧系统发布已完成"}
    vectors = encoder._encode([k + "\n" + t for k, t in docs.items()], query=False)
    scores = dict(zip(docs, (encoder._encode([QUERY], query=True) @ vectors.T)[0], strict=True))
    expected = sorted(docs, key=lambda k: (-scores[k], k))
    assert trace["ranked"] == trace["selected"] == list(inputs) == expected
    assert second.book.edges() == [] and second.book.catalog() == {}
    with pytest.raises(ValueError, match="transcript"):
        seed(second, [dict(events[0], text="rewritten"), *events[1:]])


def test_anchor_rejects_negated_statement(tmp_path):
    p = project(tmp_path)
    (p.workspace.root / "RULES.md").write_text("# 规范\n禁止使用目录式链接\n")
    with pytest.raises(ValueError, match="RULES.md"):
        seed(p, [event("policy", "使用目录式链接", "规范")])


def test_graph_versions_and_late_source_check(tmp_path, encoder):
    events = [
        event("a", "发布文档 html 需要规范，不兼容 b", requires=["s"], excludes=["b"]),
        event("b", "发布文档 dirhtml 需要规范", requires=["s"]),
        event("s", "文件式链接", "规范"),
    ]
    p = project(tmp_path)
    rules = p.workspace.root / "RULES.md"
    rules.write_text("# 规范\n文件式链接\n# 旁注\n记录\n")
    old, _, _ = prepare(p, "C", QUERY, events, encoder)
    rules.write_text("# 规范\n目录式链接\n# 旁注\n记录\n")
    events.append(event("s", "目录式链接", "规范"))
    p = project(tmp_path)
    new, inputs, trace = prepare(p, "C", QUERY, events, encoder)
    assert not inputs and trace["versions"]["s"] == 2
    assert len(set(trace["selected"]) & {"a", "b"}) == 1
    assert all(e["right_rev"] == 2 for e in p.book.edges() if e["kind"] == "requires")
    with pytest.raises(Stopped, match="materials_changed"):
        old.check()
    rules.write_text("# 规范\n目录式链接\n# 旁注\n更新\n")
    new.check()
    rules.write_text("# 规范\n停止发布\n# 旁注\n更新\n")
    with pytest.raises(Stopped, match="materials_changed"):
        new.check()


@pytest.mark.parametrize("arm", ["B", "C"])
def test_serialized_budget_without_fallback(tmp_path, encoder, arm):
    events = [event("big", "<" * 210)]
    p = project(tmp_path)
    pinned, inputs, trace = prepare(p, arm, QUERY, events, encoder)
    assert pinned is inputs is None and trace["missing"] and trace["chars"] == 0
    events.extend(event(f"x{i}", "发布文档") for i in range(6))
    pinned, inputs, trace = prepare(p, arm, QUERY, events, encoder)
    assert "big" not in trace["selected"] and len(trace["selected"]) == LIMIT
    data = {"handoff": pinned.material()} if pinned else {"prerequisite_reports": inputs}
    assert len(encode(data)) == trace["chars"] <= BUDGET
    assert len(encode(data).encode()) == trace["bytes"] > trace["chars"]
