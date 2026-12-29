# 用本机 HTTP 接口管理研究任务

假设编辑器插件要提交一个代码调查任务，但你希望自己决定什么时候让模型读取项目。Runtime API 可以把问题加入本地队列、查询状态或取消。**启动服务、入队和查询都不会启动模型。** 服务没有调用工具、编辑文件或执行 Shell 的接口。

## 先试一次入队与取消

在 RepoRelay 根目录运行 `uv sync`。以下示例在同一终端分段执行。只在可信本机使用，先确认端口空闲。示例中的项目分区为 `demo`，不会切换到其他环境。

```sh
export REPORELAY_RUNTIME_TOKEN="$(openssl rand -hex 32)"
.venv/bin/reporelay --env demo runtime --port 8766 &
relay_pid=$!
```

确认服务已在本机启动，监听端口确实属于刚启动的进程。下面的脚本只读取当前终端的临时口令，不把口令放在 URL、源文件或命令行参数中。

```sh
.venv/bin/python - <<'PY'
import os
import httpx

with httpx.Client(
    base_url="http://127.0.0.1:8766",
    headers={"Authorization": "Bearer " + os.environ["REPORELAY_RUNTIME_TOKEN"]},
    trust_env=False,
    follow_redirects=False,
    timeout=5,
) as client:
    request = client.post(
        "/v1/jobs",
        headers={"Idempotency-Key": "demo-inspect-01"},
        json={"question": "查找项目里的测试入口"},
    )
    request.raise_for_status()
    path = "/v1/jobs/" + request.json()["id"]
    print(client.get(path).raise_for_status().json())
    print(client.post(path + "/cancel").raise_for_status().json())
PY
```

第一次执行时，任务由 `queued` 转成 `cancelled`，尝试次数保持 0。再次运行相同脚本会拿到同一个已取消的任务。演示结束后停止服务并清理环境变量。

```sh
kill "$relay_pid"
wait "$relay_pid"
unset REPORELAY_RUNTIME_TOKEN relay_pid
```

需要真正处理任务时，请先在本地用 `reporelay --env demo jobs list` 查看队列，用 `reporelay --env demo jobs status ID` 核对具体问题。确认后另行运行 `reporelay --env demo jobs work`。这会尝试领取队首可用任务，可能调用付费 API。它不会按你最后查看的 ID 选择任务。已取消的任务不会被领取。请在执行前确认没有其他客户端继续插入待处理任务。

## 接口契约

服务始终监听 `127.0.0.1`，端口由启动命令指定。每次请求都要带唯一的 `Authorization: Bearer …` 请求头。启动时绑定项目根目录、用户配置和环境，客户端无法切换项目或指定新的工作区。资源 ID 是 32 位小写十六进制字符串。

| 方法和路径 | 输入 | 正常响应 |
| --- | --- | --- |
| `POST /v1/jobs` | JSON 对象只允许 `question`，并在请求头中提供 `Idempotency-Key` | 202，返回只含 `id` 的对象 |
| `GET /v1/jobs` | 无请求体 | 200，返回 `jobs` 数组，按入队顺序排列 |
| `GET /v1/jobs/{id}` | 无请求体 | 200，返回 `id`、`status`、`attempts` |
| `POST /v1/jobs/{id}/cancel` | 无请求体 | 200，返回当前状态，字段与单项查询相同 |

- 请求头 `Idempotency-Key` 由 1 到 128 个 ASCII 字符组成。首字符是字母或数字，其余可包含字母、数字、点、下划线和短横线。同键同问题复用任务，同键不同问题返回 409。此约束在同一项目分区内跨进程生效。提交后若网络超时，可用原键和原问题重新提交。
- 入队使用 `Content-Type: application/json` 和 UTF-8。问题须为非空文本，最长 48,000 字符。完整请求体最多 256 KiB，分块传输同样累计检查，读取时限 10 秒。不接受查询参数、压缩体、重复 JSON 键、额外字段或在空请求体接口发送数据。
- 状态只包含任务 ID、当前状态和尝试次数。HTTP 响应不返回问题、答案、原始异常、租约标识或项目路径。问题和结果仍会明文存入本机 SQLite。查询列表没有分页，适合小型队列。
- 错误响应只有 `error` 代码。常见状态为 400 输入无效、401 鉴权失败、403 来源不允许、404 未找到、405 方法不允许、408 读取超时、409 幂等冲突、413 请求过大、415 类型不符、421 Host 不匹配和 503 队列不可用。

## 设计边界

本机 Runtime 和 MCP 使用独立的 32 字节随机口令，均编码成 64 个十六进制字符。不要复用 OpenAI 密钥、MCP 口令或者把口令提交到仓库。服务只接受精确匹配的 Host，拒绝携带浏览器 Origin 或代理转发头的请求。客户端也应禁用环境代理和重定向。回环地址不能证明端口的所有者可信，共享口令也不提供多用户权限隔离。

入队与取消会更新任务数据库，工作区文件不会因此改变。执行中的任务被取消时，已提交的模型请求仍可能计费。取消会阻止旧执行者写回成功结果。详细状态见[任务租约与恢复](jobs.md)。

从 [runtime_http.py](../src/reporelay/runtime_http.py) 读入口、授权与响应字段，再看 [jobs.py](../src/reporelay/jobs.py) 中的 SQLite 事务。使用 Starlette 和 Uvicorn 接收 HTTP 请求，阻塞数据库操作放到工作线程，复用 CLI 的队列语义。运行 `.venv/bin/python -m pytest tests/test_runtime_http.py tests/test_jobs.py` 可在临时数据库和真实回环端口复核并发幂等、隔离、拒绝越权和取消，不需要模型凭据。
