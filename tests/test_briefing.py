"""Offline protocol tests. No provider, subprocess or network is used."""

import asyncio

import pytest

from reporelay.briefing import Briefing, Topic, export
from reporelay.limits import Limits, Run, Stopped
from reporelay.privacy import encode
from reporelay.project import Project
from reporelay.provider import Action, Reply, Request

PINS = {"local": 1, "ci": 1}
QUESTIONS = ["本地用什么？", "CI 用什么？"]


class Script:
    def __init__(self, *steps, hook=None):
        self.steps = iter(steps)
        self.hook = hook
        self.requests = []
        self.caps = []

    async def count(self, request: Request) -> int:
        return 10

    async def generate(self, request: Request, cap: int) -> Reply:
        self.requests.append(request)
        self.caps.append(cap)
        if self.hook:
            self.hook(len(self.requests))
        name, arguments = next(self.steps)
        return Reply(action=Action(str(len(self.requests)), name, arguments), usage=(10, 5))


def read(group):
    return ("read", {"group": group})


def cite(*parts):
    return ("cite", {"parts": list(parts)})


def run(brief, script, *, confirmation=None, limits=None):
    return asyncio.run(brief.answer(script, Run(limits or Limits()), confirmation))


def publish(project, name, key):
    book = project.book
    book.publish(name, [key], expected=0, token=book.prepare([key])["token"])


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "source"
    root.mkdir()
    project = Project(root, state=tmp_path / "state")
    project.book.clock = lambda: 10
    project.book.put("common", "COMMON-RULE", expected=0)
    for key, body in [("local", "LOCAL-PYTEST"), ("ci", "CI-DATABASE")]:
        project.book.put(key, body, expected=0)
        project.book.connect(key, "common")
        publish(project, key, key)
    return project


def ref(brief, group, key=None):
    return next(k for k, v in brief.catalog[group].items() if v == (key or group))


def test_complete_groups_and_shared_input(project):
    brief = Briefing(project, QUESTIONS, PINS, topic=Topic("demo"))
    local, ci = ref(brief, "local"), ref(brief, "ci")
    model = Script(read("local"), read("ci"), cite([local], [ci]))
    result = run(brief, model)
    first, second, last = model.requests
    assert all(r.force for r in model.requests)
    assert {tool["name"] for tool in first.tools} == {"abstain", "read"}
    assert "COMMON-RULE" not in first.content
    assert "LOCAL-PYTEST" in second.content and "CI-DATABASE" not in second.content
    assert "CI-DATABASE" in last.content and last.content.count("COMMON-RULE") == 1
    assert result["parts"] == [[local], [ci]]
    assert len(result["records"]) == 4
    assert {row["id"] for row in result["records"] if row["selected"]} == {local, ci}
    prior = project.sessions.read("evidence", "demo")
    assert prior.version == 1
    assert prior.data == ([["local", 1, "local", 1]], [["ci", 1, "ci", 1]])
    assert "PYTEST" not in str(prior.data)


def test_semantic_limit_real_citation_does_not_prove_relevance(project):
    # A valid reference can be irrelevant. The protocol delivers original evidence only.
    brief = Briefing(project, ["月球有多远？"], {"local": 1})
    result = run(brief, Script(read("local"), cite([ref(brief, "local")])))
    assert result["purpose"] == "reference_only"
    assert "answer" not in result
    assert {row["text"] for row in result["records"]} == {"LOCAL-PYTEST", "COMMON-RULE"}


