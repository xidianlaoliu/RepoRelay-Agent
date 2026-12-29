# 本地工作区

工作区处理已经获准的文件操作与命令。调用方负责展示完整变更、确认审批和记录结果。使用 Python 3.12，面向 macOS 和 Linux。启动时传入可信的项目根目录和已存在的私有状态目录，建议后者位于项目外、仅当前用户可读写。

## 从一次编辑理解接口

假设练习项目中已有一个 demo.py，内容为一行 `count = 1`。以下示例仅展示调用顺序。

```python
from reporelay.workspace import Workspace

ws = Workspace(root, state)
print(ws.browse())
print(ws.search("count"))
print(ws.read("demo.py", start=1, lines=1))
patch = ws.prepare("demo.py", "count = 1", "count = 2")
print(patch.diff)
# 外层确认后才将同一个 patch 对象交给 apply
if approved:
    print(ws.apply(patch))
```

- 片段必须只出现一次，包括重叠匹配。空旧片段可以创建文件或填充空文件，空新片段可删除匹配内容。父目录必须存在。
- 预览中控制字符会转义，写入时保留原文。没有任何写权限位的文件不允许替换。审批时试着手改文件再保存。写入应失败，因为旧内容或元数据变了。重新读取、生成并审批新预览。
- 成功时返回 `ticket=...`。操作员核对路径与影响后调用 `ws.restore(ticket)`。恢复新建文件会删除该文件。只接受写入后版本仍匹配的文件，重新保存同样内容也可能拒绝恢复。
- 文本限 1 MiB，要求 UTF-8、无 NUL。读取保留行尾，行号从 1 起算。来源核准使用 `ws.source(path)`，可读 2 MiB 以内原始字节。
- 浏览和搜索会跳过虚拟环境、node_modules、vendor、__pycache__ 等依赖与缓存目录。虚拟环境也可由 pyvenv.cfg 识别。敏感名称按文件名片段过滤，普通代码文件同名时也可能被拦截。浏览最多查看 2000 个条目，搜索最多查看 5000 个条目、32 层。目录搜索跳过不支持的文件，逐行字面匹配，长行只显示命中附近内容。未命中不能证明全库不存在。

## 文件安全的边界

先拒绝绝对路径、上级目录、点开头的条目和部分常见敏感文件名。逐层以目录描述符为基准打开，拒绝跟随符号链接，只接受单链接普通文件。文件名过滤无法识别普通源码中的密钥。项目根及其上级和私有目录需由可信用户控制。

预览保存旧内容和文件身份。提交时，同一状态目录的写入者用文件锁串行操作，临时文件写完后再次核对旧版本。已有文件通过同目录原子替换，创建文件通过硬链接避免覆盖抢先创建的文件。保留普通权限位，未保留所有者、扩展属性或 ACL。恢复快照为明文，注意保护并管理私有目录。备份和替换不构成跨文件事务，异常中断后需核对实际文件与备份。外部编辑器不受锁约束，最终检查到替换或删除之间仍有竞态，避免同时编辑或移动目录。

Java 中可类比 `SecureDirectoryStream` 对已打开目录做相对操作，`Files.move` 配合 `ATOMIC_MOVE` 让读者看到完整版本。原子替换保证可见性，无法判断别人是否刚改过文件，所以仍要检查版本。

## 执行命令

外层确认完整命令后，在异步函数中调用 `await ws.run("pwd", timeout=15)`。通过 /bin/sh 启动，初始目录为项目根，只传入系统默认 PATH、LANG 和 PYTHONUTF8。使用项目虚拟环境时显式指定可执行路径。标准输入关闭，返回退出状态及合并输出前 2 MiB，超出部分会丢弃并明确标注截断，继续排空管道，防止子进程阻塞。超时抛出 TimeoutError，取消向上传播，两者都请求终止整个进程组。

类似 Java 的 ProcessBuilder，设置工作目录与环境只能决定启动条件。**Shell 没有沙箱隔离**，可以切换目录、读写其他文件、访问网络，脱离进程组的后台任务可能继续运行。不要授权不可信命令。输出上限不会限制子进程自身占用的资源。

## 参考

- [Python 3.12 文件描述符与目录相对路径](https://docs.python.org/3.12/library/os.html#files-and-directories)
- [Python 3.12 异步子进程和管道](https://docs.python.org/3.12/library/asyncio-subprocess.html)
- [Python 3.12 文件锁](https://docs.python.org/3.12/library/fcntl.html#fcntl.flock)
