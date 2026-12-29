# 实验 2 · 多问检索一次能省下多少编码工作？

测试对象是本机检索器，问题来自同一批次。一个开发者也许既要核对测试命令，又要检查网络限制和配置来源。查询内容各不相同，项目中可供检索的文档却完全一样。这里检验把这些文档只编码一遍能节省多少整批时间，以及逐问名次是否改变。

## 在干净环境复现

从仓库根目录运行。需要 CPython 3.12 及以上版本和本项目的本地推理依赖。

```sh
uv sync --locked --extra semantic
.venv/bin/python -m benchmarks.prepare_bge
.venv/bin/python -m benchmarks.retrieval
```

第一次准备会从 [Xenova/bge-small-zh-v1.5 的固定快照](https://huggingface.co/Xenova/bge-small-zh-v1.5/tree/75c43b069aac4d136ba6bc1122f995fedcfd2781) 获取分词器与量化 ONNX 模型。若网络不便，可提前下载同一版本的 `tokenizer.json` 和 `onnx/model_quantized.onnx`，保持原目录相对结构，第二行换成以下命令。

```sh
.venv/bin/python -m benchmarks.prepare_bge --source /path/to/bge-small-zh-v1.5
```

[准备脚本](prepare_bge.py) 校验两个 SHA-256 摘要，将已核对的文件转换为 LocalRanker 接受的文件名，并写入 `benchmarks/.cache/bge/`。该目录不纳入版本控制。正式运行再次校验两个文件和配置，缺少或不匹配时直接报错，不自行切换模型。准备完成后无需联网或提供密钥，计时过程没有模型下载、外部 API 或数据库服务调用。独立命令会更新 [results/retrieval.json](results/retrieval.json) 并在终端打印表格。

## 对照设计

[固定语料](data/retrieval_cases.json) 是合成的工程交接工作负载。按其中标明的源版本，从 25 个模块中选取真实的代码符号、测试名和配置项，配以人工编写的短指引、较长的复核规则和操作说明。每组 12 条，每条仅属于一组。问题集合固定为八条，三档负载采用前三、前五或全部问题，不测跨会话历史，也不代表对 16 个不同问题做了评测。两侧的展示总名额都是八个。八问只走 `discover`，不绕过 `ask` 的四问上限。

两侧共用一个真实模型实例、一份经 `put → prepare → publish` 建立的临时 SQLite 账本、同一批问题和展示名额。用 [Notebook._rank](../src/reporelay/memory/__init__.py) 已有的两条分派路径完成消融。

| 入口 | 每批调用 | 本批内的文档处理 |
| --- | --- | --- |
| 单问 Baseline | 向 Notebook 提供绑定方法 `encoder.__call__`，由 Notebook 分别对各问调用 | 每问重新遍历文档并分批编码 |
| 批量 RepoRelay | 向 Notebook 提供同一个 `encoder` 实例，使用 `rank_many` | 问题分别编码，点积与逐问形状一致，文档编码在问题间复用 |

两侧都只调用一次 `Notebook.discover`，使用相同的候选有效性检查、RRF、分问轮换和交付前复核。没有重复启动 Python、重载模型或重复建账来拉慢基线。当前 [LocalRanker](../src/reporelay/ranking.py) 逐问调用 [BM25](../src/reporelay/memory/ranking.py) 重建词频，批量路径不会共享 BM25 统计量。未启用 pgvector 或 Redis，不代表预存索引和热缓存条件下的加速。只使用双编码器，未启用 Cross-Encoder 精排。

## 读懂输出

- 每档每侧各预热一次，随后配对测量 5 轮，固定种子 20261229 决定各档起始顺序，轮间交替先后。全部使用 `perf_counter_ns`。预热原始时间只用于排障。
- 总耗时从调用 `discover` 前到返回后，包含账本读取、混合检索、组分配和复核。[CPython 局部监测](https://docs.python.org/3/library/sys.monitoring.html) 只观测真实函数的入口与返回，未修改或替代业务函数。编码耗时是 `LocalRanker._encode` 各次耗时之和，包含分词、推理、池化和归一化。两侧都包含监测开销。线程数值 0 表示 ONNX Runtime 自行选取。
- 均值加速比等于逐问均值除以批量均值。平均降幅和 P95 降幅分别用同一统计量计算 `1 - 批量 / 逐问`。P95 采用最近秩法，五轮时就是最大值。冷启动、并发吞吐和可靠的尾延迟仍需另测。机器负载、硬件、推理引擎版本都会影响时间。
- `top_k` 保留逐问前五个事实键的原始顺序，`different_query_indices` 从零计数。精确一致须顺序完全相同，平均重叠只计入两侧交集占 K 的比例。另报推荐组名和版本的排列一致率。完整 `groups` 还包含每个问题的组内命中键，相关差异用 `same_display_including_hits` 单独保留。
- 排名一致不能推导检索准确率。量化模型在不同查询批次中可能改变接近分值的排序，结果文件保留所有差异。重复轮次只描述同一任务的运行波动，不能当作独立检索样本。

新版中查询与点积保持独立，Redis 排名键使用新版本。历史记录使用旧的查询拼批算法，两次实验的时间受系统负载影响。应在同一轮内计算加速比。当前单问与复用路径一致的条件是相同的模型、候选和文档分批，不推断跨硬件或不同索引构建顺序的一致性。

## 为什么要再核对一次问题拼批

正式计时完成后运行 `.venv/bin/python -m benchmarks.retrieval_diagnostic`。该脚本不更新原始计时文件。它读取同一份语料，经账本的 `_published` 取得相同候选与顺序，再交给真实 `LocalRanker._encode`、`_local`、词法 `rank` 和 `rrf`。

逐条编码查询后拼成矩阵与直接批量编码查询，都只遍历一次文档。两组文档向量按字节计算 SHA-256，摘要必须相同。问题矩阵形状相同后，再核对两侧能否复现原始 Top-5 排名。额外计算余弦数值只用于描述差距，名次由业务排序方法产生。输出见 [retrieval_diagnostic.json](results/retrieval_diagnostic.json)。

若组名与版本的展示顺序一致，组内所有命中键的次序仍可能变化。完整响应一致率同时要求 `hits` 内的全部命中键逐个同序，不局限于 Top-5。这个指标对排在尾部的交换也很敏感。
