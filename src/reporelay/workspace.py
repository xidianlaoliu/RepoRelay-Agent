"""Small, text-only POSIX workspace with optimistic edit checks."""

import fcntl
import hashlib
import json
import os
import re
import stat
import unicodedata
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from difflib import unified_diff
from pathlib import Path
from uuid import uuid4

from .process import run_shell

MAX_BYTES = 1024 * 1024
DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


_SKIP_DIRS = {
    "venv",
    "env",
    "virtualenv",
    "node_modules",
    "vendor",
    "vendors",
    "site-packages",
    "dist-packages",
    "__pycache__",
    "cache",
    "caches",
    "deps",
    "third_party",
    "bower_components",
    "__pypackages__",
}
_PRIVATE_NAME = re.compile(
    r"(?:^|[._-])(?:credentials?|secrets?|passwords?|tokens?|private[._-]?key|"
    r"api[._-]?key|id_(?:rsa|dsa|ecdsa|ed25519)|pem|key|p12|pfx|jks|keystore)(?:[._-]|$)",
    re.I,
)


def _control(char):
    return unicodedata.category(char) in {"Cc", "Cf", "Cs", "Zl", "Zp"}


def _display(diff):
    # Escape literal backslashes too when rendering otherwise ambiguous escapes.
    if not any(c != "\n" and _control(c) for c in diff):
        return diff
    return "".join(ascii(c)[1:-1] if c != "\n" and (c == "\\" or _control(c)) else c for c in diff)


def _check(part: str):
    if (
        part.startswith(".")
        or any(_control(c) for c in part)
        or part.casefold().endswith((".pem", ".key", ".p12", ".pfx", ".env"))
        or _PRIVATE_NAME.search(part)
    ):
        raise ValueError("禁止访问隐藏、敏感或异常路径")


def _path(name: str, *, file=False) -> Path:
    path = Path(name)
    if not name.strip() or path.is_absolute() or (file and not path.parts):
        raise ValueError("请提供项目内的相对路径")
    for part in path.parts:
        _check(part)
    return path


