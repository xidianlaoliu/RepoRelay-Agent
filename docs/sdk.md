# 在 Python 应用里使用 RepoRelay

若需要自动选材，可对 `chat` 或 `execute` 传入 `recall=True` 或 `Recall(query="本轮构建", limit=4, budget=1250)`。检索结果只供参考，不能与显式 `groups` 混用。详见[候选与执行约束](decision-context.md)。

执行计划时可在 `execute` 传入 `shell_rules={"printf checked": ("runner", 1)}`。指定后，未登记的 Shell 命令在审批前停止。已有固定组和命令组必须能共同交付，详见[命令与交接版本](command-guard.md)。

SDK 适合在同一进程中直接访问本机项目。若编辑器只需提交任务、查看任务状态，请用[本机 Runtime API](runtime-http.md)，避免把工作区文件权限交给远程调用方。

## 1. 从无密钥调用开始

在项目根目录运行 `uv sync`，然后用 `.venv/bin/python` 执行下面的代码。没有记忆时，查询会返回空列表。

```python
from pathlib import Path

from reporelay.sdk import RepoRelay

relay = RepoRelay(Path.cwd())
matches = relay.brief("pytest", limit=5)
print([item["key"] for item in matches])
```

默认分区与 CLI 一致，profile 为 dev、env 为 local。要切换项目分区，在构造时显式传入 profile 和 env。用 [compose](commands.md) 确认一组事实后，可以用 `relay.handoff({"tests": 1})` 查看指定版本。同步读取会核对材料的来源、依赖和有效期。

## 2. 让多个调用共用预算

以下程序会调用 OpenAI API 并计费。先在交互终端使用 `reporelay auth set` 配置密钥。示例只进行只读对话并生成计划，不执行计划。

```python
import asyncio
from pathlib import Path

from reporelay.sdk import Limits, OpenAIModel, RepoRelay, Run


async def main():
    model = OpenAIModel()
    try:
        client = RepoRelay(Path.cwd(), model=model)
        run = Run(Limits(calls=6, tools=8, seconds=90))
        answer = await client.chat("查找测试入口", run=run)
        plan = await client.plan("拟一份检查本地测试规范的计划", run=run)
        print(answer, plan, run.summary())
    finally:
        await model.close()


asyncio.run(main())
```

在同一个事件循环中传递同一个 Run，才会共享调用次数与剩余时间。两次调用不会自动传递上一次的正文。模型连接由传入它的应用负责关闭。需要按词元预算限制时设置 `Limits(tokens=...)`，会额外发送输入计数请求。

## 3. 让调用方掌握授权

| 方法 | 关键行为 |
| --- | --- |
| `preview(questions, groups)` | 本地查看候选引用与确认值，不发送模型请求 |
| `await ask(questions, groups, confirmation=...)` | 操作者确认后传入上次预览的确认值，问题或材料变化时拒绝使用旧预览 |
| `await chat(question, groups=...)` | 默认只读。指定组时不能同时启用全库召回或历史会话 |
| `await plan(goal, groups=...)` | 返回可检查的字典，包含计划与可选交接摘要 |
| `await execute(document, groups=...)` | 重验计划、交接和权限。可选 review、rework、subplan，返回步骤 ID 到 Outcome 的映射 |

计划不授予写权限。应用若传入异步 `approve(detail)` 回调，必须将完整操作展示给操作者，由真实操作者逐项决定，仅在同意时返回布尔值 `True`。不要使用恒为真的回调。检查每一步的 status 和 verification，尤其不要自动重放 uncertain 的写入。

[实现](../src/reporelay/sdk.py) · [测试](../tests/test_sdk.py) · [编辑验收](verification.md) · [评审与返工](reviewer.md)
