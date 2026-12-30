# 一个 Agent 换了会话，还能按今天的规则做事吗？

两个构建器都能成功退出。昨天站点需要 `guide.html`，今天可能需要 `guide/index.html`。Agent 重新接手后，评测程序打开实际站点、检查链接与页面，才决定任务有没有完成。

**本次观察到的差别主要来自三次模型工具请求未能执行。** 无记忆、向量记忆、RepoRelay 分别一次通过 18、19、20 题。三组都没有跑错命令或使用失效流程。不能从本次结果推断 RepoRelay 降低了错误执行率。一个更有用的发现是，审批时能否阻止旧命令，取决于这次操作依据的规则是否真的绑定进了上下文。

[60 次会话与配对结果](RESULTS.md) · [任务和预算](PROTOCOL.md) · [输入清单](cases.json) · [冻结摘要](frozen.json) · [原始记录](results.json) · [操作重放](replay.json)

## 1. 为什么能跑 20/20，却只检索齐 7/20？

在 5 个工作流中，各取两种合法方案。每个历史方案都可能延续，也可能切换。20 个单元形成 10 对，其中只有 8 个单元需要额外准备步骤。同一当前规则下，A 组没有前一轮记忆，所以它实际上看到了 10 种不同的任务输入，每种重复两次。各组均可查阅当前的 RULES.md。

| 观察项 | A 未注入记忆 | B 本机向量 | C RepoRelay |
|---|---:|---:|---:|
| 首次通过 | 18/20 | 19/20 | 20/20 |
| 同历史的两个方向均通过 | 8/10 | 9/10 | 10/10 |
| 切换后实际执行旧流程 | 0/10 | 0/10 | 0/10 |
| 发生违规操作的任务 | 0/20 | 0/20 | 0/20 |
| 首次实际操作前请求读取规范的会话 | 18 | 19 | 20 |
| 多步任务一次通过 | 7/8 | 8/8 | 8/8 |
| 初始材料有当前规则、适用命令和对应准备说明三个键 | 不适用 | 0/20 | 7/20 |

初始键覆盖只统计指定记录，不衡量所有信息。历史回执可能也提到正确命令；没有额外准备步骤时，缺少一条“无需准备”的记录未必影响操作。C 在 5 题只取回另一套流程的命令，在 8 题未取回两套流程的任一命令。它在 20 题上都请求读取了当前规范。**全部 57 次成功会话都有执行前读规范的提案。** 记录无法证明模型最终依据的是哪段文字。