def skill_path(name: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", name):
        raise ValueError("技能名称无效")
    return _path(f"skills/{name}/SKILL.md", file=True)


def _text(data: bytes) -> str:
    if len(data) > MAX_BYTES or b"\0" in data:
        raise ValueError("只支持不超过 1 MiB 的 UTF-8 文本")
    return data.decode("utf-8")


@dataclass(frozen=True)
class _Version:
    text: str
    mode: int
    identity: tuple[int, ...]

    def digest(self):
        return hashlib.sha256(repr(self).encode()).hexdigest()


@dataclass(frozen=True)
class Patch:
    path: str
    old: _Version | None
    new: str
    diff: str


def _identity(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _raw(parent: int, name: str, maximum: int):
    try:
        info = os.stat(name, dir_fd=parent, follow_symlinks=False)
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("仅允许无链接的普通文件")
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
    with os.fdopen(fd, "rb") as stream:
        if _identity(os.fstat(fd)) != _identity(info):
            raise ValueError("文件已变化")
        data = stream.read(maximum + 1)
        if len(data) > maximum:
            raise ValueError(f"文件超过 {maximum} 字节")
        if _identity(os.fstat(fd)) != _identity(info):
            raise ValueError("读取期间文件已变化")
    return data, info


def _load(parent: int, name: str) -> _Version | None:
    result = _raw(parent, name, MAX_BYTES)
    if result is None:
        return None
    data, info = result
    return _Version(_text(data), info.st_mode & 0o777, _identity(info))


def _write(parent, name, old, new, mode):
    temp = ".reporelay-" + uuid4().hex
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(new.encode())
            stream.flush()
            os.fchmod(fd, mode)
            os.fsync(fd)
            staged = os.fstat(fd)
        if _load(parent, name) != old:
            raise ValueError("文件已变化，请重新预览")
        if old is None:
            os.link(temp, name, src_dir_fd=parent, dst_dir_fd=parent, follow_symlinks=False)
            os.unlink(temp, dir_fd=parent)
        else:
            os.replace(temp, name, src_dir_fd=parent, dst_dir_fd=parent)
        result = _load(parent, name)
        if (
            not result
            or result.text != new
            or not os.path.samestat(staged, os.stat(name, dir_fd=parent, follow_symlinks=False))
        ):
            raise ValueError("写入后检测到并发修改")
        return result
    finally:
        with suppress(FileNotFoundError):
            os.unlink(temp, dir_fd=parent)


class Workspace:
    def __init__(self, root: Path, state: Path):
        self.root = Path(root).resolve(strict=True)
        self.state = Path(state).resolve(strict=True)
        if not self.root.is_dir() or not self.state.is_dir() or self.state == self.root:
            raise ValueError("需要独立的项目目录和状态目录")
        self._private = self.state.stat()
        self._root_info = self.root.stat()

    @contextmanager
    def _directory(self, path):
        fd = os.open(self.root, DIR_FLAGS)
        try:
            if not os.path.samestat(os.fstat(fd), self._root_info):
                raise ValueError("项目根目录已变化")
            for part in path.parts:
                child = os.open(part, DIR_FLAGS, dir_fd=fd)
                os.close(fd)
                fd = child
                if os.path.samestat(os.fstat(fd), self._private):
                    raise ValueError("禁止访问状态目录")
            yield fd
        finally:
            os.close(fd)

    @contextmanager
    def _locked(self):
        with (self.state / "workspace.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield

    def _skip(self, path):
        if path.name.casefold() in _SKIP_DIRS:
            return True
        with self._directory(path) as fd:
            try:
                os.stat("pyvenv.cfg", dir_fd=fd, follow_symlinks=False)
            except FileNotFoundError:
                return False
            return True

    def _scan_path(self, path):
        for folder in reversed([path, *path.parents]):
            if folder.parts and self._skip(folder):
                raise ValueError("不扫描虚拟环境、依赖和缓存目录")

    def _walk(self, path, depth, budget):
        with self._directory(path) as fd, os.scandir(fd) as entries:
            for entry in entries:
                if budget[0] <= 0:
                    return
                budget[0] -= 1
                try:
                    _check(entry.name)
                    info = entry.stat(follow_symlinks=False)
                    child = path / entry.name
                    if stat.S_ISDIR(info.st_mode) and not os.path.samestat(info, self._private):
                        if self._skip(child):
                            continue
                        yield child, True
                        if depth > 1:
                            yield from self._walk(child, depth - 1, budget)
                    elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                        yield child, False
                except (ValueError, OSError):
                    continue

    def browse(self, path: str = ".", depth: int = 2) -> str:
        if not 1 <= depth <= 12:
            raise ValueError("depth 范围为 1–12")
        self._scan_path(_path(path))
        budget = [2000]
        items = sorted(
            str(p) + ("/" if d else "") for p, d in self._walk(_path(path), depth, budget)
        )
        if not budget[0]:
            items.append("[已达到扫描上限]")
        return "\n".join(items) or "（空目录）"

    def _get(self, p):
        with self._directory(p.parent) as fd:
            return _load(fd, p.name)

    def source(self, path: str) -> bytes:
        p = _path(path, file=True)
        with self._directory(p.parent) as fd:
            result = _raw(fd, p.name, 2 * MAX_BYTES)
        if result is None:
            raise FileNotFoundError(path)
        return result[0]

    def read(self, path: str, start: int = 1, lines: int = 200) -> str:
        if start < 1 or lines < 1:
            raise ValueError("起始行和行数必须为正数")
        version = self._get(_path(path, file=True))
        if version is None:
            raise FileNotFoundError(path)
        return "".join(version.text.splitlines(True)[start - 1 : start - 1 + lines])

    def search(self, query: str, path: str = ".", limit: int = 30) -> str:
        if not query or not 1 <= limit <= 200:
            raise ValueError("请输入搜索文本，limit 范围为 1–200")
        p = _path(path)
        budget = [5000]
        if p.parts:
            with self._directory(p.parent) as fd:
                directory = stat.S_ISDIR(os.stat(p.name, dir_fd=fd, follow_symlinks=False).st_mode)
        else:
            directory = True
        self._scan_path(p if directory else p.parent)
        results = []
        for item, is_dir in self._walk(p, 32, budget) if directory else [(p, False)]:
            if is_dir:
                continue
            try:
                version = self._get(item)
            except (ValueError, OSError):
                if not directory:
                    raise
                continue
            if version:
                for i, line in enumerate(version.text.splitlines(), 1):
                    pos = line.find(query)
                    if pos >= 0:
                        results.append(f"{item}:{i}:{line[max(0, pos - 200) : pos + 800]}")
                        if len(results) == limit:
                            return "\n".join(results)
        if not budget[0]:
            results.append("[已达到扫描上限]")
        return "\n".join(results) or "未找到匹配"

    def prepare(self, path: str, before: str, after: str) -> Patch:
        p = _path(path, file=True)
        old = self._get(p)
        text = old.text if old else ""
        if old and not old.mode & 0o222:
            raise ValueError("禁止替换只读文件")
        if not before and text:
            raise ValueError("不能覆盖非空文件")
        if before:
            index = text.find(before)
            if index < 0 or text.find(before, index + 1) >= 0:
                raise ValueError("原片段必须精确匹配且唯一")
        new = _text(text.replace(before, after, 1).encode())
        if old and text == new:
            raise ValueError("文件内容没有变化")
        diff = unified_diff(
            text.splitlines(True),
            new.splitlines(True),
            "a/" + str(p) if old else "/dev/null",
            "b/" + str(p),
        )
        preview = "".join(
            s if s.endswith("\n") else s + "\n\\ No newline at end of file\n" for s in diff
        )
        return Patch(str(p), old, new, _display(preview) or f"新建空文件 {p}")

    def create_skill(self, name: str, text: str) -> str:
        """Create only the approved skill. The caller must already have consent."""
        path = skill_path(name)
        if not text.strip() or "\0" in text or len(text.encode()) > 32 * 1024:
            raise ValueError("技能必须是非空、至多 32 KiB 的 UTF-8 文本")
        parent = Path()
        for part in path.parent.parts:
            with self._directory(parent) as fd, suppress(FileExistsError):
                os.mkdir(part, mode=0o700, dir_fd=fd)
            parent /= part
        # apply reopens each directory without following links. old=None disallows
        # replacing any file (even an empty one) and uses an exclusive link at commit.
        return self.apply(Patch(str(path), None, text, ""), private_new=True)

    def apply(self, patch: Patch, *, private_new: bool = False) -> str:
        p = _path(patch.path, file=True)
        _text(patch.new.encode())
        ticket = uuid4().hex
        old = patch.old
        with self._locked(), self._directory(p.parent) as fd:
            if _load(fd, p.name) != old:
                raise ValueError("文件已变化，请重新预览")
            record = self.state / (ticket + ".json")
            backup = {
                "path": str(p),
                "old": old.text if old else None,
                "mode": old.mode if old else (0o600 if private_new else 0o644),
            }
            with record.open("x", encoding="utf8") as stream:
                json.dump(backup, stream)
            result = _write(fd, p.name, old, patch.new, backup["mode"])
            (self.state / (ticket + ".sha256")).write_text(result.digest())
        return f"已写入 {p} ticket={ticket}"

    def restore(self, ticket: str) -> str:
        if not re.fullmatch("[0-9a-f]{32}", ticket):
            raise ValueError("恢复编号格式错误")
        with self._locked():
            backup = json.loads((self.state / (ticket + ".json")).read_text())
            expected = (self.state / (ticket + ".sha256")).read_text()
            p = _path(backup["path"], file=True)
            with self._directory(p.parent) as fd:
                current = _load(fd, p.name)
                if not current or current.digest() != expected:
                    raise ValueError("文件已变化，无法恢复")
                if backup["old"] is None:
                    os.unlink(p.name, dir_fd=fd)
                else:
                    _write(fd, p.name, current, backup["old"], backup["mode"])
        return f"已恢复 {p}"

    async def run(self, command: str, timeout: float = 15) -> str:  # noqa: ASYNC109
        if not os.path.samestat(self.root.lstat(), self._root_info):
            raise ValueError("项目根目录已变化")
        return await run_shell(self.root, command, timeout)
