"""Local project boundaries and two small compare-and-swap conversation streams."""

import hashlib
import json
import os
import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from .evidence import Evidence
from .memory import Notebook
from .privacy import encode, require_safe
from .workspace import Workspace


def identifier(s: str) -> str:
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}", s):
        raise ValueError("名称须为 1 到 64 位字母、数字、点、下划线或连字符，以字母或数字开头")
    return s


def private_directory(path: Path) -> Path:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    stat = path.lstat()
    if path.is_symlink() or not path.is_dir() or stat.st_uid != os.getuid() or stat.st_mode & 0o077:
        raise ValueError("状态目录须为本人独占的真实目录（权限 700）")
    return path


@dataclass(frozen=True)
class Cursor:
    version: int = 0
    data: tuple = ()
    shared_keys: tuple[str, ...] = ()


_TABLE = """CREATE TABLE IF NOT EXISTS conversations(
  channel TEXT NOT NULL, name TEXT NOT NULL, version INTEGER NOT NULL,
  value TEXT NOT NULL, PRIMARY KEY(channel,name))"""


class Sessions:
    """chat saves bounded messages on request. evidence only saves citation identities."""

    def __init__(self, db: Path):
        self.db = db
        with closing(sqlite3.connect(db)) as c:
            c.execute(_TABLE)

    def read(self, channel: str, name: str) -> Cursor:
        with closing(sqlite3.connect(self.db)) as c:
            row = c.execute(
                "SELECT version,value FROM conversations WHERE channel=? AND name=?",
                (channel, identifier(name)),
            ).fetchone()
        if row is None:
            return Cursor()
        stored = json.loads(row[1])
        if channel == "evidence" and isinstance(stored, dict):
            return Cursor(row[0], tuple(stored["parts"]), tuple(stored["shared_keys"]))
        # Chat and older evidence sessions use the original list form.
        return Cursor(row[0], tuple(stored))

    def update(
        self, conn: sqlite3.Connection, channel: str, name: str, version: int, data: list | dict
    ) -> int:
        if not conn.in_transaction:
            raise ValueError("会话更新需要调用方持有事务")
        require_safe(data)
        args = (channel, identifier(name))
        conn.execute("INSERT OR IGNORE INTO conversations VALUES (?,?,0,'[]')", args)
        changed = conn.execute(
            "UPDATE conversations SET version=version+1,value=? WHERE channel=? AND name=? AND version=?",
            (encode(data), *args, version),
        ).rowcount
        if changed != 1:
            raise ValueError("session_changed · 会话已被其他操作更新或清空")
        return version + 1

    def chat(self, name: str, prior: Cursor, question: str, answer: str) -> int:
        turns = [*prior.data[-7:], {"question": question, "answer": answer}]
        with closing(sqlite3.connect(self.db)) as c, c:
            c.execute("BEGIN IMMEDIATE")
            return self.update(c, "chat", name, prior.version, turns)

    def clear(self, name: str) -> None:
        with closing(sqlite3.connect(self.db)) as c, c:
            c.execute("BEGIN IMMEDIATE")
            for channel in ("chat", "evidence"):
                c.execute(
                    """INSERT INTO conversations VALUES(?,?,1,'[]')
                     ON CONFLICT(channel,name) DO UPDATE SET version=version+1,value='[]'""",
                    (channel, identifier(name)),
                )


class Project:
    def __init__(
        self,
        root: Path,
        profile: str = "dev",
        env: str = "local",
        *,
        state: Path | None = None,
        readonly: bool = False,
        model_dir: Path | None = None,
        rerank_dir: Path | None = None,
        postgres: bool = False,
        redis: bool = False,
    ):
        root = root.resolve(strict=True)
        if not root.is_dir():
            raise ValueError("项目目录不存在")
        identity = encode([str(root), identifier(profile), identifier(env)])
        scope = hashlib.sha256(identity.encode()).hexdigest()
        base = (
            state or Path(os.getenv("XDG_STATE_HOME") or Path.home() / ".local/state") / "reporelay"
        )
        base = base.expanduser().absolute()
        if (
            base == root
            or root.is_relative_to(base.resolve())
            or base.resolve().is_relative_to(root)
        ):
            raise ValueError("项目目录和状态目录必须彼此独立")
        self.folder = base / scope
        if readonly and not self.folder.is_dir():
            raise ValueError("该环境还没有本地账本")
        private_directory(base)
        private_directory(self.folder)
        self.workspace = Workspace(root, self.folder)
        self.evidence = Evidence(self.workspace)
        self.environment = env
        self.profile = profile
        self.db = self.folder / "project.sqlite3"
        if self.db.is_symlink():
            raise ValueError("状态文件不能是符号链接")
        ranker = None
        if model_dir or rerank_dir or postgres or redis:
            from .ranking import Retrieval

            ranker = Retrieval(
                model_dir, rerank_dir, str(self.folder.resolve()), postgres=postgres, redis=redis
            )
        self.book = Notebook(
            self.db, scope, verify=self.evidence.verify, ranker=ranker, readonly=readonly
        )
        self.sessions = Sessions(self.db) if not readonly else None
