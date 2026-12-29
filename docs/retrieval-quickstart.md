# 10 分钟理解 pgvector、Redis 和 Cross-Encoder

先读前四节。想看完整 Agent 运行过程，跳到[任务与上下文装配](agent-context.md)。检索效果与复现方法见[评测记录](evaluation.md)。

## 1 分钟 · 谁来决定一条记忆可不可以用

接手人搜“怎么跑测试”，系统命中了 `pytest`，但“禁止连接生产数据库”排在很后面。两件事需要分别解决。

1. 用户说的是“回归验证”，记忆里写的是“跑测试”。让语义检索弥补用词差异。
2. 即便语义模型把测试命令排到第一，也可能漏掉安全前提。提前登记 `requires` 依赖，在选中命令时连同前提一起校验。模型排名再高也不能绕过这一步。

| 组件 | 具体职责 | Java 开发者可以这样理解 |
| --- | --- | --- |
| SQLite | 记忆正文、版本、来源、依赖、交接组与会话 | 事务里的业务主表 |
| PostgreSQL + pgvector | 持久化文档向量，按余弦距离排序 | 用 JDBC 查一张可以重建的派生表 |
| Redis | 将本次候选的排列顺序缓存 300 秒 | 带 TTL 的查询缓存，只存序号 |
| 双编码器 Bi-Encoder | 分别把问题、文档变成向量 | 文档的计算结果可以按内容复用 |
| 交叉编码器 Cross-Encoder | 把问题和一篇文档一起输入模型，得到一个分数 | 对候选逐一精排，成本随候选数增加 |

这次保留 SQLite，避免拆散原有的交接校验和会话写入事务。不开新选项时，原来的本地 BM25 仍然能独立工作。

## 3 分钟 · 第一次查和第二次查有什么不同

```mermaid
flowchart TD
  A["问题 + 项目、用户、环境"] --> B["SQLite 筛选当前有效候选"]
  B --> C{"Redis 命中当前候选对应的完整排列吗"}
  C -->|是| V["回到本地账本复核"]
  C -->|否或不可用| D["本地 BM25 和子串匹配"]
  C -->|否或不可用| E["本机编码问题，补算缺失的文档向量"]
  E --> F["pgvector 仅在本批候选内计算余弦距离"]
  D --> G["RRF 融合两份名次"]
  F --> G
  G --> H["Cross-Encoder 精排前 16 条，保留后续顺序"]
  H --> I["尝试缓存排序序号"]
  I --> V
  V --> J{"来源、版本、依赖、有效期和预算满足吗"}
  J -->|是| K["交付事实或推荐交接组"]
  J -->|否| L["跳过不合格材料或停止"]
```

图中假设四个选项都开启。`brief` 从分区内可用事实选取内容。`discover` 只对已发布、可用的组成员排名，再轮换各子问推荐的组。`--literal` 直接走子串匹配。`chat --recall` 与 `team --recall` 复用搜索。指定 `--group` 则直接核验已知组，无需语义搜索。

**先理解双编码器。** 文档和问题各自编码，可以事先计算文档向量。单位向量的点积等于余弦相似度。pgvector 的 `<=>` 给出余弦距离，越小越接近。下方 SQL 省略了驱动参数绑定。

```sql
SELECT doc, embedding <=> :query_vector AS distance
FROM reporelay_vectors
WHERE namespace = :partition_and_model AND doc = ANY(:eligible_ids)
ORDER BY distance;
```

数据库只收到向量和摘要。主键是 `(namespace, doc)`。命名空间包含状态分区与编码模型指纹，文档摘要绑定键和内容。缺失向量才做推理，并发填充使用 `ON CONFLICT DO NOTHING`。当前精确计算限定集合内的距离，没有启用 HNSW。每次仍需获取可用候选，适合本地账本。大规模场景需要先测候选过滤成本及近似搜索带来的召回损失。

**再看融合与重排。** 词法与向量的分数尺度不同，RRF 只看名次。某条记录在两份榜单中分别排第 1、第 3，得分是 1/61 + 1/63。Cross-Encoder 再让问题与文档在同一次前向计算中相互影响。取前 16 条是本次成本上限，未证明最优。排第 17 的文档不会因此跳到第 1。打分时允许截断配对输入，交付仍使用本地完整事实。

## 5 分钟 · 缓存为什么不会把已删除的笔记送回来

- Redis 的键根据分区、模型指纹、排序配置版本、问题、全部候选键与内容的摘要生成。值只存相对于排序后候选键的整数排列，例如 `[2,0,1]`。命中也必须重新检查账本。
- 删文档或改正文会改变候选摘要。只改版本且正文相同可以复用名次，新版本、来源、依赖和时效仍由本地复核。Redis 中存在重复、缺失或越界序号时重新计算。合法但恶意的排列仍能影响排序，服务必须可信。
- Redis 断连时告警并重算。显式启用 pgvector 且需要查库时，查询失败会停止。故障时去掉 `--pgvector` 可改用本机向量计算。精排文件不兼容时拒绝运行，不把失败伪装成零命中。
- 向量是敏感派生数据。`forget` 清除本地正文后，旧向量不再参与当前集合的检索，但不会同步物理删除 PostgreSQL 中的旧向量。需要彻底擦除时，需单独管理派生表、缓存和备份。测试库可在无在途请求时整体重建。不要将本例直接用于多租户生产系统。