def test_invalid_selections_cannot_write(project):
    brief = Briefing(project, QUESTIONS, PINS, topic=Topic("demo"))
    a, b = ref(brief, "local"), ref(brief, "ci")
    for script in [
        Script(cite([a], [b])),
        Script(read("local"), cite([a], [b])),
        Script(read("local"), cite(["invented"], [a])),
        Script(read("local"), cite([a, a], [ref(brief, "local", "common")])),
        Script(read("local"), read("ci"), cite([a])),
        Script(
            read("local"),
            read("ci"),
            cite([ref(brief, "local", "common")], [ref(brief, "ci", "common")]),
        ),
        Script(("run_shell", {})),
        Script(read("unapproved")),
    ]:
        with pytest.raises(Stopped):
            run(brief, script)
    result = run(brief, Script(("abstain", {})))
    assert result["status"] == "abstained" and not result["records"]
    assert project.sessions.read("evidence", "demo").version == 0


def test_exclusion_precheck(project):
    project.book.connect("ci", "local", kind="excludes")
    for key in PINS:
        publish(project, key + "2", key)
    with pytest.raises(ValueError):
        Briefing(project, QUESTIONS, {"local2": 1, "ci2": 1})


def test_missing_evidence_after_model_call(project, tmp_path):
    path = tmp_path / "source" / "rules.md"
    path.write_text("Local reference")
    token = project.evidence.preview("rules.md")["token"]
    project.book.put("guide", "hello", expected=0, evidence=token)
    publish(project, "guide", "guide")
    brief = Briefing(project, ["guide?"], {"guide": 1}, topic=Topic("demo"))

    def remove(index):
        if index == 2:
            path.unlink()

    model = Script(read("guide"), cite([ref(brief, "guide")]), hook=remove)
    with pytest.raises((Stopped, ValueError)):
        run(brief, model)
    assert project.sessions.read("evidence", "demo").version == 0
    assert all(token not in r.content for r in model.requests)


def test_expiry_rolls_back_session_update(project, monkeypatch):
    project.book.put("short", "Temporary", ttl=1, expected=0)
    publish(project, "short", "short")
    brief = Briefing(project, ["规则"], {"short": 1}, topic=Topic("demo"))
    update = project.sessions.update

    def expire(*args, **kwargs):
        result = update(*args, **kwargs)
        project.book.clock = lambda: 11
        return result

    monkeypatch.setattr(project.sessions, "update", expire)
    with pytest.raises(ValueError):
        run(brief, Script(read("short"), cite([ref(brief, "short")])))
    assert project.sessions.read("evidence", "demo").version == 0


@pytest.mark.parametrize("topic", [Topic("demo", part=2), Topic("demo", group="ci@1")])
def test_explicit_focus_and_confirmation(project, topic):
    first = Briefing(project, QUESTIONS, PINS, topic=Topic("demo"))
    run(first, Script(read("local"), read("ci"), cite([ref(first, "local")], [ref(first, "ci")])))
    next_turn = Briefing(project, ["再看一次"], PINS, topic=topic)
    preview = next_turn.preview()
    ci = ref(next_turn, "ci")
    assert preview["first_choices"] == ["ci"]
    assert preview["previous_refs"] == [ci]
    for confirmation in (None, "wrong"):
        model = Script()
        with pytest.raises(Stopped):
            run(next_turn, model, confirmation=confirmation)
        assert not model.requests
    with pytest.raises(Stopped):
        run(
            next_turn,
            Script(read("ci"), cite([ref(next_turn, "ci", "common")])),
            confirmation=preview["confirmation"],
        )
    assert project.sessions.read("evidence", "demo").version == 1
    run(next_turn, Script(read("ci"), cite([ci])), confirmation=preview["confirmation"])
    updated = project.sessions.read("evidence", "demo")
    assert updated.version == 2 and updated.data == ([["ci", 1, "ci", 1]],)


def test_clear_prevents_stale_write(project):
    brief = Briefing(project, ["规则"], PINS, topic=Topic("demo"))

    def clear(index):
        if index == 2:
            project.sessions.clear("demo")

    with pytest.raises(Stopped):
        run(brief, Script(read("ci"), cite([ref(brief, "ci")]), hook=clear))
    state = project.sessions.read("evidence", "demo")
    assert state.version == 1 and not state.data
    assert project.sessions.read("chat", "demo").version == 1


