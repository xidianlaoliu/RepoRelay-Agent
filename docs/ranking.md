# 本地语义排序与 RRF

如果交接笔记写着“合并前跑全量”，检索问题却是“提交 PR 需要哪些检查”，仅靠字面命中可能找不到。语义模型可以把近义表达排到前面。精确文件名和错误码仍适合词法检索。这里把两份名次合成一份，最后由 Notebook 检查依赖、互斥关系与交付预算。

本页介绍本机双编码器原理。使用 PostgreSQL、Redis 或 Cross-Encoder，请从[检索与存储速读](retrieval-quickstart.md)开始。

## 打开方式

默认无需模型。在本机双编码器路径创建 LocalRanker 时才加载可选的 numpy、tokenizers 和 onnxruntime。以下为 Python 入口，模型目录由操作者准备，程序不会下载文件或调用在线服务。

```python
from pathlib import Path
from reporelay.ranking import LocalRanker

ranker = LocalRanker(Path("/absolute/path/to/trusted-model"))
docs = {"ci": "ci\n合并前跑全量", "local": "local\n本地允许只跑单测"}
print(ranker("提交 PR 需要哪些检查", docs))
print(ranker.rank_many(["合并前", "本地测试"], docs))
```

也可以将实例传给 `Notebook(..., ranker=ranker)`。只传已通过权限、时效和证据检查的候选。默认的本机排序器不读取数据库。异步调用方应把整个同步检索放在线程里，复用实例。取消等待并不会立即停止原生 CPU 推理。

模型目录需要这几项内容。

- `tokenizer.json` 必须与权重匹配，含所需的特殊词元处理。右侧补齐优先读取 padding 配置，其次查找 `<pad>`、`[PAD]`，最后使用 ID 0。
- `model.onnx` 使用动态批量和序列长度，输入为 int64 或 int32 的 input_ids、attention_mask 和可选的 token_type_ids。需要三维逐词元向量输出，优先取 last_hidden_state，否则取唯一三维输出。请确认输出确实是隐状态，分类 logits 不适用。若权重有外部数据文件，保留相对路径。只使用可信、已校验的模型目录。
- 可选 `ranking.json` 的默认配置如下。

```json
{
  "query_prefix": "query: ",
  "passage_prefix": "passage: ",
  "max_tokens": 512,
  "pooling": "mean",
  "batch_size": 8
}
```

前缀和特殊词元计入上限。max_tokens 允许 8 到 512，不能超过实际模型容量。batch_size 允许 1 到 32。pooling 还可选 cls，使用首位置向量。配置错误或模型不兼容时应修复配置或显式改回词法检索，不要把失败当作零命中。

## 为什么这样选

- [Hugging Face Tokenizers](https://github.com/huggingface/tokenizers) 可直接读本地分词器文件，按词元截断。发生截断时发出 RuntimeWarning，包含本批受影响条数和长度上限，不含原文。Python 可能合并重复警告。词法分支仍读完整文本。
- [ONNX Runtime](https://github.com/microsoft/onnxruntime) 通过 CPUExecutionProvider 在本地执行编码器。默认前缀、掩码均值池化和归一化参考 [multilingual-e5-small 模型卡](https://huggingface.co/intfloat/multilingual-e5-small)。其他模型必须核对自己的训练约定。本次英文模型的真实验证和具体参数见[实测记录](evaluation.md)。
- 归一化后点积等于余弦相似度。词法分支复用 `memory.ranking.rank` 的 BM25 和子串加分。参考 [RRF 论文](https://doi.org/10.1145/1571941.1572114)，每份榜单从第 1 名算起，贡献 1 / (60 + 名次)，不存在则贡献 0。总分相同按 key 排序。Java 中可用 Map.merge 累加名次分，再用 Comparator 排序。

例如两榜分别为 A、B 和 C、B。B 得到 2/62，高于 A 或 C 的 1/61。代价是原始分差消失。小候选集里双榜命中很容易压过单榜命中。语义分支给全部候选排名，即使问题无关也可能返回结果。权限检查必须先做，不能据此自动认定答案成立。

## 动手验证

运行 `.venv/bin/pytest tests/test_ranking.py -v`。测试自制了一张只执行 Gather 的 ONNX 查表图，car 和 auto 共用向量，train 与它们垂直，补齐向量刻意设得很大。若移除掩码或归一化，会看到哪一项测试失败？把测试里的上限改为 9，观察最后一个词能否改变向量。缺可选依赖时推理用例会跳过。

多问会去重并逐问编码查询，按单问形状计算点积。每批文档只编码一次，逐问重新计算词法名次。设不同问题数为 Q，文档数 N，维数 D。相似度计算约需 O(QND)，排名分数占 O(QN)，默认本机模式不跨调用缓存向量。切批限制推理张量大小，无法避免超长文本的全部分词成本。

真实选型还需在相同候选与预算下比较词法、纯向量、融合三组，按错误码、近义表达、过期事实和无答案问题分组，记录 Recall@k、首个正确结果名次、无关返回率、延迟和峰值内存。若事实撤销后仍被向量缓存召回，怎样区分权限过滤、索引更新和排序三层的责任？
