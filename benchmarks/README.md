# RepoRelay 可复现评测

**新版同题回归**　[候选和预算策略](decision_v2/README.md) · [按题比较两个 RepoRelay 版本](decision_v2/RESULTS.md)。使用 GPT-6 Luna，核对两版的候选键、修订和工作区输入一致。只对新版生成新回答。

**新交接先导集**　[GPT-6 Luna · 50 题三组实测](pilot50/README.md) · [25 类工作流](pilot50/TASKS.md) · [留出集与逐题结果](pilot50/RESULTS.md)。应完成和应停止分别计分。付费生成独立于默认离线总控。

**命令级复核**　[固定提案实验与多步补测](command_guard/README.md)沿用真实会话的命令，单独改变审批时的依据。分开统计审批前冲突、审批后的阻断和实际启动，全部在本机完成。

[查看实测报告](RESULTS.md) · [预先约定与取舍](PROTOCOL.md) · [环境与文件摘要](results/run.json) · [原始记录](results/)

**端到端交接对照**　[五种工作流与执行边界](handoff_e2e/README.md) · [三组逐题表](handoff_e2e/RESULTS.md) · [重新核验 60 条记录](handoff_e2e/replay.json)。在线会话与下方离线机制基准分开运行，默认总控不会触发付费请求。

想知道哪些记忆该失效，先看实验 1。如果准备优化响应时间，先把实验 2 的耗时和排序变化放在一起读。实验 3 单独检验装配、规则与引用。实验 4 只验证 LongMemEval 接口。实验 5 通过真实临时文件和命令检查验收边界。

## 新增的版本对照

先读[图解与边界](../docs/admission.md)，再看[开发集和留出集](transfer.md)、[审批期间切换来源](handoff-flow.md)。这三项均由总控执行。旧版和完整短语方案的真实回放已固定在 [results/before](results/before/)，不要求使用者切换正在工作的分支。测试题来源、顺序、预算、模型与原始指标保留在 JSON 中。

如需从历史源码独立重建对照，需要完整 Git 历史、已经准备的 BGE 模型及对应版本的依赖。在可信的本地仓库根目录执行以下命令。第一条命令仅将已锁定的两个源版本提取到临时目录，单独加载并运行同一批回放。它会重写历史参考 JSON，之后应重新执行总控。第二条单独测量 42 个固定问题的单问开销，读取固定版本的 Notebook 和同一份本地数据库，计时记录位于 [admission_cost.json](results/admission_cost.json)。这是可选的历史比较，不属于总控。

```sh
uv run --locked --all-extras --with 'tiktoken==0.12.0' python -B -m benchmarks.comparison
uv run --locked --all-extras python -B -m benchmarks.checks.admission_cost
```

## 一条命令

在包含 `pyproject.toml` 的 RepoRelay 根目录运行。要求 CPython 3.12、uv、支持标准 POSIX 文件操作的 macOS 或 Linux，以及本机 `grep`。整套默认流程无需 OpenAI 密钥。

```sh
uv run --locked --all-extras --with 'tiktoken==0.12.0' python -B -m benchmarks.run_all
```

已有锁定依赖、tiktoken 和模型缓存时，可直接 `python -m benchmarks.run_all`。首次运行会获取 Python 依赖、[量化 BGE 权重与分词器](retrieval.md)和 tiktoken 的 o200k_base 词表。若无法访问模型站，请在本机准备对应版本的 `tokenizer.json` 与 `onnx/model_quantized.onnx`，在命令末尾追加 `--bge-source /path/to/bge-small-zh-v1.5`。模型文件按 SHA-256 校验，存于被 Git 忽略的 `benchmarks/.cache/`。tiktoken 使用自身缓存与词表校验。公开 PR 文件以原始字节等价的 UTF-8 JSON 随套件提供，无需下载仓库或执行上游代码。

主命令每次真的重跑 1–3、内置格式自检和执行验收。它会覆盖本地同名 JSON 和汇总报告，请不要同时运行两个进程。要复现附加的四道官方 Oracle 自检，请按下方说明准备数据并给总控增加 `--oracle 文件路径`。该选项仍不发起模型请求。若只想核对已有证据并重建 Markdown，使用以下命令。

```sh
uv run --locked --all-extras --with 'tiktoken==0.12.0' python -B -m benchmarks.run_all --render-only
uv run --locked --all-extras --with 'tiktoken==0.12.0' python -B -m pytest -p no:cacheprovider benchmarks/test_contracts.py
```

总控记录业务源码、固定数据、评测脚本、依赖锁和输出的 SHA-256。运行前后会重新核对输入。单独运行检索脚本会改动计时 JSON，需要再执行总控才能重建同一份报告。只读检查请直接打开 JSON。不同机器的时间与浮点运算可能不同，不能承诺逐字节相同的计时。保留的 [初测](results/preflight/retrieval.json) 与 [首次总控](results/first_run/retrieval.json) 作为波动参照，不参与新一轮估计。

## 对照组如何落到代码

