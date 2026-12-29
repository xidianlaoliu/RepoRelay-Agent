"""Optional derived data. Neither service can supply memory text or authorize a key."""

import hashlib
import json
import os
import warnings
from itertools import batched


def digest(value):
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


def _setting(name):
    value = os.getenv(name)
    if not value:
        raise ValueError(f"启用检索存储需要设置 {name}")
    return value


class VectorIndex:
    def __init__(self, namespace):
        self.namespace = namespace
        self.dsn = _setting("REPORELAY_PG_DSN")

    def rank(self, encoder, queries, docs):
        try:
            import psycopg
            from pgvector.psycopg import register_vector
        except ImportError:
            raise ValueError("请安装 retrieval 扩展") from None

        ids = {digest([key, text]): key for key, text in docs.items()}
        params = (self.namespace, list(ids))
        try:
            with psycopg.connect(
                self.dsn,
                connect_timeout=3,
                autocommit=True,
                options="-c statement_timeout=5000 -c lock_timeout=2000",
            ) as db:
                register_vector(db)
                existing = db.execute(
                    "SELECT doc FROM reporelay_vectors WHERE namespace=%s AND doc=ANY(%s)", params
                )
                missing = sorted(ids.keys() - {row[0] for row in existing}, key=ids.get)
                # Keep expensive encoding outside transactions. A concurrent fill is harmless.
                for batch in batched(missing, encoder.config.batch_size):
                    vectors = encoder._encode([docs[ids[key]] for key in batch], query=False)
                    with db.transaction(), db.cursor() as cur:
                        cur.executemany(
                            """INSERT INTO reporelay_vectors(namespace,doc,embedding) VALUES(%s,%s,%s)
                            ON CONFLICT(namespace,doc) DO NOTHING""",
                            [
                                (self.namespace, key, v)
                                for key, v in zip(batch, vectors, strict=True)
                            ],
                        )
                result = []
                for query in queries:
                    rows = db.execute(
                        """SELECT doc, embedding <=> %s AS distance FROM reporelay_vectors
                        WHERE namespace=%s AND doc=ANY(%s) ORDER BY distance""",
                        (query, *params),
                    )
                    distances = {doc: distance for doc, distance in rows}
                    if distances.keys() != ids.keys() or not all(
                        d is not None and 0 <= d <= 2 for d in distances.values()
                    ):
                        raise ValueError("pgvector 返回不完整或无效，已停止检索")
                    result.append(
                        [ids[d] for d in sorted(ids, key=lambda d: (distances[d], ids[d]))]
                    )
                return result
        except psycopg.Error:
            raise ValueError("pgvector 检索失败，请检查连接、扩展和表结构") from None


class RankCache:
    """Store only an ordinal permutation. The caller rechecks current local records."""

    def __init__(self, namespace):
        try:
            from redis import Redis, RedisError
            from redis.backoff import NoBackoff
            from redis.retry import Retry
        except ImportError:
            raise ValueError("请安装 retrieval 扩展") from None
        uri = _setting("REPORELAY_REDIS_URL")
        try:
            self.client = Redis.from_url(
                uri, socket_connect_timeout=0.5, socket_timeout=0.5, retry=Retry(NoBackoff(), 0)
            )
        except (RedisError, ValueError, TypeError):
            raise ValueError("Redis 地址配置无效") from None
        self.error = RedisError
        self.namespace = namespace

    def _keys(self, queries, docs):
        snapshot = digest(docs)
        return ["rr:rank:1:" + digest([self.namespace, snapshot, q]) for q in queries]

    def read(self, queries, docs):
        if not queries:
            return {}
        try:
            data = self.client.mget(self._keys(queries, docs))
        except self.error:
            warnings.warn("Redis 暂不可用，重新排序", RuntimeWarning, stacklevel=2)
            return {}
        keys = sorted(docs)
        result = {}
        for q, value in zip(queries, data, strict=True):
            if not value or len(value) > 16 * len(keys) + 2:
                continue
            try:
                indices = json.loads(value)
                if (
                    isinstance(indices, list)
                    and len(indices) == len(keys)
                    and all(type(i) is int for i in indices)
                    and sorted(indices) == list(range(len(keys)))
                ):
                    result[q] = [keys[i] for i in indices]
            except (ValueError, RecursionError):
                continue
        return result

    def write(self, results, docs):
        positions = {key: i for i, key in enumerate(sorted(docs))}
        try:
            with self.client.pipeline(transaction=False) as pipe:
                for key, order in zip(self._keys(results, docs), results.values(), strict=True):
                    pipe.set(key, json.dumps([positions[k] for k in order]), ex=300)
                pipe.execute()
        except self.error:
            warnings.warn("Redis 写入失败，本次结果未缓存", RuntimeWarning, stacklevel=2)
