"""Project-local queue for explicit, read-only runs. No daemon or automatic retry."""

import asyncio
import math
import sqlite3
import time
from collections.abc import Awaitable, Callable
from contextlib import closing, contextmanager
from pathlib import Path
from uuid import uuid4

from .privacy import require_safe

_TABLE = """CREATE TABLE IF NOT EXISTS local_jobs (
 id TEXT PRIMARY KEY, request_id TEXT UNIQUE, question TEXT NOT NULL,
 status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
 created REAL NOT NULL, updated REAL NOT NULL, owner TEXT, lease_until REAL,
 result TEXT, error TEXT)"""
_META = "id,status,attempts,created,updated,lease_until,error"


def _checked(text: str, limit: int) -> str:
    if not isinstance(text, str) or not text.strip() or len(text) > limit or "\0" in text:
        raise ValueError(f"需要非空文本，最多 {limit} 个字符")
    require_safe(text)
    text.encode("utf-8")
    return text


class Jobs:
    def __init__(self, db: Path, *, clock: Callable[[], float] = time.time):
        self.db = Path(db)
        self.clock = clock
        if self.db.is_symlink():
            raise ValueError("任务数据库不能是符号链接")
        with self._transaction() as conn:
            conn.execute(_TABLE)

    @contextmanager
    def _transaction(self, *, write=False):
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.row_factory = sqlite3.Row
            if write:
                conn.execute("BEGIN IMMEDIATE")
            yield conn

    def enqueue(self, question: str, *, request_id: str | None = None) -> str:
        question = _checked(question, 48000)
        with self._transaction(write=True) as conn:
            if request_id is not None:
                request_id = _checked(request_id, 128)
                existing = conn.execute(
                    "SELECT id,question FROM local_jobs WHERE request_id=?", (request_id,)
                ).fetchone()
                if existing:
                    if existing["question"] != question:
                        raise ValueError("同一请求编号不能用于不同问题")
                    return existing["id"]
            job_id = uuid4().hex
            now = self.clock()
            conn.execute(
                """INSERT INTO local_jobs (id,request_id,question,status,created,updated)
                        VALUES (?,?,?,'queued',?,?)""",
                (job_id, request_id, question, now, now),
            )
            return job_id

    def _view(self, row: sqlite3.Row) -> dict:
        if row is None:
            raise ValueError("任务不存在")
        result = dict(row)
        if result["status"] == "running" and result["lease_until"] <= self.clock():
            result["status"] = "expired"
        return result

    def get(self, job_id: str) -> dict:
        with self._transaction() as conn:
            return self._view(
                conn.execute(
                    f"SELECT {_META},question,result FROM local_jobs WHERE id=?", (job_id,)
                ).fetchone()
            )

    def list(self) -> list[dict]:
        with self._transaction() as conn:
            return [
                self._view(row)
                for row in conn.execute(f"SELECT {_META} FROM local_jobs ORDER BY rowid")
            ]

    def cancel(self, job_id: str) -> None:
        with self._transaction(write=True) as conn:
            found = conn.execute("SELECT status FROM local_jobs WHERE id=?", (job_id,)).fetchone()
            if not found:
                raise ValueError("任务不存在")
            conn.execute(
                """UPDATE local_jobs SET status='cancelled',owner=NULL,lease_until=NULL,updated=?
                       WHERE id=? AND status IN ('queued','running')""",
                (self.clock(), job_id),
            )

    def _claim(self, lease: float):
        with self._transaction(write=True) as conn:
            now = self.clock()
            row = conn.execute(
                """SELECT id,question FROM local_jobs
                WHERE status='queued' OR (status='running' AND lease_until<=?)
                ORDER BY rowid LIMIT 1""",
                (now,),
            ).fetchone()
            if not row:
                return None
            owner = uuid4().hex
            conn.execute(
                """UPDATE local_jobs SET status='running',attempts=attempts+1,
                       owner=?,lease_until=?,updated=? WHERE id=?""",
                (owner, now + lease, now, row["id"]),
            )
            return row["id"], row["question"], owner

    def _update(
        self, job_id: str, owner: str, *, lease: float | None = None, result: str | None = None
    ) -> bool:
        # Both renewals and terminal writes are fenced by ownership AND expiry.
        with self._transaction(write=True) as conn:
            now = self.clock()
            if lease is not None:
                values = ("running", owner, now + lease, None, None)
            elif result is not None:
                values = ("succeeded", None, None, result, None)
            else:
                values = ("failed", None, None, None, "任务失败或输出未通过安全检查")
            changed = conn.execute(
                """UPDATE local_jobs SET status=?,owner=?,lease_until=?,result=?,error=?,updated=?
                       WHERE id=? AND status='running' AND owner=? AND lease_until>?""",
                (*values, now, job_id, owner, now),
            )
            return changed.rowcount == 1

    async def work_one(
        self, worker: Callable[[str], Awaitable[str]], *, lease: float = 30
    ) -> dict | None:
        """Run one job. Cancellation leaves its lease to expire before explicit recovery."""
        if type(lease) not in (float, int) or not math.isfinite(lease) or lease <= 0:
            raise ValueError("租约秒数必须为有限正数")
        claim = await asyncio.to_thread(self._claim, lease)
        if claim is None:
            return None
        job_id, question, owner = claim

        async def perform():
            try:
                value = await worker(_checked(question, 48000))
                return _checked(value, 256000)
            except Exception:
                # Exceptions can contain credentials, paths, response bodies or user input.
                return None

        task = asyncio.create_task(perform())
        try:
            while True:
                done, _ = await asyncio.wait([task], timeout=min(lease / 3, 1.0))
                if done:
                    await asyncio.to_thread(self._update, job_id, owner, result=task.result())
                    break
                if not await asyncio.to_thread(self._update, job_id, owner, lease=lease):
                    break
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        return await asyncio.to_thread(self.get, job_id)
