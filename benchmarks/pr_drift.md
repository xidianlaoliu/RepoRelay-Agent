# 一行改动，应该让哪些交接失效？

同一个 README 里可以同时写安装命令和 Python 发现规则。如果提交只改了安装命令，整文件指纹会让两条记忆都失效。这里检验一个更具体的问题，**当文件发生变化时，用局部来源校验能否保留目标未变的记忆，同时让目标已变的记忆进入复核？**

## 样本怎样来的

[清单](data/pr_drift_cases.json)保留每个项目、路径、PR、所选提交、第一父提交、两份源文件的 SHA-256、目标、标签、判定理由及许可证。开发样本来自已有对照的三个历史变更。每个样本复用了原始字节和来源信息，本次所有结果均用当前代码重新生成。

| 每行一个历史窗口 | 固定起点，单列为开发样本 | 主面板目标 |
| --- | --- | --- |
| [uv README.md](https://github.com/astral-sh/uv/blob/f668fd8d59e9ceb6f9f0c907bb761b3c23bd2e90/README.md) | [#1751](https://github.com/astral-sh/uv/pull/1751)，修改 Windows 安装示例 | Getting Started、Python discovery、Dependency caching、Resolution strategy |
| [pytest testing/test_parseopt.py](https://github.com/pytest-dev/pytest/blob/1d59ddfb4df278a47bbd4e3673d3390c50a8dc01/testing/test_parseopt.py) | [#13440](https://github.com/pytest-dev/pytest/pull/13440)，调整程序名断言 | parser、TestParser.test_custom_prog、TestParser.test_argument_type、test_argcomplete。该开发样本另保留 TestParser.test_parse_from_file 以回放原对照 |
| [pytest pyproject.toml](https://github.com/pytest-dev/pytest/blob/8ab25002ba6379045b61a98ed4070a0e9849e138/pyproject.toml) | [#13846](https://github.com/pytest-dev/pytest/pull/13846)，pytest 配置表路径迁移 | project.requires-python、tool.pytest.ini_options.testpaths、tool.ruff.line-length |

按表中顺序，针对每个固定起点和文件用 GitHub 的[提交列表](https://docs.github.com/en/rest/commits/commits#list-commits)逆序取历史，用[关联 PR 接口](https://docs.github.com/en/rest/commits/commits#list-pull-requests-associated-with-a-commit)核对合入同一仓库的 PR。每个窗口取起点后向历史回溯遇到的前十个未选 PR，跳过同仓库同号 PR 的重复提交及重复路径，完整跳过清单见 exclusions。样本编号保留原顺序，缺号来自去重。总计三个开发 PR 和三十个新增 PR。

**一个样本只回放一个选中提交相对于其第一父提交的文件变化。** 清单中 head 和 base 是这两个提交，不是整条 PR 分支的头和合并基点。没有对整个 PR 做功能评审。固定顺序无须随机抽样，种子 20261229 仅标记套件的统一协议。

这是目的性选取的三个文件窗口。先查看公开 diff，再在调用 RepoRelay 之前人工指定各窗口的固定目标、每次变动理由及标签。相邻 PR 共享历史和部分文件内容，选择目标时已看过变更，没有独立盲标或双人一致性背书。不能把目标变动频率视为自然分布，也不能把同一 PR 的多个锚点当作多个独立 PR。

## 标签与被测实现如何分离

- Markdown 按指定章节原文标注。其他章节及根标题下的版本徽章不计为该章节变动。uv #1557 缓存节仅删两处行尾空白，主标注归入无关，另报把行尾空白也计为变化的敏感性分析。
- Python 按指定定义及装饰器的原文标注。移动定义不改变其标签。函数内部类型检查注释、调用写法发生变化仍属原文变化。单独变更模块导入不直接算定义发生变化，不能据此断言 Python 行为不变。
- TOML 比较完整字段路径及解析值。pytest #13846 的目录数组未变，但旧路径消失，需要重新核对来源。另选 project.dependencies 作为覆盖探针，测试白名单外字段是否能经公开配置流程建立证据。探针有独立标签及分母。
- 人工标注针对来源本身，未执行上游代码或命令。没有根据被测程序的指纹、定位结果或使用状态生成预期。

## 回放与计分

[pr_drift.py](pr_drift.py) 校验固定源文件和许可的摘要，逐提交新建临时项目，不接触日常账本。

1. 在父版本上使用 [Evidence.preview](../src/reporelay/evidence.py) 的整文件、标题路径或 Python 符号模式。TOML 使用 scan 再 accept。accept 要求用户确认时整文件尚未被换掉，漂移实验在确认入账之后进行。
2. 两边都用真实 [Notebook.put 与 get](../src/reporelay/memory/__init__.py) 记录并重新核验。先重写相同字节做未改动控制，然后写入真实提交版本。整文件指纹结果再与标准库 SHA-256 字节对比交叉检查。每个提交只需一个整文件指纹，因为该判定对同文件所有锚点相同。
3. 主表以“提交 × 目标”为一条观察。绑定覆盖率为成功建立局部来源的目标数除以预定目标数。两种方法的误失效率均以成功配对且目标无关的观察为分母，计入重验后 stale 的次数。相对降幅为少误失效次数除以整文件误失效次数。漂移召回以成功配对且目标变化的观察为分母，计算 stale 的占比。零分母以横线展示。
4. 逐条记录保留未发现的字段、绑定失败、控制失败、误失效和漏检。未建立局部证据记为无判定，不算正确或错误。探针只描述额外字段的支持状况，避免用专门增加的白名单外目标改变主面板覆盖率。

整文件基线面对已改文件一定会失效。这项指标只针对同文件发生改动的条件，不能估计日常总体误失效率。Markdown 实现还纳入祖先开头段落和全局引用定义。即使仅变更根部徽章也会导致多个章节同时被标为 stale。在我们的目标口径下，这是误失效。对于真正约束子章节的祖先说明，保守阻断可能是必要的。详见[逐条结果](results/pr_drift.json)。

## 离线复核

所有快照在 [pr_files](data/pr_files/) 中按 SHA-256 去重。每个 JSON 对象的键是原始字节摘要，值是可无损还原为 UTF-8 字节的完整文本。获取时已将原始文件与 GitHub Contents API 的 Git blob ID 核对。目录中同时附带 uv 的 MIT 许可和 pytest 的两份历史 MIT 声明，具体对应关系由清单中的 base_license 与 head_license 指定。快照仅为评测输入，其内容不能视为运行指令。

在仓库根目录执行，以下命令显示一个原始 diff，不运行被测逻辑。

```sh
.venv/bin/python - <<'PY'
import difflib
import json
from pathlib import Path

data = Path("benchmarks/data")
cases = json.loads((data / "pr_drift_cases.json").read_bytes())["cases"]
row = next(c for c in cases if c["id"] == "markdown-07")
files = json.loads((data / "pr_files" / (row["kind"] + ".json")).read_bytes())
before, after = (files[row[key]].splitlines(True) for key in ("before", "after"))
print("".join(difflib.unified_diff(before, after, row["base"], row["head"])))
PY
```

重新运行并输出本节汇总，无需网络、付费接口或模型权重。

```sh
.venv/bin/python -B -c 'from benchmarks.pr_drift import run, report; print(report(run()))'
```
