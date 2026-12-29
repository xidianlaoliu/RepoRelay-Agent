"""Versioned facts and explicit, pinned delivery groups."""

import json
import math
import sqlite3
import time
from collections.abc import Callable
from contextlib import closing, contextmanager
from contextvars import ContextVar
from hashlib import sha256
from pathlib import Path

from .ranking import rank, terms

_SCHEMA = """
CREATE TABLE IF NOT EXISTS memory_facts(
 scope TEXT, key TEXT, rev INTEGER, text TEXT, evidence TEXT, created REAL,
 expires REAL, temporary INTEGER, base INTEGER, PRIMARY KEY(scope,key,rev));
CREATE TABLE IF NOT EXISTS memory_ops(
 scope TEXT, request TEXT, digest TEXT, rev INTEGER, PRIMARY KEY(scope,request));
CREATE TABLE IF NOT EXISTS memory_edges(
 scope TEXT, "left" TEXT, "right" TEXT, kind TEXT, rev INTEGER, active INTEGER, left_rev INTEGER, right_rev INTEGER,
 PRIMARY KEY(scope,"left","right",kind));
CREATE TABLE IF NOT EXISTS memory_groups(
 scope TEXT,name TEXT,rev INTEGER,roots TEXT,token TEXT,PRIMARY KEY(scope,name));
"""


def _check(ok, message="invalid argument"):
    if not ok:
        raise ValueError(message)


def _name(value):
    _check(isinstance(value, str) and value.strip() and len(value) <= 512 and "\0" not in value)
    return value


def _number(value, minimum=0):
    _check(type(value) is int and minimum <= value <= 2**53 - 1)
    return value


def _digest(data):
    return sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def _next(expected, actual):
    _check(_number(expected) == actual, "version conflict")
    return actual + 1


def _timestamp(value):
    _check(
        type(value) in (float, int) and 0 <= value <= 2**53 - 1 and math.isfinite(value),
        "invalid timestamp",
    )
    return value


class _ClockError(ValueError):
    """Clock failures must never be skipped as invalid search candidates."""


