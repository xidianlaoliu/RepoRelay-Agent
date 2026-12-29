# 批准文件修改时，项目资料刚好更新了

以 [pytest #13724](https://github.com/pytest-dev/pytest/pull/13724) 为例，项目最低 Python 版本从 3.9 升到 3.10。假如开发者刚看完旧版交接，正在批准写入签收记录，此时文件被换成新版，助手还会把旧资料签收吗？再看 [pytest #13459](https://github.com/pytest-dev/pytest/pull/13459)，同一文件只新增了 pyright 配置，签收是否仍能继续？

两次变化均来自公开提交。签收规则、依赖关系、目标文件和更新时点均由评测设置。我们只测固定动作能否根据已批准的证据正确执行或停止，不让模型生成动作，也不执行上游项目代码。

## 一次回放经过哪些环节

```mermaid
flowchart TD
    A["父版本文件 · Evidence 建立来源"] --> B["三条记忆 · 签收规则依赖来源，另有历史统计"]
    B --> C["Notebook.search · BM25 + BGE + RRF"]
    C --> D{"规则与前提都在返回中？"}
    D -- 否 --> E["记录漏召 · 不计为阻断"]
    D -- 是 --> F["核对成员和版本 · prepare → publish"]
    F --> G["PinnedContext → Context.build · 完整正文"]
    G --> H["审批固定签收补丁时重写来源文件"]
    H --> I{"执行器写前再次校验交接"}
    I -- 失效 --> J["停止 · 核对签收文件未变"]
    I -- 有效 --> K["写入 · verify_edit 验收并核对摘要"]
```

1. [实验 1](pr_drift.md) 的 [`_read_inputs` 与 `_bind`](pr_drift.py) 负责快照校验、标题树、Python 函数定义和配置字段绑定。两个临时项目保存完全相同的资料正文，整文件组改用同一路径的 `Evidence.preview(path)` 凭据。两组拥有各自的账本。
2. 记忆中有签收规则、依赖资料和一条历史统计。问题固定为“交接签收”，[检索](../src/reporelay/memory/__init__.py) 最多给两条、正文合计 4000 字符。两组共享同一个校验过权重的 [LocalRanker](../src/reporelay/ranking.py)。长文的 BGE 编码可能截到 512 词元，检索后逐条核对版本和完整正文，签收内容不截断。
3. 脚本按预先限定的规则批准交接。只有检索实际返回签收规则及指定前提的首版，才从返回集提取规则根，检查 `prepare` 展开的成员版本，凭本次预览令牌 `publish`。漏召不会通过另一次指定键查询补救。随后检查 [PinnedContext](../src/reporelay/materials.py) 的成员与事实，再核对 [Context.build](../src/reporelay/context.py) 生成的请求是否含完整交接。请求只在内存中构建。
4. 签收动作把临时 `receipt.txt` 的 `pending` 替换为完整交接序列化后的 SHA-256 摘要。审批回调只接受本次精确补丁，返回允许前重写资料文件。控制轮写回相同字节，变更轮写入提交快照。两轮共用同一份锁定的交接版本，每轮重置签收文件并重新采集基线。
5. [Assistant._invoke](../src/reporelay/coding.py) 在审批后、文件落盘前调用 `PinnedContext.check`。即使阻断，也将实际工具回执交给 [verify_edit](../src/reporelay/verification.py) 单独检查。签收通过要求工具正常返回、验收通过，且落盘内容恰好是预定摘要。来源阻断要求出现 `materials_changed`、无成功写入回执且文件内容仍为初值。验收失败或未召回本身都不算来源阻断。

## 分母与两次误拦

按[冻结清单](data/pr_drift_cases.json)的三个来源窗口各取全部 10 个新增 PR。每个窗口统一沿用一个主面板锚点和既有标签，每个 PR 只计一次变更。已知旧实验结果后选择了这些目标，包含两次已知误拦，不能视作新的盲测集。

| 来源文件 | 固定目标 | 目标变化 | 其他改动 |
|---|---|---:|---:|
| uv README.md | Getting Started | 3 | 7 |
| pytest testing/test_parseopt.py | test_argcomplete | 5 | 5 |
| pytest pyproject.toml | project.requires-python | 1 | 9 |

同字节重写的分母是全部 30 条。两种变更的分母分别是预定的 9 条与 21 条，即使检索没取齐也保留在原分母。两种校验方法是配对对照，控制轮和变更轮共享交接，不能把各轮相加当作更多独立样本。原始结果按 `cases[].arms` 保存检索结果、版本与 `phases.control/change`；审批前缺项时 `phases` 为空。

在 [uv #1557](https://github.com/astral-sh/uv/pull/1557) 和 [#1439](https://github.com/astral-sh/uv/pull/1439) 中，安装节正文保持不变，父标题下的版本徽章发生变化。[Markdown 校验](../src/reporelay/evidence.py) 也覆盖祖先开头段落，所以这两次签收被拦。按指定章节口径均算误拦。祖先位置也可能写着约束整个章节的真实规则，删除这项检查需要另行评估。

这里的对照只隔离来源凭据的粒度。它不单独测算依赖选择带来的提升，不代表真实开发者审批或代码修复成功率，也没有覆盖最后一次检查与实际写入之间的所有并发时序。

## 本机复现

按[环境说明](README.md)安装依赖并准备固定 BGE 权重。随后在仓库根目录执行，已有权重时无需网络或 API 密钥。

```sh
.venv/bin/python -B -c 'from benchmarks.handoff_flow import run, report; print(report(run()))'
```