## 7 分钟 · 在本机试一下

进入 RepoRelay 根目录。本机已经准备好两份量化英文模型。下面只使用本机推理，独立临时目录不会改动日常记忆。模型更适合英文验证，中文项目需要单独选型测评。

```sh
uv sync --all-extras
export REPORELAY_MODELS="$HOME/.cache/reporelay/models"
.venv/bin/python scripts/prepare_models.py
lab=$(mktemp -d)
mkdir "$lab/project"
rr_demo() {
  .venv/bin/reporelay --root "$lab/project" --state "$lab/state" "$@"
}
rr_demo remember tests 'Use pytest for regression checks.' --expect 0
rr_demo remember policy 'Use a local stub. Never contact production.' --expect 0
rr_demo link tests policy --kind requires --expect 0
rr_demo --semantic "$REPORELAY_MODELS/bi" --rerank "$REPORELAY_MODELS/cross" brief 'How do I run tests?'
```

看到两条记录后，想想哪条是业务前提。再运行 `rr_demo brief pytest --literal --limit 1`。若只能给一条且命令必须带依赖，输出应为空。这里仅演示机制，正式排名数据来自 [SciFact](evaluation.md)。

### 启动可选的 PostgreSQL 和 Redis

已有独立实例时，用私有配置设置 `REPORELAY_PG_DSN` 和 `REPORELAY_REDIS_URL`，由管理员在专用数据库执行一次 [vectors.sql](../deploy/vectors.sql)。应用查询只需要表的 SELECT 和 INSERT 权限。设置后跳过下面的容器启动步骤。

本机演示也可使用 [Docker Compose](../deploy/compose.yaml)。要求 Docker 引擎已运行，端口 55432 和 56379 空闲。下方随机口令只适用于首次创建的演示环境。请在同一终端中操作。若要跨重启保留数据，将生成的口令保存在系统凭据管理器，复用原来的口令。不要把它们提交到仓库。

```sh
export RR_PG_PASSWORD="$(openssl rand -hex 24)"
export RR_REDIS_PASSWORD="$(openssl rand -hex 24)"
docker compose -f deploy/compose.yaml up -d --wait
docker compose -f deploy/compose.yaml exec -T pg psql -U relay -d relay -v ON_ERROR_STOP=1 < deploy/vectors.sql
export REPORELAY_PG_DSN="postgresql://relay:$RR_PG_PASSWORD@127.0.0.1:55432/relay"
export REPORELAY_REDIS_URL="redis://:$RR_REDIS_PASSWORD@127.0.0.1:56379/0"
```

### 10 分钟 · 检查新增的三段逻辑

```sh
rr_demo --semantic "$REPORELAY_MODELS/bi" --rerank "$REPORELAY_MODELS/cross" --pgvector --redis brief 'How do I run tests?'
REPORELAY_TEST_STORES=1 .venv/bin/pytest -v tests/test_retrieval.py
```

集成测试会在唯一分区中确认首次写向量、重复查询跳过向量计算、换问复用文档向量、内容变化失效和删除后不再返回，并检查真实 CLI 入口。仅在专用测试实例运行。用完容器后运行 `docker compose -f deploy/compose.yaml down`，数据库卷会保留。此次验证实际使用隔离的 PostgreSQL 16.2、pgvector 0.6.2、Redis 7.4.2 和 Unix 套接字。Compose 通过配置解析，未实跑容器。

## 源码阅读顺序与参考项目

1. [Notebook.search / discover](../src/reporelay/memory/__init__.py) 在 SQLite 事务内收集候选、事务外排名、返回前重查。排序器没有增加可见范围的权限。
2. [Retrieval.rank_many](../src/reporelay/ranking.py) 复用本机 ONNX Runtime，按需接入精排。借鉴 [Sentence Transformers](https://github.com/huggingface/sentence-transformers/blob/main/docs/cross_encoder/usage/usage.rst) 的两阶段思路。没有额外引入 PyTorch，代价是只支持约定的 ONNX 输入与单分数输出。
3. [VectorIndex 与 RankCache](../src/reporelay/retrieval_store.py) 直接使用 [pgvector-python 的 Psycopg 适配器与混合搜索示例](https://github.com/pgvector/pgvector-python/blob/master/examples/hybrid_search/rrf.py) 和 [redis-py](https://github.com/redis/redis-py)。保留已有中英文 BM25，避免把示例中的英文全文搜索直接套在中文笔记上。
4. [RRF 原论文，SIGIR 2009](https://doi.org/10.1145/1571941.1572114) 给出了基于排名融合的依据。Redis 缓存 300 秒和精排深度 16 是工程选择，论文没有为这个项目证明这些值最优。
