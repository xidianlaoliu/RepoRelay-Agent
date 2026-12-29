"""Content-addressed local evidence. Source code is parsed, never imported."""

import ast
import io
import json
import re
import tokenize
import tomllib
from contextlib import contextmanager
from contextvars import ContextVar
from hashlib import sha256
from pathlib import Path

from markdown_it import MarkdownIt

from .workspace import Workspace

_CONFIG = "pyproject.toml"
_LABELS = {
    "project.requires-python": "项目声明的 Python 版本要求",
    "tool.pytest.ini_options.testpaths": "pytest 默认测试路径",
    "tool.ruff.line-length": "Ruff 行宽",
    "tool.black.line-length": "Black 行宽",
    "tool.ruff.format.quote-style": "Ruff 引号风格",
    "tool.ruff.format.indent-style": "Ruff 缩进风格",
}
_INVALID = "来源无效、已变化或定位不唯一"


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _digest(value):
    return sha256(_json(value).encode()).hexdigest()


def _check(ok):
    if not ok:
        raise ValueError(_INVALID)


def _markdown(text, selector):
    env = {}
    tokens = MarkdownIt().parse(text, env)
    lines = text.split("\n")
    stack = []
    sections = []
    for i, t in enumerate(tokens):
        if t.type != "heading_open" or t.level:
            continue
        level = int(t.tag[1])
        start = t.map[0]
        while stack and stack[-1]["level"] >= level:
            stack.pop()["end"] = start
        title = tokens[i + 1].content
        names = [a["name"] for a in stack] + [title]
        row = dict(
            level=level,
            name=title,
            start=start,
            end=len(lines) - int(text.endswith("\n")),
            key=_digest(names),
            parents=stack.copy(),
        )
        sections.append(row)
        stack.append(row)
    matches = [s for s in sections if s["key"] == selector]
    _check(len(matches) == 1)
    section = matches[0]
    # Include each ancestor's introductory paragraphs but exclude sibling sections.
    context = []
    intro = "\n".join(lines[: sections[0]["start"]]).strip()
    if intro:
        context.append(intro)
    # A reference target in another section can change this section's meaning.
    refs = [*env.get("references", {}).values(), *env.get("duplicate_refs", [])]
    for ref in refs:
        first, last = ref["map"]
        context.append("\n".join(lines[first:last]))
    for parent in section["parents"]:
        _check(sum(s["key"] == parent["key"] for s in sections) == 1)
        stop = next(s["start"] for s in sections if s["start"] > parent["start"])
        context.append("\n".join(lines[parent["start"] : stop]))
    start, end = section["start"], section["end"]
    body = "\n".join(lines[start:end])
    return start + 1, end, "\n".join([*context, body]), [context, body]


def _unique_definition(scope, name):
    # Branches don't introduce a Python scope. Nested functions and classes do.
    pending = list(scope.body)
    count = 0
    while pending:
        node = pending.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            count += node.name == name
        elif isinstance(node, (ast.stmt, ast.ExceptHandler, ast.match_case)):
            pending.extend(ast.iter_child_nodes(node))
    _check(count == 1)


def _python(text, selector):
    tree = ast.parse(text)
    matches = []
    functions = (ast.FunctionDef, ast.AsyncFunctionDef)
    for node in tree.body:
        if isinstance(node, functions) and _digest(node.name) == selector:
            matches.append((None, node))
        if isinstance(node, ast.ClassDef):
            for member in node.body:
                if (
                    isinstance(member, functions)
                    and _digest(node.name + "." + member.name) == selector
                ):
                    matches.append((node, member))
    _check(len(matches) == 1)
    parent, node = matches[0]
    if parent:
        _unique_definition(tree, parent.name)
    _unique_definition(parent or tree, node.name)
    start = node.lineno
    if node.decorator_list:
        # AST expression positions may skip the opening @(... line.
        first = node.decorator_list[0].lineno
        for token in tokenize.generate_tokens(io.StringIO(text).readline):
            if token.start[0] > first:
                break
            if token.string == "@" and token.start[1] == node.col_offset:
                start = token.start[0]
        _check(start < node.lineno)
    end = node.end_lineno
    body = "\n".join(text.split("\n")[start - 1 : end])
    return start, end, body, body


def _fields(table, prefix=""):
    for key, value in table.items():
        if not re.fullmatch(r"[A-Za-z0-9_-]+", key):
            continue
        name = prefix + key
        if isinstance(value, dict):
            yield from _fields(value, name + ".")
        elif (
            isinstance(value, (str, int, float))
            or isinstance(value, list)
            and all(isinstance(v, (str, int, float)) for v in value)
        ):
            yield name, value


