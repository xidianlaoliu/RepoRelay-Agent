# 如何确认一条记忆仍有依据

先用文件内容生成证据标识，再用标识回到文件核对。行号只负责指路。如果函数前面加了两行注释，原来的行号就错了，函数本身可能仍然有效。

```python
from reporelay.evidence import Evidence

sources = Evidence(workspace)
item = sources.preview("guide.md", heading=["开发", "测试"])
token = item["token"]
with sources.batch():
    current = sources.locate(token)
print(current["line"], current["end"], current["preview"])
```

预览可能含有项目正文。仅向获准阅读的人展示。标识包含版本号、项目相对路径、选择器类型和摘要，没有正文、标题原文、绝对路径或行号。相对路径本身也可能透露项目结构。摘要可供比对，不能加密内容或证明作者身份，使用者仍需核对记忆与原文是否相符。

## 选取范围

每次最多传一个选择器。使用规范的项目相对路径，例如 `guide.md`。读取沿用工作区限制，文件上限为 2 MiB，要求 UTF-8 文本。

- 省略选择器，按文件全部字节比对，换行符发生变化也会失效。
- `heading=["开发", "测试"]` 按 Markdown 的完整标题层级选取，使用标题内联源码。只认文档顶层标题，忽略代码块和引用里的标题。同路径或祖先有歧义时拒绝。核对区块及其子节，同时纳入文档前言、各祖先标题和第一个子标题前的引言，以及全文的参考链接定义。其他区块的无关链接定义变化也可能使证据失效，避免遗漏“仅适用于本地”一类前提。行号从 1 开始，首尾都计入，仅指目标区块。兄弟章节里的限制需要单独引用。
- `symbol="run"` 或 `symbol="Worker.run"` 通过 Python 语法树定位唯一的顶层函数或直接方法，包含装饰器，兼容异步定义。同一作用域内条件分支出现同名函数或类时拒绝定位。只解析源码。类的继承关系、其他函数和运行时绑定均不在该证明范围内。
- `field="tool.ruff.line-length"` 用 TOML 解析器读取字段值，忽略格式和注释。支持由字母、数字、下划线或短横线组成的点分键，值为字符串、布尔、有限数字或上述值的一维数组。标准库解析结果没有可靠行号，返回空行号。

`verify(token)` 返回布尔值。需要展示时直接调用 `locate(token)`，失效会抛出 ValueError，不返回过时行号。批量读取期间，同一路径每次都重新读取并比较完整文件摘要。混用版本时即使上层吞掉了单次核验错误，退出最外层 batch 也会失败。退出成功后才能使用整批结果。该检查无法冻结磁盘，也无法识别两次读取之间发生又撤销的临时修改。

## 配置候选

`scan()` 仅读取根目录的 pyproject.toml，识别 Python 版本要求、pytest 默认测试路径、Ruff 与 Black 行宽、Ruff 引号和缩进风格。缺少文件返回空映射。声明内容不代表当前机器已经符合配置。确认时传入原键名和候选里的 file_digest 调用 `accept(key, file_digest)`，完整文件变化就须重新审核。返回的说明与证据标识用于上层保存。后续核验仅关注所选字段。

Java 中可以把选择器理解为查找方法的限定名，把摘要理解为 MessageDigest 对选中源码计算的指纹。定位与内容校验分两步处理，便于解释“为什么位置变了，证据仍然有效”。

参考 [Python AST](https://docs.python.org/3.12/library/ast.html)、[TOML 解析](https://docs.python.org/3.12/library/tomllib.html)、[markdown-it-py 令牌](https://markdown-it-py.readthedocs.io/en/latest/using.html)。
