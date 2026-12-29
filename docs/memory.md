# Notebook 如何交接一组规则

假设本地测试用 pytest，CI 额外要求启动数据库。两条规则各有独立身份。若只改 CI，就新增一版 CI 规则，保留本地历史。若本次仅为排查问题临时切换本地命令，设定过期时间。过期后先停用，避免旧命令已经失效却自动生效。

在预算不足时，系统会尝试用完整的命令与前提替换查询词已经被覆盖的独立记录。精确查找、互斥关系及名额上限不变。[图解原理与代价](admission.md)

## 在临时目录试一遍

```python
from pathlib import Path
from tempfile import TemporaryDirectory
from reporelay.memory import Notebook

with TemporaryDirectory() as folder:
    now = 100
    book = Notebook(Path(folder) / "demo.db", "demo", clock=lambda: now)
    book.put("local", "pytest", expected=0, request_id="first")
    book.put("ci", "先启动数据库", expected=0)
    book.connect("ci", "local")
    preview = book.prepare(["ci"])
    assert preview["members"] == {"ci": 1, "local": 1}
    # 检查成员版本和正文后再发布
    book.publish("tests", ["ci"], expected=0, token=preview["token"])
    assert len(book.resolve({"tests": 1})) == 2
    book.put("local", "pytest -x", expected=1, temporary=True, ttl=10)
    now += 10
    assert book.get("local")["status"] == "expired"
    book.restore("local", expected=2, base=1)
    assert book.get("local")["rev"] == 3
```

此时尝试再次调用 `resolve({"tests": 1})` 会失败。恢复正文产生新版本，旧组仍锁定旧版本。用 `book.connect("ci", "local", expected=1)` 重新确认依赖，再预览、检查和发布后，调用者需要明确改用新组版本。撤销组使用 `withdraw`，返回的版本是下次发布时的 expected。目录只列未撤销组名和版本，不能据此判断组当前有效。

## 从 SQL 读懂写入和时序

先读 [Notebook](../src/reporelay/memory/__init__.py) 的表定义、`_change` 和 `_view`。事实主键为分区、身份、版本。分区由调用者指定，建议用稳定的项目标识。查询某个时间点已写入的最新版本用以下 SQL。

```sql
SELECT * FROM memory_facts
WHERE scope = ? AND key = ? AND created <= ?
ORDER BY rev DESC LIMIT 1
```

- 确定版本后再检查删除和过期。若先过滤过期行，数据库可能错误地返回被覆盖的老规则。时间采用 Unix 秒，假定本机时钟可靠，同一秒按版本决胜。
- `BEGIN IMMEDIATE` 先取得 SQLite 写锁。持锁期间比较 expected 与当前版本，冲突抛 ValueError。请求 ID 在分区内唯一，完全相同的重试直接拿回首次返回值，内容不同则拒绝。对应 Java 的 JDBC 事务加乐观版本检查。多进程之间仅用 Java synchronized 无法获得这个保障。
- 临时覆盖必须有有效的持久基线，禁止嵌套。恢复时保留基线原有的绝对到期时间。只有当前临时版本到期后才可以用指定的基线恢复。没有基线或基线过期、证据失效时，须重新写入。普通 ttl 到期也不自动回退。
- `get` 和 `list_current` 仅在 status 为 ok 时提供正文。带证据的写入必须当场通过验证。读取时没有验证器、验证器报错或拒绝均为 stale。调用验证器后再次核对时间。时钟非有限、早于创建或操作内倒退时拒绝读取当前版本。验证器由应用提供。history 与 at 供本机解释历史，不能当作当前授权内容。at 拒绝未来和异常时间。withdraw 仅撤销组，drop 则清空该分区、该键所有历史正文和证据，保留版本标记与请求摘要。它无法清理外部备份或保证磁盘物理擦除。启用 pgvector 后，删除事实也不会自动清除已生成的向量，见[存储边界](retrieval-quickstart.md)。

## 从候选找到可交付的整组

读 [排序](../src/reporelay/memory/ranking.py) 和 `search`。小型本机库逐条核查当前记录，对身份和正文一起检索。英文按词、中文按单字和相邻双字计数。BM25 提高稀有词的权重，让重复命中的收益逐渐降低，同时校正长文优势。参数 k1 为 1.2，b 为 0.75。忽略大小写的连续子串命中额外加 1。literal 模式仅看子串。可注入 ranker(query, texts) 接管非字面排序，后者接收当前有效的键到文本映射，返回有序键列表。只应使用可信的本地回调。

试着搜 `runner missing`，只有含 `runner` 的记录也能靠关键词命中。切换 literal 后，完整短语缺失就不会命中。中文单字容易带来误召回，适合用真实查询比较两种策略的前五条结果。全库扫描成本随正文总量增长，当前没有倒排索引或内置向量模型。

`requires` 指向必要前提，新增时用递归 SQL 检查反向可达性，发现环就回滚。边锁定两个端点的版本，任意一端变动都需要重新 connect 确认。旧库首次以可写模式打开时新增两列，旧依赖需要重新确认。互斥关系 excludes 对端点排序后存储，事实修订后仍然有效。搜索按候选顺序逐个展开全部前提，去重后计入条数和正文字符预算，冲突或放不下就跳过该候选。直接读取单条记录只检查该事实本身。检索结果用于发现候选，交付必须走固定组版本复核。

## 多问题发现与只读访问

`book.discover(["pytest", "数据库"], limit=2)` 只对当前已发布且验证通过的组成员排名。结果中 group 是组名，group_rev 是版本，hits 以从零起算的查询序号字符串为键，值为排序器直接返回的事实键列表。只因依赖被带出的记录不算直接命中。每轮给每道问题分配一个尚未入选的组。采用向量融合时，直接命中可包括语义候选，不保证字面包含或达到某个置信度。发现结果没有正文，各候选仍须经过 resolve 联合检查。

search 和 discover 都在关闭第一笔事务后执行排名。若排序器提供 rank_many，会批量处理多个子问。随后重新读取并核对。search 遇到候选集或关系改变会拒绝旧排名，discover 则过滤已变化或失效的组。只读客户端使用 `Notebook(db, scope, readonly=True)`，需要已初始化的数据库。连接采用 SQLite mode=ro，不执行建表或迁移，禁止 resolve_guard 和所有写入。

## 交付边界

`prepare` 摘要覆盖分区、有序入口键、成员版本及相关关系版本。关系即便关闭再打开也会改变版本。摘要用于检测变化，本身不提供身份认证。调用者负责决定哪些组允许使用，禁止把不可信输入直接作为授权。SQLite 分区依赖应用正确传参，无法防止有数据库文件权限的人直接读写。

`resolve` 一次接受至多四个组，跨组检查互斥，任何一个组失效都会拒绝整批。共享成员按组重复输出和计费。预算单位为 Python 正文字符数，不涵盖元数据和模型分词开销。

`resolve_guard` 允许把同库会话写入与复核放进一次事务。只用返回的连接执行短 SQL，禁止自行提交、切换事务或执行会隐式提交的脚本。正常退出前再次检查时间和证据，失败回滚。文件系统、模型调用和外部进程不受 SQLite 事务保护。不要在持锁时等待网络或用户输入。

运行 `.venv/bin/pytest tests/test_memory_notebook.py` 对照并发写入、跨分区重试、过期恢复、依赖环、互斥、版本改变和交付中证据失效。
