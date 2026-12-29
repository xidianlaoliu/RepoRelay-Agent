"""Local, opt-in skill selection and human-reviewed notes from a completed turn."""

import re

from .memory.ranking import rank, terms
from .privacy import require_safe, visible
from .project import Project
from .resources import skill
from .workspace import Workspace, skill_path

_DRAFT = "<!-- reporelay:draft -->"
_GENERIC = {
    "help",
    "please",
    "the",
    "how",
    "for",
    "run",
    "with",
    "如何",
    "帮我",
    "使用",
    "检查",
    "运行",
}


def _metadata(text: str) -> str:
    """Accept simple one-line metadata, never score body text or execute YAML."""
    if _DRAFT in text:
        return ""
    lines = text.strip().splitlines()
    title = description = ""
    if lines[0].strip() == "---":
        for line in lines[1:]:
            if line.strip() == "---":
                break
            key, _, value = line.partition(":")
            if key == "title":
                title = value.strip()
            elif key == "description":
                description = value.strip()
            elif key == "draft" and value.strip().lower() != "false":
                return ""
        else:
            return ""
    elif lines[0].startswith("# "):
        title = lines[0][2:].strip()
        following = next((line for line in lines[1:] if line.strip()), "")
        if match := re.fullmatch(r"(?:description|描述)[:：]\s*(.+)", following, re.I):
            description = match[1]
    return f"{title} {description}".strip()[:512]


def _signals(text: str) -> set[str]:
    return {word for word in terms(text) if len(word) >= 2 and word not in _GENERIC}


def selected_skill(workspace: Workspace, question: str) -> tuple[str, str] | None:
    """Return at most one skill. Ambiguous or weak evidence means no automatic load."""
    require_safe(question)
    signals = _signals(question)
    if not signals:
        return None
    try:
        entries = workspace.browse("skills", depth=1).splitlines()
    except (ValueError, OSError):
        return None
    folders = [
        line.split("/")[1] for line in entries if line.startswith("skills/") and line.endswith("/")
    ]
    if len(folders) > 64 or "[已达到扫描上限]" in entries:
        return None
    docs = {}
    bodies = {}
    for name in folders:
        try:
            text = skill(workspace, name)
            require_safe([name, text])
            meta = _metadata(text)
        except (ValueError, OSError):
            continue
        if meta and visible(meta) == meta:
            docs[name] = meta
            bodies[name] = text
    candidates = rank(question, docs)
    if not candidates:
        return None
    best = candidates[0]
    hits = signals & _signals(docs[best])
    if not hits or (len(hits) == 1 and len(next(iter(hits))) < 3):
        return None
    if any(len(signals & _signals(docs[name])) >= len(hits) for name in candidates[1:]):
        return None
    # Return the exact document screened above. A second read could load a
    # replacement that was never matched, including an unapproved draft.
    return best, bodies[best]


def match_skill(workspace: Workspace, question: str) -> str | None:
    result = selected_skill(workspace, question)
    return result[0] if result else None


def draft_skill(project: Project, session: str, name: str) -> str:
    """Return a disabled, editable skill draft without creating any workspace files."""
    path = skill_path(name)
    require_safe([session, name])
    try:
        project.workspace.source(str(path))
    except FileNotFoundError:
        pass
    else:
        raise ValueError("技能文件已存在，请换一个名称")
    cursor = project.sessions.read("chat", session)
    if not cursor.data:
        raise ValueError("该会话没有可用的已完成问答")
    turn = cursor.data[-1]
    if not isinstance(turn, dict) or not all(
        isinstance(turn.get(k), str) and turn[k].strip() for k in ("question", "answer")
    ):
        raise ValueError("会话记录不完整")
    lines = [
        _DRAFT,
        f"# {name}",
        "",
        "请先核对适用范围、实际结果和隐私，再编辑标题与描述并删除首行草稿标记。",
    ]
    for title, key in (("问题", "question"), ("回答（未经验证）", "answer")):
        text = turn[key]
        require_safe(
            [text, "".join(line.strip() for line in text.splitlines()), "".join(text.split())]
        )
        # Indented Markdown code prevents the transcript from creating headings, links or HTML.
        lines.extend(["", "## " + title, ""])
        lines.extend("    " + visible(line) for line in text.split("\n"))
    draft = "\n".join(lines) + "\n"
    if len(draft.encode()) > 32 * 1024:
        raise ValueError("草稿超过 32 KiB，请手动提炼")
    require_safe(draft)
    return draft