| 范围 | 被测实现 | 如何判断 |
|---|---|---|
| [1 · 来源漂移](pr_drift.md) | [Evidence](../src/reporelay/evidence.py)、[Notebook.get](../src/reporelay/memory/__init__.py) | 每个 PR 只取一个提交与第一父版本。主样本、开发样本、不支持探针、未改字节控制分开 |
| [2 · 多问检索](retrieval.md) | [LocalRanker](../src/reporelay/ranking.py) 与 Notebook.discover | 同一候选、相同 8 个展示名额。逐问和拼批都用本机 BGE；不接入 PG、Redis 或精排。计入账本读取、查找与复核 |
| [3A · 装配](context.md) | [Briefing](../src/reporelay/briefing.py) 的 _body、_choices、_deliver | 只改变共享正文的存放方式，回解核对所有事实和引用，模型输入与最终输出分别计数 |
| [3B · 时效与依赖](lifecycle.py) | Notebook.put、restore、connect、history、list_current、_rank、search、prepare、resolve | 通过注入时间输入精确到期。对照臂只改变候选过滤与交付政策，复用同一真实检索器 |
| [3C · 逐问续接](context.md) | [Sessions](../src/reporelay/project.py)、[Context.build](../src/reporelay/context.py)、Briefing._deliver | 保存首轮并重开账本，检查完整聊天历史、整轮直接引用和指定问题引用。检验引用结构，不测回答语义 |
| [5 · 本机验收](harness.py) | [Assistant._invoke](../src/reporelay/coding.py)、[run_plan](../src/reporelay/dispatch.py)、[verify_edit](../src/reporelay/verification.py) | 指定输入触发真实工具操作。两臂共享同一份真实回执，另外独立读取文件，比较契约与任务目标 |

### 解释数据时的三个限制

1. 3B 的 [50 条轨迹](data/lifecycle.json) 是五个主题各十条边界输入。平面臂从 history 取每个键的最新非删除正文，加时效臂从 list_current 取当前可用条目，二者调用真实混合排序后直接取前 K 个。负例刻意让候选数不超过 K，因此考验的是能否执行约束。正常场景额外加入干扰项，必须区分“明确指定目标后能补齐”与“开放检索能找到整个目标组”。
2. 3C 的引用选择是预先定义的结构输入。调用真实机制，不创建假模型。完整历史与按问焦点的数据结构不同，只比较两者可映射的直接引用。合法引用不保证足以回答问题。
3. [13 条验收轨迹](data/verification_cases.json) 只允许脚本中固定的临时文件编辑和本机命令，数据文件不能指定任意 Shell 内容。没有进行付费推理、模拟回答或运行外部 PR 中的代码。仅报告臂按定义接受正常返回，用于暴露缺失检查的后果。不能把结果写成真实 Agent 的任务成功率。

## 4 · LongMemEval 适配器

[官方仓库与格式](https://github.com/xiaowu0162/LongMemEval) · [官方清洗数据](https://huggingface.co/datasets/xiaowu0162/longmemeval-cleaned) · [官方评测器](https://github.com/xiaowu0162/LongMemEval/blob/main/src/evaluation/evaluate_qa.py)

默认是无模型模式。内置两道格式样例只检查管线，不充当论文题目。下方第一条命令使用内置样例。其余命令额外检查发布的真实数据格式。数据放在忽略目录中。

```sh
uv run --locked python -B -m benchmarks.eval_longmemeval --dry-run --limit 2
mkdir -p benchmarks/.cache
curl -fL 'https://huggingface.co/datasets/xiaowu0162/longmemeval-cleaned/resolve/98d7416c24c778c2fee6e6f3006e7a073259d48f/longmemeval_oracle.json' -o benchmarks/.cache/oracle.json
uv run --locked --all-extras --with 'tiktoken==0.12.0' python -B -m benchmarks.run_all --oracle benchmarks/.cache/oracle.json
```

本次 Oracle 来自该修订的镜像，已与固定 SHA-256 `821a2034d219ab45846873dd14c14f12cfe7776e73527a483f9dac095d38620c` 对照。Oracle 已选出证据会话，不能直接用于衡量全库召回。正式比较建议另下载同版本 `longmemeval_s.json` 到缓存目录。

### 可选付费试跑

仅在明确同意发送公开数据且已在本机设置 `OPENAI_API_KEY` 后执行。每题两个生成请求，示例最多四次，默认每次输出上限 256 词元。参数限制数量，不保证固定美元费用。可用 `--model` 指定支持 Responses API 的已授权模型；请勿把密钥作为参数。单独执行适配器会生成私有的 `results/live_*.json`，该类记录不纳入 Git。

```sh
uv run --locked python -B -m benchmarks.eval_longmemeval --input benchmarks/.cache/longmemeval_s.json --category both --limit 2 --online
```

- `--category knowledge-update` 只选正常更新题。`--category abstention` 按 `question_id` 的 `_abs` 后缀选题，即便原类型也属于更新题，仍只计入拒答。both 交错选取，limit 是总题数。每题使用独立的临时数据库。
- 按日期排列对话，将日期、角色与文字写入两个真实 Notebook。两组都用项目默认的 BM25 与相同的 K 和总正文字数。Flat 直接检索，RepoRelay 额外绑定相邻的助手回复与其前一条用户消息。这个对照只研究依赖补全，不给任何一方提供金标或人为推断的更新关系，不能验证自动事实抽取或自动版本覆盖。
- 实际会话 ID 可能包含答案线索。检索只用中性顺序键，问题类型、答案、证据标志和官方会话 ID 不进入模型上下文。打分时映射回源位置，记录命中标注会话与轮次的分子、分母。拒答题可能有干扰标记，也可能没有标注轮次，这些计数不表示回答正确。
- 在线两组采用相同提示词。local_check 仅做去首尾空格、忽略大小写的精确字符串比较或检查固定拒答词。它不等同于官方评审器。若需正式 QA 分数，需另做官方格式导出与独立判分，并计入判分成本。
