# 编辑通过验收，还需要模型再看一遍吗？

假设任务要求修改文档，同时保留兼容性说明。文件确实改过、测试命令也正常退出，仍然可能漏掉一段兼容性说明。工程验收检查文件与退出码，评审可以再对照目标找遗漏。模型也可能判断错误，所以只有显式开启才增加评审请求。

## 分三步尝试

```sh
reporelay team review-plan.json
reporelay team review-plan.json --run --review --trace
reporelay team review-plan.json --run --review --rework 1 --trace
```

第一条只校验。后两条是两次独立的在线执行，按需选一条。包含编辑的计划必须再加 `--write`。调度器不会因为用户允许返工就跳过编辑或 Shell 的现场确认。

1. Worker 完成任务。对 edit 先执行[文件与命令验收](verification.md)，缺少证据立即停止该步。返工也必须产生新的净改动，改回初始内容无法交付。
2. 只有开启 `--review` 后，research 和 edit 才会额外启动一次独立的只读评审对话。它看到原任务、报告和可用的验收摘要，能主动查文件。它与 Worker 共用同一个模型、调用预算和绑定的交接版本，不共享对话历史。显式 review 步骤不会递归触发评审。
3. 评审输出严格的 JSON 对象。只有布尔型 approved 和非空 feedback 都合法才处理。通过时再次检查文件。驳回时，只有设置了 `--rework 1` 或 `--rework 2` 才允许重新提案。意见与上次报告作为不可信材料传入。每轮再次评审，共用原预算。

**为什么还会停下来？** 未通过本机验收、审批被拒、模型输出不合法、纯命令任务遭驳回，都不会自动重做。写操作可能已经生效，状态为 uncertain 时先检查工作区。只读任务失败标记为 failed，依赖它的任务被阻断。评审与子规划暂不复用旧检查点，避免将按不同条件通过的旧报告当成新结论。

用 `--trace` 查找 review_decision 和 rework 事件。评审不会证明所有业务逻辑正确，也不能保证评审模型实际检视了每份文件。应优先把可以客观判断的条件写进计划与测试。读 [team.py](../src/reporelay/team.py)、[reviewer.py](../src/reporelay/reviewer.py) 和 [回归用例](../tests/test_reviewer.py) 可跟踪一次完整的驳回与再审批。