def _valid_config(key, value):
    if key.endswith("testpaths"):
        return (
            isinstance(value, list)
            and bool(value)
            and all(isinstance(x, str) and x.strip() for x in value)
        )
    if key.endswith("line-length"):
        return type(value) is int and value > 0
    if key.endswith("quote-style"):
        return value in ("single", "double", "preserve")
    if key.endswith("indent-style"):
        return value in ("space", "tab")
    return isinstance(value, str) and bool(value.strip())


class Evidence:
    def __init__(self, workspace: Workspace):
        self.workspace = workspace
        self._batch = ContextVar("evidence_batch", default=None)

    @contextmanager
    def batch(self):
        if self._batch.get() is not None:
            yield
            return
        seen = {}
        handle = self._batch.set(seen)
        try:
            yield
            _check(None not in seen)
        finally:
            self._batch.reset(handle)

    def _read(self, path):
        seen = self._batch.get()
        try:
            data = self.workspace.source(path)
        except (OSError, ValueError):
            if seen is not None and path in seen:
                seen[None] = True
            raise
        digest = sha256(data).hexdigest()
        if seen is not None:
            if seen.setdefault(path, digest) != digest:
                seen[None] = True
            _check(None not in seen)
        _check(b"\0" not in data)
        return data.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n"), digest

    def _resolve(self, path, kind, selector):
        _check(isinstance(path, str) and 0 < len(path) <= 1024 and str(Path(path)) == path)
        _check(kind in ("heading", "symbol", "field", "file"))
        _check(isinstance(selector, str) and re.fullmatch("[0-9a-f]{64}", selector))
        text, digest = self._read(path)
        suffix = Path(path).suffix.lower()
        if kind == "heading":
            _check(suffix in {".md", ".markdown"})
            start, end, body, proof = _markdown(text, selector)
        elif kind == "symbol":
            _check(suffix == ".py")
            start, end, body, proof = _python(text, selector)
        elif kind == "field":
            _check(suffix == ".toml")
            fields = [(k, v) for k, v in _fields(tomllib.loads(text)) if _digest(k) == selector]
            _check(len(fields) == 1)
            name, proof = fields[0]
            body = name + " = " + _json(proof)
            start = end = None
        else:
            _check(selector == _digest(None))
            body = text
            proof = digest
            start = 1 if text else None
            end = text.count("\n") + int(not text.endswith("\n")) if text else None
        token = _json([1, path, kind, selector, _digest([path, kind, selector, proof])])
        return dict(token=token, path=path, file_digest=digest, preview=body, line=start, end=end)

    def preview(
        self,
        path: str,
        *,
        heading: list[str] | None = None,
        symbol: str | None = None,
        field: str | None = None,
    ) -> dict:
        options = [
            (k, v)
            for k, v in (("heading", heading), ("symbol", symbol), ("field", field))
            if v is not None
        ]
        _check(len(options) <= 1)
        kind, value = options[0] if options else ("file", None)
        if heading is not None:
            _check(
                isinstance(heading, list)
                and 1 <= len(heading) <= 6
                and all(isinstance(h, str) and h.strip() for h in heading)
            )
        elif value is not None:
            _check(isinstance(value, str) and value.strip())
        try:
            return self._resolve(path, kind, _digest(value))
        except (
            OSError,
            ValueError,
            SyntaxError,
            tokenize.TokenError,
            OverflowError,
            RecursionError,
            TypeError,
        ):
            raise ValueError(_INVALID) from None

    def locate(self, token: str) -> dict:
        try:
            _check(isinstance(token, str) and len(token) <= 8192)
            data = json.loads(token)
            _check(isinstance(data, list) and len(data) == 5 and data[0] == 1)
            result = self._resolve(*data[1:4])
            _check(result["token"] == token)
            return result
        except (
            OSError,
            ValueError,
            SyntaxError,
            tokenize.TokenError,
            OverflowError,
            RecursionError,
            TypeError,
        ):
            raise ValueError(_INVALID) from None

    def verify(self, token: str) -> bool:
        try:
            self.locate(token)
            return True
        except ValueError:
            return False

    def scan(self) -> dict[str, dict]:
        try:
            with self.batch():
                text, _ = self._read(_CONFIG)
                result = {}
                for key, value in _fields(tomllib.loads(text)):
                    if key in _LABELS and _valid_config(key, value):
                        item = self.preview(_CONFIG, field=key)
                        item["text"] = f"{_LABELS[key]}为 {_json(value)}。"
                        result[key] = item
                return result
        except FileNotFoundError:
            return {}
        except (OSError, ValueError, OverflowError, RecursionError):
            raise ValueError(_INVALID) from None

    def accept(self, key: str, file_digest: str) -> tuple[str, str]:
        _check(isinstance(key, str) and key in _LABELS)
        item = self.scan().get(key)
        _check(item and item["file_digest"] == file_digest)
        return item["text"], item["token"]