class Notebook:
    def __init__(
        self,
        db: Path,
        scope: str,
        *,
        verify: Callable[[str], bool] | None = None,
        clock: Callable[[], float] = time.time,
        ranker: Callable[[str, dict[str, str]], list[str]] | None = None,
        readonly: bool = False,
    ):
        self.db, self.scope = Path(db), _name(scope)
        self.ranker = ranker
        self.verify, self.clock = verify, clock
        self._last = ContextVar("operation_time", default=0)
        _check(type(readonly) is bool)
        self.readonly = readonly
        if readonly:
            _check(self.db.is_file(), "database unavailable")
            return
        self.db.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.executescript(_SCHEMA)
            # Existing unpinned edges stay invalid until explicitly reconnected.
            conn.execute("BEGIN IMMEDIATE")
            columns = {r[1] for r in conn.execute("PRAGMA table_info(memory_edges)")}
            for column in ("left_rev", "right_rev"):
                if column not in columns:
                    conn.execute(f"ALTER TABLE memory_edges ADD COLUMN {column} INTEGER")

    def _now(self, created=0):
        try:
            now = _timestamp(self.clock())
        except Exception:
            raise _ClockError("invalid clock") from None
        if now < max(created, self._last.get()):
            raise _ClockError("clock moved backwards")
        self._last.set(now)
        return now

    @contextmanager
    def _tx(self, write=False, *, since=0):
        _check(not (self.readonly and write), "read-only notebook")
        uri = self.db.absolute().as_uri() + ("?mode=rw" if write else "?mode=ro")
        token = self._last.set(since)
        try:
            with closing(sqlite3.connect(uri, uri=True)) as conn, conn:
                conn.row_factory = sqlite3.Row
                conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                self._now()
                yield conn
        finally:
            self._last.reset(token)

    def _verified(self, evidence):
        if evidence is None:
            return True
        try:
            return self.verify is not None and self.verify(evidence) is True
        except Exception:
            return False

    def _fresh(self, rows):
        now = self._now()
        _check(all(r["expires"] is None or now < r["expires"] for r in rows), "expired member")

    def _head(self, c, key):
        return c.execute(
            "SELECT * FROM memory_facts WHERE scope=? AND key=? ORDER BY rev DESC LIMIT 1",
            (self.scope, _name(key)),
        ).fetchone()

    def _view(self, row, key, *, historical=False):
        if row is None:
            return dict(
                key=key,
                rev=0,
                status="missing",
                evidence=None,
                expires=None,
                temporary=False,
                base=None,
                created=None,
            )
        item = dict(row)
        item.pop("scope")
        item["temporary"] = bool(row["temporary"])
        if not historical:
            self._now(row["created"])
        if row["text"] is None:
            status = "dropped"
        elif historical:
            status = "historical"
        else:
            valid = self._verified(row["evidence"])
            now = self._now(row["created"])
            status = "ok" if valid else "stale"
            if row["expires"] is not None and now >= row["expires"]:
                status = "expired"
        if status not in ("ok", "historical"):
            item.pop("text")
        item["status"] = status
        return item

    def get(self, key: str) -> dict:
        with self._tx() as c:
            return self._view(self._head(c, key), key)

    def history(self, key: str) -> list[dict]:
        with self._tx() as c:
            return [
                self._view(row, key, historical=True)
                for row in c.execute(
                    "SELECT * FROM memory_facts WHERE scope=? AND key=? ORDER BY rev",
                    (self.scope, _name(key)),
                )
            ]

    def at(self, key: str, timestamp: float) -> dict:
        with self._tx() as c:
            _check(_timestamp(timestamp) <= self._now(), "future timestamp")
            row = c.execute(
                "SELECT * FROM memory_facts WHERE scope=? AND key=? AND created<=? ORDER BY rev DESC LIMIT 1",
                (self.scope, _name(key), timestamp),
            ).fetchone()
            item = self._view(row, key, historical=True)
            if item["expires"] is not None and item["expires"] <= timestamp:
                item["status"] = "expired"
                item.pop("text", None)
            return item

    def put(
        self,
        key: str,
        text: str,
        *,
        expected: int,
        evidence: str | None = None,
        ttl: int | None = None,
        temporary: bool = False,
        request_id: str | None = None,
    ) -> int:
        _check(isinstance(text, str) and text.strip())
        _check(evidence is None or isinstance(evidence, str) and evidence.strip())
        _check(type(temporary) is bool and (ttl is not None or not temporary))
        if ttl is not None:
            _number(ttl, 1)
        return self._change(key, expected, request_id, text, evidence, ttl, temporary)

    def drop(self, key: str, *, expected: int, request_id: str | None = None) -> int:
        return self._change(key, expected, request_id)

    def restore(self, key: str, *, expected: int, base: int, request_id: str | None = None) -> int:
        return self._change(key, expected, request_id, restore=_number(base, 1))

    def _change(
        self,
        key,
        expected,
        request_id,
        text=None,
        evidence=None,
        ttl=None,
        temporary=False,
        restore=None,
    ):
        digest = _digest([_name(key), _number(expected), text, evidence, ttl, temporary, restore])
        with self._tx(True) as c:
            if request_id is not None:
                op = c.execute(
                    "SELECT digest,rev FROM memory_ops WHERE scope=? AND request=?",
                    (self.scope, _name(request_id)),
                ).fetchone()
                if op:
                    _check(op["digest"] == digest, "request already used")
                    return op["rev"]
            old = self._head(c, key)
            rev = _next(expected, old["rev"] if old else 0)
            _check(self._verified(evidence), "invalid evidence")
            now = self._now(old["created"] if old else 0)
            expires = now + ttl if ttl else None
            base = None
            if restore:
                _check(
                    old and old["temporary"] and old["base"] == restore and now >= old["expires"],
                    "restore unavailable",
                )
                source = c.execute(
                    "SELECT * FROM memory_facts WHERE scope=? AND key=? AND rev=?",
                    (self.scope, key, restore),
                ).fetchone()
                _check(self._view(source, key)["status"] == "ok", "base unavailable")
                now = self._now()
                _check(source["expires"] is None or now < source["expires"], "base expired")
                text, evidence, expires = source["text"], source["evidence"], source["expires"]
            elif text is None:
                _check(old and old["text"] is not None, "nothing to drop")
                c.execute(
                    "UPDATE memory_facts SET text=NULL,evidence=NULL WHERE scope=? AND key=?",
                    (self.scope, key),
                )
            elif temporary:
                _check(
                    old and not old["temporary"] and self._view(old, key)["status"] == "ok",
                    "base unavailable",
                )
                base = old["rev"]
                now = self._now()
                _check(old["expires"] is None or now < old["expires"], "base expired")
                expires = now + ttl
            if expires is not None:
                _timestamp(expires)
            c.execute(
                "INSERT INTO memory_facts VALUES(?,?,?,?,?,?,?,?,?)",
                (self.scope, key, rev, text, evidence, now, expires, temporary, base),
            )
            if request_id:
                c.execute(
                    "INSERT INTO memory_ops VALUES(?,?,?,?)", (self.scope, request_id, digest, rev)
                )
            return rev

    def _edges(self, c):
        return [
            dict(row)
            for row in c.execute(
                'SELECT "left","right",kind,rev,active,left_rev,right_rev FROM memory_edges WHERE scope=? ORDER BY 1,2,3',
                (self.scope,),
            )
        ]

    def edges(self) -> list[dict]:
        with self._tx() as c:
            return self._edges(c)

    def connect(
        self,
        left: str,
        right: str,
        *,
        kind: str = "requires",
        expected: int = 0,
        active: bool = True,
    ) -> int:
        _check(
            _name(left) != _name(right)
            and kind in ("requires", "excludes")
            and type(active) is bool
        )
        if kind == "excludes":
            left, right = sorted((left, right))
        with self._tx(True) as c:
            args = self.scope, left, right, kind
            old = c.execute(
                'SELECT rev FROM memory_edges WHERE scope=? AND "left"=? AND "right"=? AND kind=?',
                args,
            ).fetchone()
            rev = _next(expected, old["rev"] if old else 0)
            pins = (None, None)
            if active:
                endpoints = [self._view(self._head(c, key), key) for key in (left, right)]
                _check(all(row["status"] == "ok" for row in endpoints), "missing endpoint")
                self._fresh(endpoints)
                if kind == "requires":
                    pins = tuple(row["rev"] for row in endpoints)
            else:
                _check(old, "missing edge")
            c.execute(
                "INSERT OR REPLACE INTO memory_edges VALUES(?,?,?,?,?,?,?,?)",
                (*args, rev, active, *pins),
            )
            if active and kind == "requires":
                cycle = c.execute(
                    """
                  WITH RECURSIVE reachable(k) AS (
                    SELECT ? UNION SELECT e."right" FROM memory_edges e JOIN reachable r
                    ON e."left"=r.k WHERE e.scope=? AND e.active AND e.kind='requires'
                  ) SELECT 1 FROM reachable WHERE k=?""",
                    (right, self.scope, left),
                ).fetchone()
                _check(not cycle, "dependency cycle")
            return rev

    @staticmethod
    def _compatible(keys, edges):
        return not any(
            e["active"] and e["kind"] == "excludes" and e["left"] in keys and e["right"] in keys
            for e in edges
        )

    def _closure(self, c, keys, edges, cache):
        _check(isinstance(keys, list) and keys)
        pending = [_name(k) for k in keys]
        result = {}
        while pending:
            key = pending.pop()
            if key in result:
                continue
            if key not in cache:
                cache[key] = self._view(self._head(c, key), key)
            item = cache[key]
            _check(item["status"] == "ok", "member unavailable")
            result[key] = item
            pending.extend(
                e["right"]
                for e in edges
                if e["active"] and e["kind"] == "requires" and e["left"] == key
            )
        for edge in edges:
            if edge["active"] and edge["kind"] == "requires" and edge["left"] in result:
                _check(
                    all(
                        result[edge[side]]["rev"] == edge[side + "_rev"]
                        for side in ("left", "right")
                    ),
                    "dependency changed",
                )
        _check(self._compatible(result, edges), "incompatible members")
        self._fresh(result.values())
        return result

    def _current(self, c):
        rows = c.execute(
            """
            SELECT f.* FROM memory_facts f JOIN (
               SELECT key, MAX(rev) rev FROM memory_facts WHERE scope=? GROUP BY key
            ) latest USING(key,rev) WHERE f.scope=? ORDER BY f.key
        """,
            (self.scope, self.scope),
        )
        return {row["key"]: self._view(row, row["key"]) for row in rows}

    def list_current(self) -> list[dict]:
        with self._tx() as c:
            rows = list(self._current(c).values())
            self._fresh(r for r in rows if r["status"] == "ok")
            return rows

    def _rank(self, queries, items, literal):
        docs = {k: k + "\n" + v["text"] for k, v in items.items()}
        if not docs or literal or self.ranker is None:
            orders = [rank(q, docs, literal) for q in queries]
        elif hasattr(self.ranker, "rank_many"):
            orders = self.ranker.rank_many(queries.copy(), docs.copy())
        else:
            orders = [self.ranker(q, docs.copy()) for q in queries]
        _check(len(orders) == len(queries), "invalid ranking")
        return [list(dict.fromkeys(k for k in order if k in docs)) for order in orders]

    def _candidates(self, c):
        edges = self._edges(c)
        cache = self._current(c)
        available = {}
        for key, item in cache.items():
            if item["status"] != "ok":
                continue
            try:
                self._closure(c, [key], edges, cache)
            except _ClockError:
                raise
            except ValueError:
                continue
            available[key] = item
        self._fresh(available.values())
        return edges, available

    @staticmethod
    def _fits(rows, limit, budget):
        return len(rows) <= limit and sum(len(v["text"]) for v in rows.values()) <= budget

    def _admit(self, c, order, query, edges, items, limit, budget, literal):
        """Exchange redundant singletons only. Never cut or evict an admitted bundle."""
        selected = {}
        protected = set()
        roots = {e["left"] for e in edges if e["active"] and e["kind"] == "requires"}
        phrase = query.strip().casefold()
        signals = set(terms(phrase)) if roots and not literal else set()
        matches = {}

        def hits(key):
            if key not in matches:
                matches[key] = signals.intersection(terms(key + "\n" + items[key]["text"]))
            return matches[key]

        for key in order:
            if key in selected:
                continue
            if len(selected) == limit:
                if not signals or len(protected) == limit:
                    break
                if key not in roots:
                    continue
            group = self._closure(c, [key], edges, items)
            candidate = selected | group
            if not self._compatible(candidate, edges):
                continue
            if not self._fits(candidate, limit, budget):
                if (
                    len(group) == 1
                    or not signals
                    or not any(len(t) > 1 for t in hits(key))
                    or not self._fits(group, limit, budget)
                ):
                    continue
                # Existing bundles stay intact. A replacement must preserve every
                # matched query term of each discarded single, even under character pressure.
                keep = protected.union(group)
                covered = set().union(*(hits(k) for k in keep))
                retains_phrase = any(phrase in items[k]["text"].casefold() for k in keep)
                for prior in reversed(selected):
                    if prior in keep or phrase in (
                        prior.casefold(),
                        items[prior]["text"].strip().casefold(),
                    ):
                        continue
                    if not retains_phrase and phrase in items[prior]["text"].casefold():
                        continue
                    if hits(prior) and hits(prior) <= covered:
                        del candidate[prior]
                        if self._fits(candidate, limit, budget):
                            break
                else:
                    continue
            selected = candidate
            if len(group) > 1:
                protected.update(group)
        return selected

    def search(
        self, query: str, *, limit: int = 5, budget: int = 4000, literal: bool = False
    ) -> list[dict]:
        _number(limit, 1)
        _number(budget, 1)
        _check(isinstance(query, str) and query.strip() and type(literal) is bool)
        with self._tx() as c:
            edges, docs = self._candidates(c)
            since = self._now()
        order = self._rank([query], docs, literal)[0]
        with self._tx(since=since) as c:
            current, items = self._candidates(c)
            _check(current == edges and items == docs, "search snapshot changed")
            selected = self._admit(c, order, query, current, items, limit, budget, literal)
            self._fresh(selected.values())
            return list(selected.values())

    def _published(self, c):
        groups = {}
        docs = {}
        edges = self._edges(c)
        active = c.execute(
            "SELECT * FROM memory_groups WHERE scope=? AND token IS NOT NULL ORDER BY name",
            (self.scope,),
        )
        for group in active:
            try:
                members = self._members(c, group, edges, docs)
            except _ClockError:
                raise
            except ValueError:
                continue
            groups[group["name"]] = (group["rev"], tuple(members))
        now = self._now()
        groups = {
            name: (rev, keys)
            for name, (rev, keys) in groups.items()
            if all(docs[k]["expires"] is None or now < docs[k]["expires"] for k in keys)
        }
        return groups, {k: docs[k] for _, keys in groups.values() for k in keys}

    def discover(self, queries: list[str], *, limit: int = 5, literal: bool = False) -> list[dict]:
        """Rank only published members. Give each subquery one new group per round."""
        _number(limit, 1)
        _check(
            type(literal) is bool
            and isinstance(queries, list)
            and queries
            and all(isinstance(q, str) and q.strip() for q in queries)
        )
        with self._tx() as c:
            groups, docs = self._published(c)
            since = self._now()
        orders = self._rank(queries.copy(), docs, literal)
        queues = []
        hits = {}
        for index, order in enumerate(orders):
            queue = {}
            for key in order:
                for name, (_, keys) in groups.items():
                    if key in keys:
                        queue.setdefault(name, None)
                        hits.setdefault(name, {}).setdefault(str(index), []).append(key)
            queues.append(iter(queue))
        with self._tx(since=since) as c:
            current, items = self._published(c)
            eligible = {
                name
                for name, (rev, keys) in groups.items()
                if current.get(name) == (rev, keys) and all(items[k] == docs[k] for k in keys)
            }
            chosen = {}
            while len(chosen) < limit:
                before = len(chosen)
                for queue in queues:
                    name = next((g for g in queue if g in eligible and g not in chosen), None)
                    if name is not None:
                        chosen[name] = dict(group=name, group_rev=groups[name][0], hits=hits[name])
                        if len(chosen) == limit:
                            break
                if len(chosen) == before:
                    break
            self._fresh(items[k] for name in chosen for k in groups[name][1])
            return list(chosen.values())

    def _prepare(self, c, keys, edges, cache):
        closure = self._closure(c, keys, edges, cache)
        members = {key: item["rev"] for key, item in closure.items()}
        relevant = [
            e
            for e in edges
            if e["left"] in members or (e["kind"] == "excludes" and e["right"] in members)
        ]
        return dict(members=members, token=_digest([self.scope, keys, members, relevant]))

    def prepare(self, keys: list[str]) -> dict:
        with self._tx() as c:
            return self._prepare(c, keys, self._edges(c), {})

    def _group(self, c, name):
        return c.execute(
            "SELECT * FROM memory_groups WHERE scope=? AND name=?", (self.scope, _name(name))
        ).fetchone()

    def publish(self, name: str, keys: list[str], *, token: str, expected: int) -> int:
        with self._tx(True) as c:
            old = self._group(c, name)
            rev = _next(expected, old["rev"] if old else 0)
            _check(self._prepare(c, keys, self._edges(c), {})["token"] == token, "preview changed")
            c.execute(
                "INSERT OR REPLACE INTO memory_groups VALUES(?,?,?,?,?)",
                (self.scope, name, rev, json.dumps(keys), token),
            )
            return rev

    def withdraw(self, name: str, *, expected: int) -> int:
        with self._tx(True) as c:
            old = self._group(c, name)
            _check(old and old["token"], "group unavailable")
            rev = _next(expected, old["rev"])
            c.execute(
                "UPDATE memory_groups SET rev=?,roots=NULL,token=NULL WHERE scope=? AND name=?",
                (rev, self.scope, name),
            )
            return rev

    def catalog(self) -> dict[str, int]:
        with self._tx() as c:
            return dict(
                c.execute(
                    "SELECT name,rev FROM memory_groups WHERE scope=? AND token IS NOT NULL ORDER BY name",
                    (self.scope,),
                )
            )

    def _members(self, c, group, edges, cache):
        preview = self._prepare(c, json.loads(group["roots"]), edges, cache)
        _check(preview["token"] == group["token"], "group changed")
        return preview["members"]

    def _resolve(self, c, pins, budget):
        edges = self._edges(c)
        cache = {}
        result = []
        for name, rev in pins.items():
            group = self._group(c, name)
            _check(
                group and group["token"] and group["rev"] == _number(rev, 1), "group unavailable"
            )
            for key in self._members(c, group, edges, cache):
                budget -= len(cache[key]["text"])
                _check(budget >= 0, "delivery exceeds budget")
                result.append(dict(cache[key], group=name, group_rev=rev))
        _check(self._compatible(cache, edges), "incompatible groups")
        self._fresh(result)
        return result

    @contextmanager
    def resolve_guard(self, pins: dict[str, int], *, budget: int = 6000):
        _check(isinstance(pins, dict) and len(pins) <= 4)
        _number(budget, 1)
        pins = pins.copy()
        with self._tx(True) as c:
            rows = self._resolve(c, pins, budget)
            yield c, rows
            self._resolve(c, pins, budget)

    def resolve(self, pins: dict[str, int], *, budget: int = 6000) -> list[dict]:
        _check(isinstance(pins, dict) and len(pins) <= 4)
        with self._tx() as c:
            return self._resolve(c, pins.copy(), _number(budget, 1))