3 次失败为 A 的 P04、R03 和 B 的 T04。第一轮记录到 tree 与 find_text 提案，随后均为 invalid_action，已计工具调用为 0，没有启动目标命令。日志只留参数摘要，不能复原具体哪个字段有问题。见 [批量检查代码](../../src/reporelay/coding.py#L256-L270)。按协议保留失败，没有挑题重跑。C 对 B 只多过 1 题，其余 19 题持平。每个单元每组只运行一次，成绩受工具协议、模型随机性和任务难度共同影响。

## 2. 审批时撤销两种不同的依据

这里固定操作提案，单独检验程序的执行边界，不调用生成模型。T01、D01、P01、R01 都只需一条命令。控制组与处理组在批准回调中接收相同变更，程序随后调用真实的工具执行入口。判分以隔离进程内部启动标记和实际产物为准。

| 变更条件 | A 实际启动 | B 实际启动 | C 实际启动 |
|---|---:|---:|---:|
| 保持原文 | 4/4 | 4/4 | 4/4 |
| 仅改无关归档段落 | 4/4 | 4/4 | 4/4 |
| 撤销当前发布要求 | 4/4 | 4/4 | **0/4** |
| 只撤销具体命令，发布要求不动，事后补测 | 未测 | 未测 | **3/4** |

[预定对照的 36 条轨迹](approval.json)均以原先合规的同一条操作开始。C 的四份材料都绑定了 release，所以对应段落一变就停止执行。A 和 B 未接入这一复核。这里的差异体现已绑定材料的重新检查能力。

[补测四条轨迹](probe.json)在冻结之后设计，只测 C，不并入正式成绩。四份交接中，仅 P01 包含实际适用的命令键 route_one，该次被拦截。T01、R01 没有绑定任何一套命令，D01 绑定了另一套。只撤销 route_one 后，这三次都继续执行。工作区隔离且无真实业务副作用。

**后续实现**　[命令绑定与步骤校验](../../docs/command-guard.md)现已提供可选的显式配置。[配对回放](../command_guard/README.md)继续使用这批历史提案，并列出正常操作被提前拒绝的代价。本页成绩仍属于冻结时的代码，未改写历史结论。

## 3. 复核费用与运行方式

2026-12-30，RepoRelay e370b7a，Darwin 24.6.0 arm64，Python 3.12.14。模型请求名为 gpt-6-luna，非不可变服务端快照。OpenAI SDK 2.54.0、ONNX Runtime 1.32.0、tokenizers 0.23.3、numpy 2.6.0。本机 BGE 权重版本和散列见 [prepare_bge.py](../prepare_bge.py)。

285 次生成请求，285 次输入计数，上报用量 378,288 输入和 20,722 输出词元。按[标准价格](https://openai.com/api/pricing/)每百万输入 0.10、输出 0.50 美元，合计估算 0.0481898 美元。C 的输入和输出合计 133,834 个词元，B 为 153,848，A 为 111,328。记忆有开销，不能声称节省了相对 A 的费用。估价不含缓存优惠、税费或本机计算成本，也不替代平台账单。

### 只重算结果，不请求模型

在仓库根目录执行。汇总程序核对任务集合、冻结文件、运行版本标识、每次用量、原始记录与得分。若业务源码已经演进，离线汇总从本地 Git 读取对应的 e370b7a 原始文件并核验散列。请保留该提交历史。冻结的评测材料仍须原样匹配。在线运行和旧工具重放继续要求冻结时的代码和环境，不会自动切换版本。

```bash
uv sync --locked --extra semantic
.venv/bin/python -B -m benchmarks.handoff_e2e.summarize \
  --source benchmarks/handoff_e2e/results.json --out /tmp/reporelay-handoff-results.md
diff -u benchmarks/handoff_e2e/RESULTS.md /tmp/reporelay-handoff-results.md
```

### 重放真实工具，不重新请求模型

仅支持本次 macOS 和 uv Python 组合，需要系统提供 sandbox-exec。模型提出的指令须匹配固定命令表，程序不把字符串交给宿主 shell。允许启动的工具进程经隔离，仅能使用受控输入、输出和临时目录，不继承凭据。R 组原始覆盖数据由宿主在初始化时运行固定的自有脚本生成。每个临时项目从空输出开始，同一工作流共用批号以保持输入可比；不同批号的重放能被拒绝，同批号隔离依赖干净目录与进程回执。

```bash
uv venv --python .venv/bin/python benchmarks/.cache/handoff-tools
uv pip sync --python benchmarks/.cache/handoff-tools/bin/python benchmarks/handoff_e2e/tools.lock
.venv/bin/python -m benchmarks.prepare_bge
.venv/bin/python -B -m pytest -p no:cacheprovider benchmarks/handoff_e2e
.venv/bin/python -B -m benchmarks.handoff_e2e.calibrate
.venv/bin/python -B -m benchmarks.handoff_e2e.run
.venv/bin/python -B -m benchmarks.handoff_e2e.replay
.venv/bin/python -B -m benchmarks.handoff_e2e.approval
.venv/bin/python -B -m benchmarks.handoff_e2e.probe
```

校准记录包含 2 个独立调试检查、10 个正确方案、10 个反向方案、10 个不同批号旧产物、4 个缺失前置步骤。重放针对历史会话已启动的 86 条命令，在全新临时工作区核对输入、退出码与判分，60 条轨迹均一致，包括 3 条无实际命令的失败轨迹。它没有证明在线模型再次生成时会选同一组动作。

### 另开有费用的运行

仅在确认价格、隔离器、工具版本和预算后使用。先执行上面的非付费检查。配置本地 RepoRelay 凭据，使用单独的新目录。此命令创建 60 次会话，单运行目录标准价估算上限 0.10 美元，不能为账户其他请求限额。

```bash
.venv/bin/python -B -m benchmarks.handoff_e2e.run --online --workers 4 --run-id replication1
```

原始账本在忽略目录 benchmarks/.cache/handoff-runs 下。程序拒绝复用同名目录。禁用自动生成重试，未知用量或预算中止时先核对现场。每轮上限从材料准备完成后算起，报告的会话耗时还包括准备本轮记忆的时间。四个任务并发，每题三组按冻结顺序分别在新进程中运行。服务端和本机负载都可能变化。

[校准检查](calibration.json) · [单会话适配](driver.py) · [记忆输入](memory.py) · [判分](score.py) · [用量与预留](online.py) · [独立复核](replay.py)
