# 只能留两条记忆时，怎么判断选对了？

开发者要迁移 `addopts`，回答里需要新值和它所属的 TOML 表头。旧写法也含有 `addopts`，很容易占掉一个名额。换个问题，开发者只想查旧参数时，那条旧写法又必须找回来。

我们把这两个问题放在同一个小账本里，和另外 22 个对照一起固定下来。我们想知道，**优先补齐依赖会不会挤掉用户想单独查的那条事实？**

| 问题 | 交付条件 | 名额与正文上限 |
|---|---|---|
| `config-opts` 迁移到新表后 addopts 怎么写？请同时给出表头。 | 新参数数组、所属表头都出现，合计 71 字符 | 2 条、95 字符 |
| `config-history` 旧版 addopts 字符串里有哪些参数？ | 保留旧字符串，允许出现其他材料 | 2 条、110 字符 |
| `config-tight` 与第一题相同 | 两条合计超限，禁止返回缺少表头的新配置项 | 2 条、55 字符 |

## 哪部分来自真实项目？

两批问题都能沿 `source` 回查[快照清单](data/pr_drift_cases.json)。`facts` 中的四项依次为变更前或变更后、起始行、结束行、评测方转述的中文事实。行号从 1 开始，含末行。

### 开发集 · 24 题

[第一批对照](data/admission_transfer.json)取自[来源漂移实验](pr_drift.md)的三个开发样本。最初的查询和标签先于第一轮实测固定。后续已参考这些题改进选择方法，因此作为开发集保留，不再用来估算未见问题上的表现。

