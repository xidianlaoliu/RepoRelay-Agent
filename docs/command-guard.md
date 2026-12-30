# 模型读过的命令，审批后还能执行吗？

开发者要发布文档，模型搜到发布规范，又从文件里读出构建命令。等待批准时，别人撤销了命令所在的段落。原交接组若只含发布规范，就算复核十次，仍可能看不到这次撤销。

现在，操作者可以在任务开始时把**一条完整命令绑定到一个已发布的交接组版本**。执行器接到命令提案后，才取出它对应的依据，与原来明确固定的交接组一并核验。模型无权登记或更改映射。

[回放报告](../benchmarks/command_guard/RESULTS.md) · [多步对照](../benchmarks/command_guard/README.md) · [入口测试](../tests/test_shell_rules.py)

## 哪个阶段做什么

```mermaid
flowchart TD
    A["模型提出 Shell 操作"] --> B{"纯命令步骤与计划一致？"}
    B -->|不一致| X["停止，未提交审批"]
    B -->|一致或普通聊天| C{"启用命令绑定？"}
    C -->|未启用| D["保留原来的逐次审批与既有复核"]
    C -->|启用| E{"命令原文精确命中登记表？"}
    E -->|否| X
    E -->|是| F["联合解析原固定组和本条命令组"]
    F -->|失效、互斥或超预算| X
    F -->|通过| G["显示完整命令和组版本，请求人工批准"]
    G -->|否| Y["取消操作"]
    G -->|是| H["重新读取组、依赖、有效期及已绑定来源"]
    H -->|变化| Z["终止，不启动该命令"]
    H -->|仍然符合| I["启动命令，记录真实退出码"]
    I --> J["团队按步骤验收，通过后才能启动依赖步骤"]
```

代码路径为 [CLI](../src/reporelay/cli.py) 或 [SDK.execute](../src/reporelay/sdk.py) → [Assistant._invoke](../src/reporelay/coding.py) → [bind_shell 与 PinnedContext.check](../src/reporelay/materials.py) → [Notebook._resolve](../src/reporelay/memory/__init__.py)。等人批准、等模型、执行命令期间没有持续占用账本写事务。

| 方案 | 能解决的问题 | 剩余代价 |
|---|---|---|
| 只固定最初检索到的组 | 复核选中的依据 | 运行时新读到的命令可能在组外 |
| 给每个读取过的文件做整文件校验 | 能看到文件字节变化 | 无关改动也会中断，不能表达哪个命令需要哪些前提 |
| 按命令再绑定一个已发布版本 | 只取本次登记的命令依据，复用已有依赖和互斥检查 | 要维护可信映射，冲突需重新确认，增加审批前后的本地读取 |
| 纯命令计划加步骤前检查 | 已指定的命令和顺序可以在执行前校验 | 顺序必须由审核过的计划声明。实际数据库内容仍需独立验证 |

