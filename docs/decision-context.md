# 搜到的规则与获准执行的操作，分别由谁决定？

## 一个真实失败

订单库归档任务 d01x 要求保留原表。模型从仓库读出了正确命令 `python archive_orders.py in-place`，但检索靠前的是另一套分表方案。原实验把自动检索结果发布并当作操作者指定的交接组，同时又为命令加载了保留原表的规则。两组互斥，于是执行器拒绝了正确操作。

原先的交接组联合校验符合契约。问题出在调用方把一份搜索结果当成了已经确认的决定。普通 CLI 早已有 `--recall`，原实验 C 组走的是 [自动发布并固定检索组](../benchmarks/pilot50/session.py)。新版保留正式组的原有语义，增加可控的候选请求，并修正评测入口。

[查看四个原始冲突](../benchmarks/pilot50/conflicts.json) · [新版回归](../benchmarks/decision_v2/README.md)

## 先看社区在解决什么

检索范围为 2026-09-30 至 2026-12-30，核对 GitHub 公开提交、相关源码段和测试变更。下面按问题排列。文档类证据只说明公开接口约定。项目间仅借鉴所列做法，没有引入第三方 Agent 运行时。

| 日期和出处 | 实际做法 | RepoRelay 的选择与边界 |
|---|---|---|
| 12-02 [OpenClaw · 召回来源](https://github.com/openclaw/openclaw/blob/763bc60e59d05786b214efe03c6b10e30a05c042/extensions/memory-core/src/tools.ts#L519-L529) | 根据被召回内容的已有来源分类标记结果，避免不受信任的内容通过召回变成可信内容 | 在数据通道中明确标记 candidates。检索排序不授予权限。此处没有实现 OpenClaw 的跨轮来源传播系统 |
| 12-10 [LangChain · 工具发现与分派](https://github.com/langchain-ai/langchain/blob/2aac49c07c4a05fb2ecd33d764f3c545866ba1ac/libs/langchain_v1/langchain/agents/middleware/tool_search.py#L519-L534) | 工具可能来自检索以外的途径，执行时再检查工具目录及参数 | 命令即使来自直接读文件，也由宿主用完整命令查对应的授权和证据。与能否在前几条搜索结果中找到它分开判断 |
| 12-27 [Codex TypeScript SDK · queueContext 文档修订](https://github.com/openai/codex/commit/769bfab8bb1ea419cb7e80d91fe0214018509580) | 排队文本会和用户问题获得相同的指令地位，文档建议把不可信资料作为工具结果传递 | 检索结果放进现有的受标注数据区，不拼成用户命令。边界仍由本机检查执行，不能只依赖提示词 |
| 12-08 [Mem0 平台搜索文档](https://github.com/mem0ai/mem0/blob/50d6f4435b39a94fcc410fc25b45e237849d3bc5/docs/api-reference/memory/search-memories.mdx#L12-L35) | 搜索默认隐藏已被更正的旧记录，历史查询保留可追溯性 | 继续使用现有时效与修订检查。两条均有效的候选互斥时，单靠最新版本无法选出当前适用流程 |
| 10-07 [OpenViking · 候选配额](https://github.com/volcengine/OpenViking/blob/0d29cb4770cc2144f41a7549036df2ded2b9e725/openviking/retrieve/context_assembler/gather.py#L441-L492) | 按类别限制和回填候选名额 | 预算属于选材层。现有证据未表明分桶能解决错误绑定，暂不引入多套配额 |
| 12-11 [OpenCode · 最后一步提示](https://github.com/anomalyco/opencode/blob/dc5307426a86a0949beb8d55f6e8d5a5b9ebf59e/packages/core/src/session/runner/llm.ts#L42-L54) 与 [运行时检查](https://github.com/anomalyco/opencode/blob/dc5307426a86a0949beb8d55f6e8d5a5b9ebf59e/packages/core/src/session/runner/step.ts#L125-L140) | 最后一轮要求报告已完成和剩余工作，执行器拦住普通工具，允许特殊结束工具 | RepoRelay 没有专用结束工具，进入收尾后隐藏全部工具，并在程序中再次拒绝工具动作。没有照搬其缓存策略 |
| 12-23 [Pydantic AI · 共享预算](https://github.com/pydantic/pydantic-ai/commit/926bd7aa14d0ca397170186feddea947d40d26e1) | 父任务的请求和工具上限涵盖子任务，批次超限不部分执行 | 复用 Run 的硬上限和整批校验。在已操作且余量较小时先关并行读取，避免一批读请求挤掉答复 |
| 12-30 [OpenAI Agents SDK · 恢复审批](https://github.com/openai/openai-agents-python/blob/8d6b3618f1620d71b77ff612833da445468f124d/src/agents/run_state.py#L5826-L5845) | 恢复未完成审批时找不到原服务就停止，已完成调用单独处理 | 复核失败不改用另一组授权，不自动重放执行过的命令。此次未新增断点恢复能力 |

没有找到一份同时处理本项目版本账本、互斥关系、工具批准和结果验收的实现。以下分工是基于上述源码和本项目反例做出的设计选择。

## 现在的执行路径

```mermaid
flowchart TD
    U["任务与应用配置"] --> A{"资料的来源"}
    A -->|自动召回| C["候选材料 · 供模型参考"]
    A -->|操作者指定| H["显式交接组 · 保留原版本"]
    C --> M["模型读取材料和当前文件"]
    H --> M
    M --> O["提出一条具体命令"]
    O --> G["宿主匹配命令组与已指定的硬约束"]
    H -. "仅在显式指定组的模式" .-> G
    G -->|未登记、互斥或失效| X["停止并要求核对"]
    G -->|有效| P["人工批准后复查"]
    P -->|依据变化| X
    P -->|通过| E["执行，保存回执"]
    E --> R{"是否还需要工具？"}
    R -->|还有必要步骤且有预算| M
    R -->|材料足够或进入最后答复| F["给出结果及未完成部分"]
    F --> V["另由宿主检查实际产物"]
```

| 来源 | 作用 | 变化后的处理 |
|---|---|---|
| 自动召回 | 提供事实键、修订、有效期与正文，放在 candidates 中。不会自动成为命令组 | 尚未接受任何工具提案的干净回合允许丢弃过时回答并重搜一次。再次变化、工具已使用或审批时变化则停止 |
| 显式 `--group` | 必须满足的交接版本，仍和自动召回互斥 | 失效或与命令组互斥时拒绝，不静默删除 |
| `--shell-rule` | 宿主登记的具体命令对应的版本组及其依赖 | 未登记则阻止，批准后再复核。启用时仍须逐次人工批准 |
| 工具回执 | 记录执行过什么以及结果 | 不能替代业务验收。模型说“成功”不会使失败的文件检查变成通过 |

`--recall` 不允许绕开时间和来源检查。它只改变候选能否对另一条已获授权命令行使否决权。若同时登记了两条仍有效但业务上只允许使用一条的命令，操作者仍须选择本轮许可范围。只开启召回也不会自动得到命令级复核。

### 怎么接入

在已有授权与审批逻辑的应用中使用 [SDK](sdk.md)。`document` 是已检查的计划，`approve` 逐次核对请求，`runner@3` 是此前已发布的规则组。两种输入方式选其一。

```python
from reporelay.sdk import Recall

# 自动选材。query 由宿主传入，适合把用户问题和工具说明分开。
results = await relay.execute(
    document,
    approve=approve,
    recall=Recall(query="本轮发布前的检查", limit=4, budget=1250),
    shell_rules={"python -m pytest -q": ("runner", 3)},
)

# 已经有操作者明确选定的约束时，用 groups 代替 recall。
# groups={"release": 2} 与 runner@3 会共同校验。
```

现有终端入口可使用 `reporelay chat '运行本轮检查' --write --recall --shell-rule runner@3 'python -m pytest -q'`。这是会调用模型的示例。SDK 只读 chat 同样接受 Recall。只有确定采用某个组的版本时才传 groups。命令表不应该由模型、原始日志或搜索结果自动填写。

### 预算不足时怎样结束

1. 出现成功的写入、Shell 或外部工具回执后，在后续请求中给出剩余工具和生成次数，要求只补必要验证。工具不足一整批时关闭新的并行读取。
2. 工具数用尽，或已有成功操作且仅剩最后一次生成时，进入无工具答复。模型必须说明已观察到的结果和未完成事项。即使客户端违规返回工具动作，也会在本机拒绝。
3. 保留硬上限。没有可用词元、时间或生成次数时仍会停止。一次自动重搜也占用请求额度。任务没有完成时，不把答复视为成功。

[候选请求与重新检查](../src/reporelay/coding.py#L103-L120) · [决策循环](../src/reporelay/coding.py#L215-L286) · [命令证据](../src/reporelay/materials.py#L81-L95) · [决策回归测试](../tests/test_decision_context.py)

**下一步的决策门槛**　这一轮没有增加上限。若新任务确实因为可用动作不足而无法完成，在独立工作流上配对测试多一次生成和少量验证工具，比较正常交付、额外成本、延迟和误执行。不能为了修复一次预算耗尽而放开任意工具，或把自动批准当作缩短流程的方式。
