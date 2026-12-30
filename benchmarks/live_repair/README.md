# 四道真实任务能回答什么？

[本次实测表](REPORT.md) · [逐题选择](cases.json) · [汇总指标与原始记录摘要](summary.json)

从 SWE-bench Verified 中选择能离线复现的四个单文件 Python 缺陷。评测对象为 RepoRelay-Agent e370b7a，Python 3.12.14，OpenAI SDK 2.54.0，模型 gpt-6-luna。每题每种配置运行一次，顺序轮换。原始文件和回归测试由独立评测程序管理。没有把参考修复、测试补丁或独立测试结果发给模型。

## 怎么比较

每个工作区仅包含问题对应的一个待改文件和一份基于原始文件提取的 HANDOFF.md。模型收到原始问题、目标文件名和相同约束。目标文件是预先定位的，任务不考查跨仓库定位。通过命令行授权策略，只在一次性的临时目录里批准针对指定文件的 replace 请求。工具请求仍走 RepoRelay 的参数校验、审批和文件版本检查。禁止模型执行 Shell、写测试、新建文件或安装软件。

| 路径 | Agent 接口 | 交接与验收 |
| --- | --- | --- |
| 基础 | Assistant.chat，edit 角色 | 可自行读同一份索引。结束后在评测端记录 verify_edit 的判断 |
| 交接 | team，单个 edit 步骤 | 通过真实账本、BM25、BGE、RRF 查符号，附来源修订作为必需前提，固定完整交接组。提交前验证净改动和摘要 |
| 评审 | 同上，review=True、rework=1 | 最多允许一轮返工，评审与执行共享调用和词元预算 |

两组交接使用问题标题检索，至多四条记忆、1,250 字符。局部指纹绑定基线符号索引，未绑定正在编辑的源码，避免一次正常修改让自己的上下文立即失效。每个符号只含名称、原始行号和至多 160 字符文档说明。索引从同一份源码生成，没有额外的专家经验。实验不能检验跨会话学习、审批期间来源变化或整个代码库搜索。

每次最多 8 个生成请求、14 个工具调用、34,000 输入与输出合计词元，每次输出最多 1,200。单次请求 75 秒，每次试验的 Agent 时限 330 秒。没有额外给评审留一份预算。模型返回的每个文本不等于完成承诺，报告分别核对运行状态、文件变化、目标用例和回归用例。A 与 B 同时改变了材料装配和验收路径，不能将差值归因于某个单一模块。

## 如何判分

在[固定的数据修订](https://huggingface.co/datasets/princeton-nlp/SWE-bench_Verified/tree/c104f840cc67f8b6eec6f759ebc8b2693d585d4a)上读取 problem_statement、base_commit、test_patch 和测试节点，核对摘要。每个项目下载对应 GitHub 提交，应用官方 test_patch，先确认一条 FAIL_TO_PASS 失败、三条选定的 PASS_TO_PASS 正常。每个试验结束后只把候选文件送入另一个干净源码目录进行相同测试。即使调度器拒绝交付，也保留独立测试结果。所有题目和失败都进入分母。

本地判分使用 macOS 的 sandbox-exec、Apple Command Line Tools Python 3.9.6 和独立的测试依赖。测试进程清空父环境，外网、进程派生和工作区写入受限，仅检查指定项目。旧 pytest 仓库缺少构建生成的 _version.py，使用 pytest 7.2.0 发行包的该文件补齐。判分是同一批官方测试节点的原生运行，未使用官方 Docker 环境或完整 PASS_TO_PASS 列表。候选代码与 pytest 在同一子进程运行，不能视作抵御恶意候选的通用安全边界。

实跑后重新从头解压并应用保存的补丁，复核全部测试节点。复核额外校验目标模块来源并限制测试输出，复跑前后逐项一致。为防重复扣费，在线入口后来增加同目录互斥和拒绝自动续跑；统一将验收成功计入最终交付判定。本次 12 条记录的交付判定均未改变。

## 两个应该讲清的失败

- **pytest 10051**。基础组只修改当前阶段的 clear，目标测试及三条回归通过。交接组两次编辑后文件恢复原样，后续触发 repeat_effect。评审组改动了所有阶段共用的 reset，独立测试发现读取 setup 日志却拿到了 call 阶段记录，且评审耗尽调用次数，没有形成结论。
- **pytest 10356**。交接组确实改了文件并通过变更验收，官方测试仍拿到生成器，无法与预期标记列表相等。基础和评审配置均有一次生成到达 1,200 输出词元，返回未完成，程序没有执行残缺动作。不能把两次截断都归为推理能力问题。

本次没有触发自动返工。要研究返工能否救回失败，下一轮可以事先固定同一份失败补丁，分别给评审和常规复查分配等量额外预算，并只提供独立于隐藏测试的公开检查反馈。

## 零费用复查本地结果

以下命令仅适用于持有原始运行目录的本机。公开仓库提供四题的逐项结果和摘要，未附私人补丁、运行缓存以及 benchmarks/results 下的 live_repair.json 和 live_repair_replay.json。第一行汇总已有记录，第二行在本机隔离环境中重跑官方节点。两行均不调用模型。

```sh
.venv/bin/python -B -m benchmarks.live_repair.summarize
.venv/bin/python -B -m benchmarks.live_repair.replay
```

## 另开一轮的条件

仅支持上述 macOS 和 Python 组合。需要完整依赖、模型和通过散列检查的公共输入。新目录需保持私有，不能复用之前的费用账本。下面几步不发起生成请求，首次安装和获取公共资产需要网络。

```sh
uv sync --locked --all-extras
.venv/bin/python -m benchmarks.prepare_bge
trial="$(mktemp -d)"
uv venv --python /usr/bin/python3 "$trial/py39"
uv pip install --only-binary :all: --python "$trial/py39/bin/python" -r benchmarks/live_repair/judge-requirements.txt
uv run --no-sync --with pyarrow python -m benchmarks.live_repair.fixture --root "$trial"
.venv/bin/python -m benchmarks.live_repair.run --root "$trial"
```

另行确认预算与价格后才使用付费选项 `--online`。按授权的本机私有配置或 OPENAI_API_KEY 读取凭据，使用官方地址和 SDK，禁用 SDK 自动重试。请求前做输入计数，以较高的短上下文缓存写入价格和输出上限预留，生成后按用量结算保守预算。约束只作用于一个运行目录，不能限制其他进程或其他目录的账户总消费。一次生成缺少用量就停止。线上模型输出不可保证完全重复。

在线试验目录会留下 result.json、charges.json、trials.json 和 private-patches。请勿将完整试验目录公开。当前课程中的数字仅用于解释这次小样本回放。