没有新增数据库表、后台服务或模型请求。借鉴了 [OpenAI Agents SDK 的本地工具审批](https://github.com/openai/openai-agents-python/blob/main/docs/tools.md#L240-L260) 将决策交给宿主的分工。这里额外检查 RepoRelay 的交接与来源版本。已有的逐次批准仍然保留，没有接入另一个 Agent 框架。

## 五分钟复现，不调用模型

在仓库根目录启动临时练习。以下示例在同一终端逐段执行，避免在已有项目上覆盖文档。

```sh
demo=$(mktemp -d)
mkdir "$demo/repo"
cat > "$demo/repo/RULES.md" <<'RULES'
# 本轮条件

仅允许本地检查。

# 检查命令

printf checked

# 归档

旧记录。
RULES
run_guard_demo() {
  .venv/bin/reporelay --root "$demo/repo" --state "$demo/state" "$@"
}
read_guard_token() {
  .venv/bin/python -c 'import json,sys; print(json.load(sys.stdin)["token"])'
}
run_guard_demo section RULES.md 本轮条件 > "$demo/env.json"
run_guard_demo section RULES.md 检查命令 > "$demo/rule.json"
cat "$demo/env.json" "$demo/rule.json"
```

核对预览与规则原文后，分别绑定两个标题。再把条件登记为命令的前提。

```sh
condition=$(read_guard_token < "$demo/env.json")
command_ref=$(read_guard_token < "$demo/rule.json")
run_guard_demo remember env '仅允许本地检查。' --file RULES.md --heading 本轮条件 --token "$condition" --expect 0
run_guard_demo remember rule 'printf checked' --file RULES.md --heading 检查命令 --token "$command_ref" --expect 0
run_guard_demo link rule env --kind requires --expect 0
run_guard_demo compose runner rule --expect 0 > "$demo/group.json"
cat "$demo/group.json"
```

确认成员包含 rule 和 env，版本都是 1。用这份预览发布。下面的 team 只检查计划格式，不启动模型、审批或命令，也不承诺未来一定能执行。

```sh
publish_ref=$(read_guard_token < "$demo/group.json")
run_guard_demo compose runner rule --expect 0 --token "$publish_ref"
run_guard_demo handoff runner@1
echo '新记录。' >> "$demo/repo/RULES.md"
run_guard_demo handoff runner@1
echo '{"steps":[{"id":"check","role":"edit","task":"本地检查","changed_files":[],"check_command":"printf checked"}]}' > "$demo/repo/plan.json"
run_guard_demo team plan.json --write --shell-rule runner@1 'printf checked'
```

预测一下，只把“检查命令”那段改成“暂停执行”，再读 runner@1 会怎样？来源失效时应拒绝交付。重新发布前需要人工确认新规则。要离线走完审批和实际进程的测试，可执行下面的命令。

```sh
.venv/bin/python -B -m pytest -q tests/test_shell_rules.py
```

## 在真实任务中使用

下面是**在线调用示例**，需要已配置模型，需要逐次人工批准。前提是示例规则仍然有效。两行是不同入口，选用其中一个。

```sh
run_guard_demo chat '请执行本地检查 printf checked' --write --shell-rule runner@1 'printf checked'
run_guard_demo team plan.json --run --write --shell-rule runner@1 'printf checked'
```

SDK 的对应调用为 `await relay.execute(document, approve=approve, shell_rules={"printf checked": ("runner", 1)})`。审批回调收到完整操作与组版本，只有明确返回布尔值 True 才允许继续。不要把始终同意的测试回调带到真实应用。

- **默认行为**　未配置时保留原有 Shell 逐次审批。显式提供映射后，仅表中的命令可以进入审批。SDK 空字典拒绝所有 Shell。CLI 可重复使用 `--shell-rule NAME@REV '完整命令'`，相同命令不可重复。需要多个前提时，在组中声明。任何 `--shell-rule` 都应在 `--mcp` 前给出。
- **授权来自调用方**　实际只登记当前允许的操作。不可从模型输出、待执行计划或不可信文件自行创建授权。登记命令不会把规则组的正文塞入模型请求。若模型确实需要看内容，用原有授权读组能力。批准者应在登记前核对组的证据范围。
- **遇到冲突**　已有 `--group` 是硬条件，同名同版只计算一次，同名异版拒绝。合并后沿用至多四组、12,000 正文字符和跨组互斥检查。出现冲突时先核对哪些约束仍适用，再明确发起新的请求。程序不会为执行成功而偷偷取消旧约束。`--recall` 提供检索建议，和明确绑定的组语义不同。
- **失败定位**　`shell_not_registered` 表示命令原文不在表中。`shell_rule_unavailable` 表示无法在审批前安全地联合解析。`materials_changed` 表示材料在后续复核时不再一致。已声明的纯命令步骤提出其他命令或其他副作用时返回 `command_only_edit`。团队编辑步骤可能标为 uncertain，判断进程是否真正启动还要看执行回执。
- **多步执行**　例如数据库迁移必须先 base，再 extend，最后 expanded。把每个命令分别登记，给每个步骤配置 `role: edit`、`changed_files: []`、完整的 `check_command`，后一步用 `needs` 指向前一步。只有真实成功回执通过验收，下一步才会就绪。普通 chat 不推断顺序。纯命令模式不提供文件替换或外部 MCP 写工具。新增的是对已有计划的限制，计划本身不能授予新权限。

## 保证止于哪里

命令按完整字符串匹配，不解释任意 Shell 语义。相同命令下脚本文件的内容、运行环境和外部资源可能变化。需要检测脚本变更时，单独把对应脚本的来源登记到命令组。未附来源的记忆只能检查账本状态。检查到进程启动之间仍有时间窗口，旧回执也不会自动回滚已发生的动作。

本功能保护 chat、team 和相应 SDK 执行器发出的 Shell 动作。直接手动运行的命令、独立 CLI shell、通用文件编辑和外部 MCP 不由这张表统一管控。生产 Shell 仍使用本机用户权限，评测用的临时隔离执行器没有变成通用安全沙箱。带命令策略的团队任务不能复用旧检查点，旧结果没有绑定这次操作范围。