| 上游来源 | 核对位置 | 本组对照关注点 |
|---|---|---|
| [uv #1751](https://github.com/astral-sh/uv/pull/1751) | README 的 [旧提示](https://github.com/astral-sh/uv/blob/7741e1c51a08202637ae0fb5ae81428938bb7260/README.md#L40) 和 [安装、激活命令](https://github.com/astral-sh/uv/blob/f668fd8d59e9ceb6f9f0c907bb761b3c23bd2e90/README.md#L37-L74) | Windows 终端与安装命令，两套激活方式共用创建步骤 |
| [pytest #13440](https://github.com/pytest-dev/pytest/pull/13440) | [旧断言](https://github.com/pytest-dev/pytest/blob/bd6877e5874b50ee57d0f63b342a67298ee9a1c3/testing/test_parseopt.py#L31) 和 [测试函数](https://github.com/pytest-dev/pytest/blob/1d59ddfb4df278a47bbd4e3673d3390c50a8dc01/testing/test_parseopt.py#L19-L139) | 旧程序名、当前断言与公共 parser fixture，含两跳依赖 |
| [pytest #13846](https://github.com/pytest-dev/pytest/pull/13846) | [迁移前](https://github.com/pytest-dev/pytest/blob/7672dafb2a4dc0d9d9d0ae07a05c0b74ce57bd96/pyproject.toml#L356-L374) 和 [迁移后](https://github.com/pytest-dev/pytest/blob/8ab25002ba6379045b61a98ed4070a0e9849e138/pyproject.toml#L356-L374) 的配置 | 相似字段、新旧写法与共享表头 |

### 留出集 · 18 题

[第二批对照](data/admission_holdout.json)另选三个 PR，每个主题六题，使用短编号作为事实键。每题的 `why` 给出判定依据。出题时已知道第一批的表现，没有查看新选择策略或第二批的运行结果。这里留出的是检索问题与交接要求。素材仍来自同两个上游仓库、同三种文件，在来源漂移实验中已经用过。不能由此推断换到陌生仓库后的效果。

| 上游来源 | 核对位置 | 本组对照关注点 |
|---|---|---|
| [uv #1733](https://github.com/astral-sh/uv/pull/1733) | [旧命令](https://github.com/astral-sh/uv/blob/254a94c40a3c34231b3acb915eea67f209688914/README.md#L193) 和 [修订后的缓存、版本解析示例](https://github.com/astral-sh/uv/blob/bb876d95edd6ba8b1048f3138ec7853f1e6694b8/README.md#L190-L241) | 清理与刷新、单包和全局、新旧命令、同一输入下的两种锁定结果 |
| [pytest #11648](https://github.com/pytest-dev/pytest/pull/11648) | [原编码选择逻辑](https://github.com/pytest-dev/pytest/blob/172bf89ad10bfb37a7adf600b752f359790d312a/testing/test_parseopt.py#L293-L297) 和 [修订后的补全测试](https://github.com/pytest-dev/pytest/blob/ad1bccdeade5472434fe77e9890472287cb0969f/testing/test_parseopt.py#L292-L351) | 不同 Python 版本的编码分支、两次补全的独立输入输出与公共开关 |
| [pytest #13014](https://github.com/pytest-dev/pytest/pull/13014) | [原许可字段及构建配置](https://github.com/pytest-dev/pytest/blob/748dae571d1c21c9aeb9f5199904a818d5e3a185/pyproject.toml#L1-L30) 和 [迁移后的配置](https://github.com/pytest-dev/pytest/blob/67738403d7e14e0284f6c9f737e68de823760c33/pyproject.toml#L1-L17) | 同版本字段配对、构建依赖名称干扰、两跳依赖 |

问题、依赖边、预算和必要材料由评测方编写。举例来说，交接环境激活命令时附带创建步骤，是本评测约定的交付要求。上游仓库没有制定这项政策。这里将历史说明和当前说明存为可同时查阅的独立事实，没有重演版本过期。时效问题另见[生命周期实验](lifecycle.py)。

## 怎么读分数？

[执行脚本](transfer.py)在临时 SQLite 账本上调用 `Notebook.put` 和 `connect`，每个主题单独隔离。默认 BM25、本地 BM25 + BGE + RRF 分开统计。每次 `Notebook.search` 只拿到问题、条数及正文字符上限。判分使用预先保存的 `must`。另外调用 `prepare(roots)` 核对显式目标会带出哪些材料，校验结果不参与检索排名。

| 指标 | 开发集分母 | 留出集分母 | 命中条件 |
|---|---:|---:|---|
| 必需材料齐备 | 21 | 15 | 预算可容纳的题中，所有指定事实同时出现且符合约束 |
| 含依赖齐备 | 12 | 9 | 上一行中需要前置材料的题 |
| 其中有共享前提 | 3 | 2 | 两个目标和所有前提一起返回，共同前提只算一次 |
| 单项目标保留 | 9 | 6 | 查旧写法、独立知识或只问前提时，要找的事实仍然出现 |
| 预算不足保护 | 3 | 3 | 字符或名额不足时，不返回所问的主项，也没有其他约束违规 |

每次还查重复键、正文与版本、字符与名额上限、所有命中项的前置材料。预算不足时可以返回前提或其他材料，即使返回空集也能通过该保护项，故这三题不计入齐备率。前提问答中前提随其他主项一起返回也算命中。指标允许额外材料，无法说明排序第一、精确率或答案质量。

开发集每个主题有一道缩小预算的复问，留出集 18 题分别撰写。两种检索器复用相同的问题。每批只涉及三个 PR，样本相关，结论仅限这几组小账本。如果根据留出集的错例修改策略，下一轮应另备未见题。每次运行时核验所选文件的 SHA-256。

- 开发集 `87fe242a79703018730f6d9fb011fbc3bdad048ecba7d7865d0c472e0b60dccd`
- 留出集 `05853084148502b4f8421bbef63763d0044cd2bdf32ece106b70600890be8a15`

## 单独复跑

在 RepoRelay 根目录运行。首次准备使用[已固定摘要的本地模型](prepare_bge.py)，缓存齐全时可跳过首行。后两行分别打印当前检出版本的开发集和留出集汇总，不覆盖已保存结果，不调用外部推理服务。

```sh
uv run --locked --extra semantic python -B -m benchmarks.prepare_bge
uv run --locked --extra semantic python -B -c 'from benchmarks.transfer import run, report; print(report(run()))'
uv run --locked --extra semantic python -B -c 'from benchmarks.transfer import run, report; print(report(run(heldout=True)))'
```

需要复盘单题时，查看 `run()["cases"]` 的 `must`、`target_chars` 和 `result`。先核对目标总长度与名额，再看实际交付的 `selected`、遗漏的 `missing` 和契约违规 `violations`。同一题换检索器后若选材有变，要分别呈现，不能只报较高一组。
