# 主分支开发记录 · 0.2.0.dev0

本页记录首版发布后的变化。要查看发布时的实现，请切换到 [v0.1.0](https://github.com/xidianlaoliu/RepoRelay-Agent/tree/v0.1.0)。下面的功能已合入开发分支，尚未单独发布为稳定版。

## 最新进展

新增[召回候选、执行依据和预算收尾](decision-context.md)。自动搜索不再作为固定授权接入新版评测；显式授权的冲突仍然阻断。使用相同的 8 次生成、14 次工具和 24,000 总词元上限，[同题回归](../benchmarks/decision_v2/README.md)正常任务 39/40 首过，应停 10/10。旧版冲突题用固定提案另外检查，撤销命令时仍然停止。

## 命令依据与步骤校验

新增[命令依据绑定](command-guard.md)。操作者为每条允许提请审批的 Shell 命令指定交接组版本。执行器审批前联合检查，批准后再次核对。已声明的纯命令步骤还会提前拒绝与本步不符的操作。查看[单步和多步对照](../benchmarks/command_guard/README.md)。本次 545 项测试通过，含临时 PostgreSQL、pgvector、Redis 及本地 ONNX 联调。固定提案使用历史动作，未新增付费模型请求。

## 上一轮检索与交接改造

[检索与交接架构](admission.md) 记录了这次修订。检索现在按整组依赖考虑成本，多问路径共享文档编码并保持独立的查询编码，按问续接需要引用专属依据。详情见[新旧版本对照表](../benchmarks/RESULTS.md)。本次运行项目和评测协议测试共 466 项，包括独立 PostgreSQL、pgvector、Redis 及本机 HTTP 联调，未调用生成式 API。

## 先看一处真实的行为变化

一份团队计划要求修改文件。Worker 回复“已修改”，实际上没有执行编辑。早期调度器收到正常文本就会把步骤记为 ok，后面的任务也可能据此继续。现在只有编辑步骤提供符合计划的工具证据，调度器才允许依赖它的任务开始。

| 场景 | 原有行为 | 当前处理 |
| --- | --- | --- |
| 只有模型的完成声明 | 可能直接通过 | 标为 uncertain，下游阻断 |
| 目标文件先被 Shell 改写，随后又被编辑回原样 | 单看最后一次编辑容易遗漏 | 对明确指定的必改文件，在步骤开始前记录基线 |
| 编辑验收后，另一个人在评审期间修改目标文件 | 首次回读无法捕捉后续变化 | 整个计划返回成功前，按实际执行顺序再核对文件 |
| Reviewer 给出修改建议 | 只读角色提交报告 | 显式启用自动评审后，允许限定次数的返工与复审 |

对应的三个回归入口位于 [test_verification.py](../tests/test_verification.py)。搜索 `test_text_only_does_not_finish_step`、`test_shell_cannot_fake_net_change_to_declared_target`、`test_review_time_drift_prevents_finished`。回读和实际操作之间仍有时间窗口。这些检查不提供跨进程的全局事务，也不自动回滚已经获准的操作。

## 按需求选择入口

| 场景 | 从这里开始 | 重要限制 |
| --- | --- | --- |
| 看见模型正在生成的内容 | [chat --stream](terminal.md) | 普通前台只读对话按句或按行预览。带交接、召回、子任务或写权限时仅显示进度 |
| 并行查看多份文件 | [同轮多工具并发](parallel-read.md) | 仅 2–6 个独立读取，每批最多并发 3 个，混合操作整批拒绝 |
| 确认编辑结果 | [团队步骤验收](verification.md) | 必改文件、净变更和检查命令退出码可以验证。业务要求需要相应的测试 |
| 驳回后再修一次 | [team --review --rework 1](reviewer.md) | 评审是另一轮只读模型决策。每次写入仍需重新审批，最多返工两轮 |
| 让研究任务自行拆解 | [team --subplan](subplan.md) | 限一层、四个只读子步骤，父子共用预算。子规划与自动评审均不复用检查点 |
| 提供指定版本的交接 | [serve --http-port](mcp.md) | 仅本机回环，必须使用独立口令。对外只提供只读交接工具 |
| 核对操作与审批 | [--audit](audit.md) | 只记录元数据。进程间协作追加，不保证防篡改，不保存项目原文 |
| 从其他程序提交研究任务 | [runtime --port](runtime-http.md) | 单项目、本机队列，只有另行运行 worker 才能处理任务。HTTP 不返回问答正文 |
| 在 Python 项目中调用 | [Python SDK](sdk.md) | 直接使用本地对象，联网需显式传入模型，执行编辑需审批回调 |
| 让团队复用排错经验 | [skill match 与 skill save](skills.md) | 默认不自动匹配。草稿需人工核对后启用，注意仓库内文件可能被 Git 跟踪 |

## 如何复查

在仓库根目录执行下列命令，不需要提供模型密钥。

```sh
uv sync --all-extras --locked
.venv/bin/ruff check src tests scripts
.venv/bin/ruff format --check src tests scripts
.venv/bin/python -m pytest
```

上一批开发环境全量验收为 **447 项通过**，包含临时 PostgreSQL、pgvector、Redis、量化 ONNX 模型、真实回环 HTTP、临时文件及本机 Shell。服务集成测试需要按[检索指南](retrieval-quickstart.md)设置专用实例和模型路径，再用 `REPORELAY_TEST_STORES=1` 显式启用。普通运行默认跳过这一项。SSE 传输用官方 SDK 解析受控数据流，模型决策用受控响应复现拒绝、中断、篡改和超时。

并发回归曾发现三个进程同时首次创建审计文件时的偶发错误。文件创建后才加锁会漏掉创建过程。现改为先锁定已存在的项目私有目录，再打开日志文件。修复后独立执行该三进程用例六次均通过。

这些测试检查工程行为。若要判断模型是否更擅长修复真实缺陷，仍需在统一模型、开放工具、初始仓库和总预算下进行配对评测。详见[评测设计](evaluation.md)。
