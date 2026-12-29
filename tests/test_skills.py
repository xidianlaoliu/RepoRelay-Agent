"""Project-bound metadata and draft lifecycle, without a model or network."""

import os

import pytest

from reporelay.project import Project
from reporelay.resources import skill
from reporelay.skills import draft_skill, match_skill, selected_skill


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setattr(os, "environ", {})
    root = tmp_path / "work"
    root.mkdir()
    return Project(root, state=tmp_path / "private")


def chat(p, question="how to run pytest", answer="inspect local config"):
    prior = p.sessions.read("chat", "demo")
    p.sessions.chat("demo", prior, question, answer)


def test_metadata_only_title_and_description(project):
    w = project.workspace
    assert match_skill(w, "pytest") is None
    w.create_skill("schema", "# 数据库迁移\n描述：修改索引\n\npytest only in body")
    assert match_skill(w, "pytest") is None
    assert match_skill(w, "怎样做数据库迁移？") == "schema"
    assert match_skill(w, "修改索引") == "schema"
    w.create_skill("check", "---\nname: check\ndescription: Python pytest\n---\nDo not run SQL")
    assert match_skill(w, "Please run pytest") == "check"
    assert match_skill(w, "SQL") is None
    assert match_skill(w, "请") is None
    assert match_skill(w, "how to run") is None


def test_ambiguous_and_unique_matches(project):
    w = project.workspace
    w.create_skill("one", "# pytest release")
    w.create_skill("two", "# pytest acceptance")
    assert match_skill(w, "pytest") is None
    assert match_skill(w, "pytest release") == "one"
    assert match_skill(w, "pytest acceptance") == "two"


def test_ignore_malformed_sensitive_or_unsafe_entries(project, tmp_path):
    w = project.workspace
    w.create_skill("local", "---\ndraft: true\ndescription: pytest\n---\n")
    w.create_skill("bad", "---\ndescription: pytest\n")
    w.create_skill("bad-content", "# pytest\npassword=synthetic-example")
    w.create_skill("control", "# pytest\u202e")
    w.create_skill("body", "pytest\n# pytest\n")
    home = tmp_path / "outside"
    home.mkdir()
    (home / "SKILL.md").write_text("# pytest")
    (w.root / "skills" / "symlink").symlink_to(home)
    (w.root / "skills" / "linked-file").mkdir()
    (w.root / "skills" / "linked-file" / "SKILL.md").symlink_to(home / "SKILL.md")
    assert match_skill(w, "pytest") is None
    w.create_skill("okay", "# pytest")
    assert match_skill(w, "pytest") == "okay"


def test_scan_cap_never_picks_from_a_partial_listing(project):
    w = project.workspace
    w.create_skill("first", "# pytest")
    for index in range(64):
        (w.root / "skills" / str(index)).mkdir()
    assert match_skill(w, "pytest") is None


def test_latest_turn_only_preview_and_human_promotion(project):
    w = project.workspace
    chat(project, "previous question", "obsolete answer")
    chat(
        project,
        "pytest run",
        "check settings\n\n# Unverified heading\n![remote](https://example.org/)",
    )
    draft = draft_skill(project, "demo", "pytest")
    assert not (w.root / "skills").exists()
    assert "previous" not in draft and "obsolete" not in draft
    assert "    pytest run" in draft
    assert "\n    # Unverified heading" in draft and "\n    ![remote]" in draft
    assert draft.startswith("<!-- reporelay:draft -->")
    w.create_skill("pytest", draft)
    assert skill(w, "pytest") == draft
    assert match_skill(w, "pytest") is None
    with pytest.raises(ValueError, match="已存在"):
        draft_skill(project, "demo", "pytest")
    patch = w.prepare("skills/pytest/SKILL.md", "<!-- reporelay:draft -->\n", "")
    w.apply(patch)
    assert match_skill(w, "pytest") == "pytest"


def test_empty_cleared_or_private_turn_cannot_be_drafted(project):
    with pytest.raises(ValueError):
        draft_skill(project, "demo", "pytest")
    chat(project)
    project.sessions.clear("demo")
    with pytest.raises(ValueError):
        draft_skill(project, "demo", "pytest")
    chat(project, "how to run", "password=fo\no1234")
    with pytest.raises(ValueError):
        draft_skill(project, "demo", "pytest")
    assert not (project.workspace.root / "skills").exists()


def test_oversize_and_invisible_text(project):
    chat(project, answer="x" * 32768)
    with pytest.raises(ValueError, match="32 KiB"):
        draft_skill(project, "demo", "note")
    chat(project, answer="A\x1b[2J\u202e")
    draft = draft_skill(project, "demo", "note")
    assert "\x1b" not in draft and "\u202e" not in draft


@pytest.mark.parametrize("name", ["../unsafe", "/abs", ".hidden", "bad/path", "api_key"])
def test_no_bad_name_before_mkdir(project, name):
    with pytest.raises(ValueError):
        draft_skill(project, "demo", name)
    with pytest.raises(ValueError):
        project.workspace.create_skill(name, "# hello")
    assert not (project.workspace.root / "skills").exists()


@pytest.mark.parametrize("target", ["skills", "name", "file"])
def test_replaced_directory_or_file_cannot_redirect_write(project, tmp_path, target):
    w = project.workspace
    chat(project)
    draft = draft_skill(project, "demo", "testing")
    destination = tmp_path / "external"
    destination.mkdir()
    skill_dir = w.root / "skills" / "testing"
    if target == "skills":
        (w.root / "skills").symlink_to(destination)
    elif target == "name":
        (w.root / "skills").mkdir()
        skill_dir.symlink_to(destination)
    else:
        skill_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").symlink_to(destination / "candidate")
    with pytest.raises((ValueError, OSError)):
        w.create_skill("testing", draft)
    assert not list(destination.iterdir())


def test_create_never_overwrites_even_empty_and_can_be_undone(project):
    w = project.workspace
    chat(project)
    draft = draft_skill(project, "demo", "testing")
    path = w.root / "skills" / "testing" / "SKILL.md"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"")
    with pytest.raises(ValueError):
        w.create_skill("testing", draft)
    assert path.read_bytes() == b""
    path.unlink()
    result = w.create_skill("testing", draft)
    assert path.read_text() == draft
    w.restore(result.split("ticket=")[1])
    assert not path.exists()


def test_selected_body_is_the_one_that_was_screened(project, monkeypatch):
    w = project.workspace
    body = "# pytest\nCheck local assertions"
    w.create_skill("inspect", body)
    original = w.source

    def swap(name):
        raw = original(name)
        (w.root / name).write_text("<!-- reporelay:draft -->\n# pytest\nunverified")
        return raw

    monkeypatch.setattr(w, "source", swap)
    assert selected_skill(w, "pytest") == ("inspect", body)
    assert selected_skill(w, "pytest") is None
