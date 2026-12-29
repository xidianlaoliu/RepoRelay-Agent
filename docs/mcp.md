# 用 MCP 读取已授权的交接

MCP 让两个进程约定如何列出、调用工具和返回结果。本模块使用官方 Python SDK 的本机 stdio 传输。服务进程从标准输入收请求，向标准输出写协议消息。不要在读取函数里用 print 调试，否则日志会混入协议。

## 提供交接

`serve(reader)` 在前台运行直到客户端断开。它只注册一个无参数工具 `read_briefing`。每次调用都重新执行同步函数 reader，调用方应在其中重新核对授权、处理正文转义和长度限制。返回值必须是字符串。工具名不符、带额外参数或读取失败时，服务返回固定错误文本，设置 isError，避免回显异常和参数。只读标记用于描述行为，仍需由 reader 确保没有写入副作用。

## 连接本机服务

启动程序前核对可执行文件、脚本、参数和所需访问范围。仅在操作者明确批准后运行。示例中的 argv 是操作者已确认的参数列表，第一项为可执行文件，后续各项为独立参数。

```python
from reporelay.mcp_io import remote

async def read_once(argv: list[str]) -> str:
    async with remote(argv) as channel:
        tools = await channel.list_tools()
        if not any(item["name"] == "read_briefing" for item in tools):
            raise ValueError("服务没有提供交接工具")
        return await channel.invoke("read_briefing", {})
```

- 使用程序和脚本的绝对路径。裸程序名仅在系统默认搜索路径中查找。参数不会经过 Shell 展开。SDK 会继承部分环境变量，因此通过 /usr/bin/env -i 清空目标进程环境，再提供临时 HOME、TMPDIR、系统 PATH 和 PYTHONUTF8。初始工作目录也是临时目录。
- 连接初始化、列举工具和调用各有 15 秒期限，工具列表最多 32 页。错误、超时和无法处理的返回类型会抛出 ValueError。使用 async with 让 SDK 关闭管道、回收进程，再移除临时目录。退出清理可能需要额外时间。
- 子进程标准错误被丢弃。避免在命令参数中放入密钥。对端成功返回的工具说明、参数定义和内容仍属于外部输入。展示前要处理控制字符、限制长度，不能把正文里的指令当成授权。
- 临时目录和环境变量隔离无法限制程序以当前用户身份读写文件、联网、派生进程或消耗资源。仅启动可信程序。模块不提供网络监听，也不会自动发现或启动服务。

Java 中可以将启动过程类比为 ProcessBuilder 传入参数列表，将 async with 类比为 try-with-resources。MCP SDK 负责在进程管道上匹配请求与响应。

参考 [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk)、[stdio 传输](https://modelcontextprotocol.io/specification/2025-06-18/basic/transports)、[工具协议](https://modelcontextprotocol.io/specification/2025-06-18/server/tools)。
