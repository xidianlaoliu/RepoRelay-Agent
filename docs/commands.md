# 从命令行交接项目规则

要把一个已发布组绑定到指定的 Shell 命令，参见[命令组、审批与多步顺序](command-guard.md)。

全局参数放在命令前。在项目根目录的终端里定义一个临时函数，后面的示例就能复用同一组参数。

```sh
relay_demo() {
  reporelay --root "$PWD" --profile dev --env local "$@"
}
```

以下示例假设相关键和组尚未创建。写操作的 `--expect` 是对象当前版本，首次用 0。发生冲突先查看新内容。即便同名，事实、关系和组也分别计算版本。记录事实、确认配置、删除或恢复时可加 `--request`，重试时保持参数完全相同。

## 1. 写两条规则，再确认依赖

```sh
relay_demo remember local '运行 pytest' --expect 0 --request local-first
relay_demo remember ci '先启动测试数据库' --expect 0
relay_demo link ci local --kind requires --expect 0
relay_demo links
relay_demo brief '数据库' --literal --limit 5 --budget 4000
```

最后一条同时返回 ci 和 local。试试把 limit 改成 1，观察缺少前提时整条候选被跳过。默认检索使用配置的排序器，`--literal` 只匹配连续子串。互斥关系改用 `--kind excludes`。解除关系用 `unlink ci local --kind requires --expect 1`，解除后依赖该边的旧交接组也需要重新核准。

## 2. 预览后交付

```sh
relay_demo compose tests ci --expect 0
relay_demo get ci
relay_demo get local
```

核对预览里的 members 与两条事实的版本和正文。下一条命令中的占位符请换成 compose 刚返回的 token，入口键及顺序保持一致。

```sh
relay_demo compose tests ci --expect 0 --token '替换为预览令牌'
relay_demo catalog
relay_demo discover '数据库' 'pytest'
relay_demo handoff tests@1 --budget 6000
```

discover 只返回组名、组版本和直接命中的键，hits 中的 0、1 对应第一、第二个问题。handoff 可同时指定至多四组，如 `handoff tests@1 build@2`。某一组失效、组间冲突或总正文超过字符预算，整批都会被拒绝。撤销交接组用 `retire tests --expect 1`，保留返回的组版本供再次发布时使用。

## 3. 处理一次临时变更

```sh
relay_demo remember local '临时运行 pytest -x' --expect 1 --temporary --ttl 60
relay_demo memories
relay_demo get local
relay_demo history local
```

TTL 使用秒。临时覆盖必须有当前有效的持久版本，禁止嵌套。到期后检查 get 返回的状态与 base，确认原规则仍然适用再恢复。可用 `explain local --at 1700000000` 将时间戳换成关心的 Unix 秒查看历史。

```sh
relay_demo restore local --expect 2 --base 1
relay_demo link ci local --kind requires --expect 1
```

恢复会生成新版本。任一端变动后，都要重新确认依赖和交接组。若确实需要清空此键各版正文和来源，可执行 `forget local --expect 3`，版本号仍然保留。仅想停止交付时使用 retire。

## 4. 从文件核对来源

假设 README.md 有父标题“开发”和子标题“测试”，且 demo.py 包含类方法 Runner.run。按项目实际文件和标题替换示例。

```sh
relay_demo section README.md 开发 测试
relay_demo symbol demo.py Runner.run
relay_demo remember docs '按文档运行测试' --expect 0 --file README.md --heading 开发 --heading 测试
```

带 `--file` 且不带确认参数的 remember 只返回预览。核对内容后重复同一命令，加 `--digest '替换为 file_digest'` 校验整个文件，或加 `--token '替换为来源令牌'` 校验所选内容。用 Python 来源时改成 `--file demo.py --symbol Runner.run`。只给文件名会预览全文。用 `explain docs` 查看仍有效的来源和位置。证据校验只能证明来源未变化，正文是否符合来源仍需人工判断。

若项目有 pyproject.toml，可先扫描支持的字段，再单项确认。

```sh
relay_demo scan
relay_demo accept project.requires-python --digest '替换为该项 file_digest' --expect 0
```

这些命令在本机操作。预览、get、history 和 explain 可能显示原文。brief、discover、handoff 不导出证据字段，并拦截常见凭据和个人目录形式。自动检查识别不了所有个人信息，不要把真实凭据写入正文、键、组名或命令历史。

实现细节见 [Notebook 的版本与交付规则](memory.md)。