def test_dynamic_context_and_limits(project):
    all_chars = Briefing(project, QUESTIONS, PINS).preview()["all_chars"]
    brief = Briefing(project, QUESTIONS, PINS, budget=all_chars - 1)
    model = Script(read("local"), ("abstain", {}))
    run(brief, model)
    assert not any(tool["name"] == "read" for tool in model.requests[-1].tools)
    with pytest.raises(Stopped):
        run(brief, Script(read("local"), read("ci")))
    with pytest.raises(Stopped):
        run(brief, Script(), limits=Limits(context=1))
    model = Script(read("local"))
    with pytest.raises(Stopped):
        run(brief, model, limits=Limits(tokens=32))
    assert model.caps == [22]


def test_readonly_export(project, tmp_path):
    ro = Project(tmp_path / "source", state=tmp_path / "state", readonly=True)
    body = export(ro, {"ci": 1}, 6000)
    assert "CI-DATABASE" in body and "COMMON-RULE" in body
    assert "LOCAL-PYTEST" not in body and "evidence" not in body
    assert "reference_only" in body and "<untrusted-data>" in body
    with pytest.raises((Stopped, ValueError)):
        export(ro, {"ci": 1}, 100)
    project.book.withdraw("ci", expected=1)
    with pytest.raises(ValueError):
        export(ro, {"ci": 1}, 6000)


def test_export_only_one_group(project):
    with pytest.raises((ValueError, Stopped)):
        export(project, PINS, 6000)


def test_preview_cannot_mutate_request(project):
    brief = Briefing(project, QUESTIONS, PINS)
    preview = brief.preview()
    preview["catalog"]["local"].clear()
    preview["versions"].clear()
    preview["previous_refs"].append("forged")
    fresh = brief.preview()
    assert fresh["versions"] == PINS
    assert set(fresh["catalog"]["local"].values()) == {"local", "common"}
    assert fresh["previous_refs"] == []


def test_delivery_counts_serialized_envelope_before_writing(project):
    def respond(brief):
        return run(
            brief,
            Script(read("local"), read("ci"), cite([ref(brief, "local")], [ref(brief, "ci")])),
        )

    size = len(encode(respond(Briefing(project, QUESTIONS, PINS))))
    short = Briefing(project, QUESTIONS, PINS, topic=Topic("demo"), delivery=size - 1)
    with pytest.raises(Stopped):
        respond(short)
    assert project.sessions.read("evidence", "demo").version == 0
    result = respond(Briefing(project, QUESTIONS, PINS, topic=Topic("demo"), delivery=size))
    assert len(encode(result)) == size


def test_follow_up_loads_all_focused_groups_but_can_narrow_final_selection(project):
    project.book.put("third", "THIRD-BODY", expected=0)
    publish(project, "third", "third")
    pins = {**PINS, "third": 1}
    first = Briefing(project, QUESTIONS, pins, topic=Topic("demo"))
    run(
        first,
        Script(
            read("local"),
            read("ci"),
            read("third"),
            cite([ref(first, "local"), ref(first, "ci")], [ref(first, "third")]),
        ),
    )
    topic = Topic("demo", part=1)
    with pytest.raises((ValueError, Stopped)):
        Briefing(project, ["继续"], {"local": 1}, topic=topic)
    second = Briefing(project, ["继续"], PINS, topic=topic)
    token = second.preview()["confirmation"]
    local = ref(second, "local")
    with pytest.raises(Stopped):
        run(second, Script(read("local"), cite([local])), confirmation=token)
    script = Script(read("local"), read("ci"), cite([local]))
    result = run(second, script, confirmation=token)
    assert "CI-DATABASE" in script.requests[-1].content
    assert {row["group"] for row in result["records"]} == {"local"}


