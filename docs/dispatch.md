# 计划与多智能体调度

调度器只决定谁能开工、谁要等待和哪些结果可以复用。调用方生成计划，按角色给每个任务创建独立的执行环境，负责模型、工具权限、审批、输出脱敏与子进程清理。调度器不会把模型写出的“失败”两个字当作异常。通用 worker 需自行判断任务是否成功。内置团队 worker 在编辑后执行[本机验收](verification.md)，通过才返回报告及证据。

## 用一份计划观察交接

在项目根目录的虚拟环境中运行下面的例子。这里用本地函数模拟三个角色，不会调用模型。

```python
import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory

from reporelay.dispatch import Plan, Step, run_plan

plan = Plan(steps=[
    Step(id="local", task="读取本地约定"),
    Step(id="ci", task="读取流水线约定"),
    Step(id="patch", role="edit", task="更新交接说明", needs=["local", "ci"]),
    Step(id="check", role="review", task="复核说明", needs=["patch"]),
])

async def worker(step, inputs):
    print(step.id, inputs)
    return {
        "local": "本地可跑单测",
        "ci": "合并前跑全量",
        "patch": "已模拟更新",
        "check": "已模拟复核",
    }[step.id]

with TemporaryDirectory() as folder:
    state = Path(folder) / "run.json"
    print(asyncio.run(run_plan(plan, worker, checkpoint=state)))
    print(asyncio.run(run_plan(plan, worker, checkpoint=state)))
```

预测两次调用各打印多少次任务 ID。第一次共四次，第二次 worker 不会执行。check 只能看到 patch 的返回值。如果还需要原始依据，把 local 和 ci 也列入 check 的直接依赖。所有依赖文本都应按不可信数据处理。

## 从入口读源码

1. `Step` 和 `Plan` 用 Pydantic 校验。计划允许 1 到 64 步，任务正文去除首尾空白后为 1 到 8000 字符。ID 最长 64 位，首位是 ASCII 字母或数字，后续还可用点、下划线和连字符。ID 只做字典键。先查重和缺失依赖，再用标准库 TopologicalSorter 检查环。只查环会漏掉拼错的依赖名。
2. `run_plan` 创建计划副本，按输入顺序扫描就绪任务。research 和 review 可同批运行，默认最多 3 个。遇到就绪的 edit，先等当前读批次结束，再单独执行写任务。返回字典顺序始终等于计划顺序。这里的互斥范围是一次调用，另一路径上的计划仍可并行。多次调用共享工作区时由上层串行化或隔离工作区。
3. `execute` 为每一步设置独立超时，默认 180 秒。普通异常在步骤内处理，独立分支继续运行。外部取消透传给 TaskGroup，等子协程结束再释放锁。超时依赖协作式取消。阻塞调用、独立启动的线程和子进程需要 worker 自行管理。只读角色也必须真正禁写。
4. `_exclusive`、`_save`、`_load` 负责恢复。在可信的本地 POSIX 私有目录内使用固定路径，旁边的 .lock 文件由 flock 加锁，竞争者立即失败。保留锁文件以避免锁落到不同 inode。临时文件权限为 0600，写完同步文件、原子替换、同步目录。快照含完整计划、报告和错误，未加密。不要让模型控制路径或访问该目录。

## 失败实验与恢复边界

| 观察结果 | 下次使用相同计划和文件时 |
| --- | --- |
| ok | 通用调度器复用报告。团队模式还会复核已验收文件的最终摘要，不会重跑已批准的命令 |
| failed | 只读步骤报错或超时，传 retry_failed=True 才重试 |
| blocked | 依赖未成功，每次重新计算 |
| uncertain | 写任务开始前已落盘，完成未确认，禁止自动重放 |
| 无记录 | 等依赖成功后执行。中断中的读任务可能再次运行 |

写入后、记录成功前进程可能崩溃。此时先检查 diff、测试和外部副作用，再用新计划和新路径执行剩余必要步骤。即使实际还没开始写，也可能需要人工核查。这里没有跨文件与外部服务的事务保证。无 checkpoint 时没有跨进程恢复能力。计划内容和顺序必须一致，路径还应按项目、工作区版本及运行目的区分。快照不能检测所有人为篡改。损坏、锁竞争或存储失败时应停止并核查，不应自动清空重跑。

运行 `.venv/bin/pytest tests/test_dispatch.py -v`。重点读 test_interrupt，它在真实文件已有改动时取消任务，并验证重新调度后只写过一次。再读 test_retry，将只读失败改为持续报错，预测哪些后续断言会失败。检查 test_batch 中的在途集合，解释为什么同时运行两个读任务时写任务仍需等待。

## 调度成本与设计取舍

小计划采用批次屏障，慢读任务可能让空闲位置等待。每轮重新扫描依赖，最多约 V 轮，每轮 O(V + E)，V 是步骤数，E 是依赖数。每次落盘都同步重写完整快照，会短暂阻塞事件循环。调用方应控制报告长度。大规模任务可比较就绪队列配合事务存储的吞吐量、写等待时间和故障恢复成本。

Java 中 Step 和 Plan 类似带校验的 record，列表同样需要防御性复制。TaskGroup 的生命周期类似结构化并发作用域。仅使用 CompletableFuture.allOf 等待结束时，仍需单独考虑取消传播与资源回收。文件锁可类比 FileChannel.tryLock。

- 为什么不能只靠进程内的读写锁防止两个 CLI 重复执行？
- 如果把写前记录移到 worker 返回之后，在哪个窗口会重复写入？
- 如果 review 可以启动会生成缓存文件的测试，角色权限和测试目录应怎样隔离？
- 同一计划换了分支，如何判断哪些成功报告过期？如何验证复用没有漏掉必要任务？
