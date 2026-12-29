# 用 MCP 读取已授权的交接

MCP 让两个进程约定如何列出、调用工具和返回结果。RepoRelay 复用官方 Python SDK，提供两种连接方式。

| 连接方式 | 适用场景 | 生命周期 |
| --- | --- | --- |
| stdio | 由客户端启动可信子进程 | 关闭管道后回收子进程 |
| Streamable HTTP | 在同一台机器的多个终端间共享一份交接 | 独立启动服务，允许多个客户端先后读取 |

## 提供交接

`serve(reader)` 与 `serve_http(reader, port)` 只注册一个无参数工具 `read_briefing`。每次调用都重新执行同步函数 reader，调用方应在其中重新核对授权、处理正文转义和长度限制。返回值必须是字符串。工具名不符、带额外参数或读取失败时，服务返回固定错误文本，设置 isError，避免回显异常和参数。只读标记用于描述行为，仍需由 reader 确保没有写入副作用。

### 通过本机 HTTP 读取

先按[记忆命令指南](commands.md)在当前项目中发布 `tests@1`。从仓库根目录运行 `uv sync` 安装依赖。以下示例在同一终端中分段运行。口令由本机随机生成，仅供这次演示使用，不会打印到终端。

```sh
export REPORELAY_MCP_TOKEN="$(openssl rand -hex 32)"
.venv/bin/reporelay serve tests@1 --http-port 8765 &
relay_pid=$!
```

确认服务成功启动，且端口由你刚启动的进程占用。再用以下两条命令分别列出工具、请求交接。检查终端上的连接和调用确认信息，只有在目标与参数正确时才批准。

```sh
.venv/bin/reporelay mcp --http http://127.0.0.1:8765/mcp
.venv/bin/reporelay mcp --http http://127.0.0.1:8765/mcp --invoke read_briefing
```

结束本次服务，并清除当前终端的临时口令。

```sh
kill "$relay_pid"
wait "$relay_pid"
unset REPORELAY_MCP_TOKEN relay_pid
```

也可在 `chat` 中通过 `--mcp-http http://127.0.0.1:8765/mcp` 连接可信端点。启用外部工具要显式加 `--write` 并逐次批准。聊天会调用在线模型，工具描述和返回的交接材料可能进入模型输入。如果只想在本地读取交接，使用上面的 `mcp` 命令。

### 本机 HTTP 的安全边界

- 服务只在 `127.0.0.1` 监听，路径固定为 `/mcp`。每次请求都需要独立的 Bearer 口令。SDK 检查 Host，入口拒绝携带 Origin 的浏览器请求，不提供跨域访问。服务采用无状态 Streamable HTTP 和 JSON 响应。
- 客户端只接受 `http://127.0.0.1:端口/mcp`，或拥有可验证证书的同格式 HTTPS 端点。端口必须显式填写。不接受域名、用户信息、查询串、片段或重定向，不读取环境代理。RepoRelay 自带服务只提供回环 HTTP。
- `REPORELAY_MCP_TOKEN` 是 32 字节随机值的 64 位十六进制表示，与模型密钥分开。不要把口令放进命令行参数、URL、聊天、仓库或共享日志。环境变量能被同终端启动的其他子进程继承，请只在可信环境使用。多个终端需要通过私有凭据管理器提供相同口令。
- 回环地址只限制网络范围，不能证明监听端口的是可信服务。连接错误的本机程序仍可能让它取得口令。每个服务只交付已绑定的一组材料，持有口令且能连接的进程都可以请求读取。共享口令不提供细粒度用户隔离。
- 即使连接已经建立，撤销组、更新依赖或修改来源后，后续读取仍需重新验证。已传输的材料无法收回。

## 通过 stdio 启动服务

服务从标准输入收请求，向标准输出写协议消息。请避免在读取函数里用 print 调试，否则日志会混入协议。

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
- 临时目录和环境变量隔离无法限制程序以当前用户身份读写文件、联网、派生进程或消耗资源。仅启动可信程序。stdio 模式不建立 HTTP 监听。

Java 中可以将启动过程类比为 ProcessBuilder 传入参数列表，将 async with 类比为 try-with-resources。MCP SDK 负责在进程管道上匹配请求与响应。

## 源码与验证

[mcp_io.py](../src/reporelay/mcp_io.py) 共用工具注册、会话初始化与调用逻辑。[mcp_http.py](../src/reporelay/mcp_http.py) 处理 URL 校验、独立鉴权、回环监听和 HTTP 传输。协议解析和连接生命周期交给 [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk)，详见 [传输协议](https://modelcontextprotocol.io/specification/2025-06-18/basic/transports)和[工具协议](https://modelcontextprotocol.io/specification/2025-06-18/server/tools)。

运行 `.venv/bin/python -m pytest tests/test_mcp_io.py tests/test_mcp_http.py`。HTTP 集成测试使用真实的临时回环端口，覆盖交接撤销、口令校验、Host 和 Origin 限制、代理隔离、重定向拒绝及调用失败时的错误脱敏。不需要模型密钥。