def test_changed_preview_cannot_authorize_another_question(project):
    preview = Briefing(project, QUESTIONS, PINS).preview()
    changed = Briefing(project, ["另一个问题"], PINS)
    script = Script()
    with pytest.raises(Stopped):
        run(changed, script, confirmation=preview["confirmation"])
    assert not script.requests


def test_follow_up_requires_part_specific_anchor_even_if_common_was_cited(project):
    first = Briefing(project, QUESTIONS, PINS, topic=Topic("two"))
    run(
        first,
        Script(
            read("local"),
            read("ci"),
            cite(
                [ref(first, "local"), ref(first, "local", "common")],
                [ref(first, "ci"), ref(first, "ci", "common")],
            ),
        ),
    )
    follow = Briefing(
        project, ["continue"], dict(reversed(list(PINS.items()))), topic=Topic("two", part=2)
    )
    local, ci, common = ref(follow, "local"), ref(follow, "ci"), ref(follow, "ci", "common")
    preview = follow.preview()
    assert set(preview["previous_refs"]) == {ci, common}
    assert preview["cite_one_of"] == [ci]
    assert preview["first_choices"] == ["ci"]
    preview["cite_one_of"].append(common)
    prior = project.sessions.read("evidence", "two")
    for refs in ([common], [common, local]):
        with pytest.raises(Stopped, match="focus_not_cited"):
            run(
                follow,
                Script(read("ci"), read("local"), cite(refs)),
                confirmation=preview["confirmation"],
            )
        assert project.sessions.read("evidence", "two") == prior
    valid = Script(read("ci"), cite([common, ci]))
    result = run(follow, valid, confirmation=preview["confirmation"])
    assert result["parts"] == [[common, ci]]
    assert '"cite_one_of":["' + ci + '"]' in valid.requests[-1].content


def test_group_lookup_can_explicitly_target_common_rule(project):
    first = Briefing(project, QUESTIONS, PINS, topic=Topic("two"))
    run(
        first,
        Script(
            read("local"),
            read("ci"),
            cite(
                [ref(first, "local"), ref(first, "local", "common")],
                [ref(first, "ci"), ref(first, "ci", "common")],
            ),
        ),
    )
    follow = Briefing(project, ["common rule"], {"ci": 1}, topic=Topic("two", group="ci@1"))
    common = ref(follow, "ci", "common")
    assert (
        run(follow, Script(read("ci"), cite([common])), confirmation=follow.token)["status"]
        == "delivered"
    )


def test_asymmetric_citation_does_not_hide_shared_membership(project):
    original = Briefing(project, QUESTIONS, PINS, topic=Topic("mixed"))
    run(
        original,
        Script(
            read("local"),
            read("ci"),
            cite(
                [ref(original, "local")],
                [ref(original, "ci"), ref(original, "ci", "common")],
            ),
        ),
    )
    # Local is no longer authorized. No re-read of local is permitted for this query.
    project.book.withdraw("local", expected=1)
    f = Briefing(project, ["CI?"], {"ci": 1}, topic=Topic("mixed", part=2))
    assert f.preview()["cite_one_of"] == [ref(f, "ci")]
    assert len(f.preview()["previous_refs"]) == 2
    with pytest.raises(Stopped, match="focus_not_cited"):
        run(f, Script(read("ci"), cite([ref(f, "ci", "common")])), confirmation=f.token)
    assert project.sessions.read("evidence", "mixed").version == 1


def test_same_group_different_direct_keys_can_support_two_parts(project):
    first = Briefing(project, QUESTIONS, {"ci": 1}, topic=Topic("one-group"))
    result = run(first, Script(read("ci"), cite([ref(first, "ci")], [ref(first, "ci", "common")])))
    assert result["status"] == "delivered"
    f = Briefing(project, ["detail"], {"ci": 1}, topic=Topic("one-group", part=2))
    assert f.preview()["cite_one_of"] == [ref(f, "ci", "common")]
