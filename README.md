# RepoRelay

**面向研发交接的本地 Coding Agent · Python 3.12+**

你让 Agent 修改构建脚本，它生成了补丁，停在终端等你确认。审批期间，同事更新了测试规范，要求测试命令增加网络限制。此时你点了同意，旧补丁还该写入仓库吗？

RepoRelay 在模型推理前后、人工同意修改后，都会重新核查已绑定的交接依据。发现依据变了，就在写入前停下来，等你重新评估并确认新版本。

[快速上手](#快速上手) · [交接工作流](docs/commands.md) · [上下文设计](docs/agent-context.md) · [检索与存储](docs/retrieval-quickstart.md) · [评测说明](docs/evaluation.md) · [路线图](#未来路线图)

## 快速上手

安装 Python 3.12+ 和 [uv](https://docs.astral.sh/uv/)，在仓库根目录依次运行以下命令。演示使用临时账本，无需 API 密钥。

```bash
uv sync
uv run reporelay demo --handoff
```

演示中，测试命令会带上网络限制。修改无关段落不会让交接失效，修改规则原文则会阻断交付。重新确认后，交接版本推进至 `build@2`。

如需在线对话，在交互终端中设置密钥。第一条命令会隐藏输入。在线对话调用 OpenAI API，按接口用量计费。

```bash
uv run reporelay auth set
uv run reporelay chat --stream
```

普通只读对话支持[终端流式预览](docs/terminal.md)。执行写操作或使用交接记忆时，终端只显示生成进度，完整核查后再交付正文。

## 从交接到执行

![RepoRelay 系统架构，分为记忆管理、上下文装配与执行控制三个模块](docs/images/architecture.png)

[查看任务执行流程](docs/agent-context.md) · [打开矢量架构图](docs/images/architecture.svg)

| 你想做什么 | RepoRelay 如何处理 |
| --- | --- |
| 找到测试命令和运行前提 | `brief` 检索项目记忆，沿已登记的依赖补齐必要条件 |
| 把规则交给下一位开发者 | `compose` 发布交接组，`handoff` 核对指定版本，`ask` 按需读组并选择引用 |
| 带着同一份约束分工 | `plan`、`team` 和单次 `chat` 可用 `--group` 指定交接版本。团队按 DAG 并行处理只读任务，编辑任务独占执行 |

运行时支持[同轮只读工具并发](docs/parallel-read.md)、共享预算、工具大结果分页与[stdio 与本机 Streamable HTTP MCP](docs/mcp.md)。

### 如何确认编辑真的发生了

`team --run` 的编辑步骤会核对本机工具回执，回读实际改动的文件。可以在计划中指定必改文件和最后应通过的检查命令。仅收到“已经改好”的回复时，这一步会标为 `uncertain` 并阻断依赖任务。[查看验收条件与示例计划](docs/verification.md)

需要再核对任务目标时，使用 [`team --review`](docs/reviewer.md) 让只读评审检查结果。加上 `--rework 1` 可在驳回后返工一次。复杂的研究步骤可用 [`--subplan`](docs/subplan.md) 拆分为一层只读子计划。两项能力都按需启用，会增加模型调用。

## 项目技能

[技能指南](docs/skills.md)介绍了如何用 `skill match` 预览匹配、用 `chat --auto-skill` 按需加载项目技能。一次已完成的会话问答可以经人工确认存为草稿，草稿默认不参与自动匹配。

## Python SDK 和本机任务接口

[Python SDK](docs/sdk.md) 可以直接在应用中调用本地检索、交接、问答和团队执行。未提供模型时，SDK 不会自行构造在线客户端。

[Runtime HTTP API](docs/runtime-http.md) 允许同一台机器上的应用提交、查询和取消研究任务。服务只返回任务状态，不回传问题和答案正文。启动服务不会启动模型，执行任务需另行运行 `jobs work`。

## 设计取舍

版本与依赖关系保存在本地 SQLite 中。来源可以绑定到 Markdown 区块、TOML 字段或 Python 符号，减少无关文本变动引起的误判。

检索默认使用本地 BM25。需要语义检索时，可选用 pgvector 计算向量距离，通过 RRF 融合名次，再用 Cross-Encoder 精排。Redis 仅缓存排名，交付前仍由本地账本复核。

## 安全边界

使用全局选项 [`--audit`](docs/audit.md) 在项目私有目录记录调用、审批和执行结果。日志保留受控的元数据，不保存问题、答案、命令和工具参数。

当前版本需要手动登记依赖和来源。Shell 工具具备本机用户权限，执行外部命令前请审慎确认。交接核查可以拦截依据已失效的操作，无法保证模型输出正确。任务返回成功后仍需检查实际文件和测试结果。

## 未来路线图

当前主分支已接入首轮规划的功能，详见[功能清单与验证边界](docs/progress.md)。首版标签 v0.1.0 保留发布时的功能集。

- 让子计划和自动评审在安全复核后也能复用检查点。
- 区分修改代码后重新运行测试与重复执行同一副作用。
- 在公开代码任务上对照直接执行与增加验收、评审后的效果及成本。
