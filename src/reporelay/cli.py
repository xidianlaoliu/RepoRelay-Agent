"""Terminal entry points. Only the operator can request external I/O or persistent changes."""

import argparse
import asyncio
import os
import sqlite3
import sys
from contextlib import asynccontextmanager, contextmanager
from functools import partial
from importlib.metadata import version
from pathlib import Path
from typing import NoReturn

from pydantic import ValidationError

from . import console, credentials, memory_cli
from .audit import Audit
from .briefing import Briefing, Topic, export
from .coding import Assistant
from .demo import tour
from .jobs import Jobs
from .limits import Limits, Run, Stopped
from .materials import PinnedContext, shell_bindings
from .privacy import encode, require_safe, terminal
from .project import Project, identifier
from .provider import OpenAIModel, ProviderError, arguments
from .team import plan_document, split, team, validate_plan


class Parser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        kwargs["allow_abbrev"] = False
        super().__init__(*args, **kwargs)

    def error(self, message: str) -> NoReturn:
        try:
            require_safe(message)
        except ValueError:
            message = "命令含有敏感数据，不显示原始参数"
        super().error(terminal(message))


def _model_options(p):
    p.add_argument("--model", help="模型名，默认取 OPENAI_MODEL")
    p.add_argument("--seconds", type=float, default=120, help="本次执行总时限")
    p.add_argument("--call-timeout", type=float, default=35)
    p.add_argument("--calls", type=int, default=12)
    p.add_argument("--tools", type=int, default=24)
    p.add_argument("--context", type=int, default=48000, help="动态输入字符数上限")
    p.add_argument("--tokens", type=int, help="启用逐轮官方计数，限制输入与输出用量")
    p.add_argument("--output", type=int, default=2048, help="单次生成词元上限")
    p.add_argument(
        "--stream", action="store_true", help="请求 SSE，前台 chat 显示实时进度和受限预览"
    )
    p.add_argument("--trace", action="store_true", help="向标准错误流输出无正文事件")


def parser():
    top = Parser(prog="reporelay", description="本地代码助手与可复核的项目记忆")
    top.add_argument("--version", action="version", version="%(prog)s " + version("reporelay"))
    top.add_argument("--root", type=Path, default=Path.cwd(), help="工作区根目录")
    top.add_argument("--state", type=Path, help="独立私有数据目录，默认遵循 XDG_STATE_HOME")
    top.add_argument(
        "--audit", action="store_true", help="在项目私有状态目录追加操作元数据，不保留正文"
    )
    top.add_argument("--profile", default="dev")
    top.add_argument("--env", default="local")
    top.add_argument("--semantic", type=Path, help="可信 ONNX 目录，默认只在本机做词法检索")
    top.add_argument("--rerank", type=Path, help="本机 Cross-Encoder 目录，重排前 16 项")
    top.add_argument(
        "--pgvector",
        action="store_true",
        help="使用 PostgreSQL 存储向量并计算余弦距离，需 --semantic",
    )
    top.add_argument("--redis", action="store_true", help="只缓存已过滤候选的名次，需 --semantic")
    top.add_argument("-p", "--prompt", help="只读单次聊天，等价于 chat QUESTION")
    commands = top.add_subparsers(dest="command")
    memory_cli.install(commands)
    auth = commands.add_parser("auth", help="检查凭据或以隐藏输入更新密钥")
    auth.add_argument("action", nargs="?", default="status", choices=["status", "set"])

    def add(name, help_text):
        return commands.add_parser(name, help=help_text, description=help_text)

    add("doctor", "查看环境，无需模型和网络")
    add("demo", "在临时工作区演示完整交接").add_argument("--handoff", action="store_true")
    chat = add("chat", "对话与工具调用。不传问题时进入交互终端")
    chat.add_argument("question", nargs="?")
    chat.add_argument("--session", help="单次对话指定会话后，最多保留八轮历史")
    skill_options = chat.add_mutually_exclusive_group()
    skill_options.add_argument(
        "--auto-skill", action="store_true", help="从当前项目按标题和描述匹配最多一项技能"
    )
    skill_options.add_argument("--skill", help="显式指定 skills/NAME/SKILL.md")
    chat.add_argument("--image", help="显式发送本地图片，请先检查画面内容")
    chat.add_argument("--consult", action="store_true", help="允许请求独立只读子任务")
    chat.add_argument("--mcp-http", metavar="URL", help="连接须经审批的本机 MCP HTTP 工具服务")
    chat.add_argument(
        "--mcp", nargs=argparse.REMAINDER, help="可信外部工具服务的程序与参数，必须最后给出"
    )
    skills = add("skill", "本地匹配项目技能，或将一次已完成的问答存为草稿").add_subparsers(
        dest="skill_action", required=True
    )
    skills.add_parser("match", help="查看匹配的技能名称").add_argument("question")
    save = skills.add_parser("save", help="从具名会话预览经验草稿")
    save.add_argument("name")
    save.add_argument("--session", required=True)
    save.add_argument("--apply", action="store_true", help="显示完整草稿并请求人工批准")
    plan = add("plan", "让模型产生结构化计划，不执行")
    plan.add_argument("goal")
    group = add("team", "读取并校验项目内计划 JSON，显式执行时可启用多个 Agent")
    group.add_argument("file")
    group.add_argument("--run", action="store_true", help="不加此选项只检查依赖，并不发出请求")
    group.add_argument("--parallel", type=int, default=3)
    group.add_argument(
        "--review", action="store_true", help="对研究和编辑结果增加独立的只读模型评审"
    )
    group.add_argument(
        "--rework",
        type=int,
        choices=(0, 1, 2),
        default=0,
        help="评审驳回后允许的返工次数，需 --review",
    )
    group.add_argument("--subplan", action="store_true", help="允许每个研究步骤生成一层只读子计划")
    group.add_argument("--checkpoint", help="按名称保留可恢复执行记录")
    group.add_argument("--retry", action="store_true", help="仅重试失败的只读步骤")
    for cmd in (chat, plan, group):
        cmd.add_argument(
            "--group",
            action="append",
            metavar="NAME@REV",
            help="附带指定版本完整交接组，每次调用及审批后复核",
        )
    for cmd in (chat, group):
        cmd.add_argument("--write", action="store_true", help="启用逐次人工审批的编辑和 Shell")
        cmd.add_argument("--recall", action="store_true", help="按问题补充本分区项目记忆")
        cmd.add_argument(
            "--shell-rule",
            action="append",
            nargs=2,
            metavar=("NAME@REV", "COMMAND"),
            help="为完整 Shell 命令绑定已发布规则组，可重复。启用后拒绝未登记的命令，仍须逐次审批",
        )
    ask = add("ask", "限定在授权交接内选取证据，默认本地预览")
    ask.add_argument("questions", nargs="+")
    ask.add_argument("--group", action="append", required=True, metavar="NAME@REV")
    ask.add_argument("--session")
    old = ask.add_mutually_exclusive_group()
    old.add_argument("--part", type=int, help="续接前一轮的第 N 问，从 1 开始")
    old.add_argument("--from-group", metavar="NAME@REV")
    ask.add_argument("--confirm", help="复用预览确认值")
    ask.add_argument("--budget", type=int, default=6000)
    ask.add_argument("--delivery", type=int, default=12000)
    ask.add_argument("--online", action="store_true", help="将问题及获准的交接材料按需发给模型")
    divide = add("split", "请求按原文拆问，拒绝改写")
    divide.add_argument("question")
    for cmd in (chat, plan, group, ask, divide):
        _model_options(cmd)
    session = add("session", "查看本机聊天记录和交接引用")
    session.add_argument("name")
    add("clear-session", "清空指定会话并使在途写回失效").add_argument("name")
    tree = add("tree", "列出工作区文件")
    tree.add_argument("path", nargs="?", default=".")
    tree.add_argument("--depth", type=int, default=2)
    read = add("read", "按行读取")
    read.add_argument("path")
    read.add_argument("--start", type=int, default=1)
    read.add_argument("--lines", type=int, default=200)
    search = add("search", "查找源码中的字面文本")
    search.add_argument("query")
    search.add_argument("--path", default=".")
    search.add_argument("--limit", type=int, default=30)
    add("outline", "列举 Python 定义").add_argument("path")
    edit = add("edit", "先看差异，指定 --apply 后仍需现场确认")
    edit.add_argument("path")
    edit.add_argument("--before", default="")
    edit.add_argument("--after", required=True)
    edit.add_argument("--apply", action="store_true")
    add("undo", "经确认后恢复一次文件编辑").add_argument("ticket")
    shell = add("shell", "人工批准后执行本机命令，非沙箱")
    shell.add_argument("script")
    shell.add_argument("--timeout", type=float, default=15)
    serve = add("serve", "以只读 MCP 提供一份指定版本的交接")
    serve.add_argument("group", metavar="NAME@REV")
    serve.add_argument("--budget", type=int, default=6000)
    serve.add_argument("--http-port", type=int, help="监听 127.0.0.1 的受保护 /mcp，默认使用 stdio")
    mcp = add("mcp", "连接可信 stdio 或本机 HTTP 服务，列出工具或明确调用")
    mcp.add_argument("--http", metavar="URL", help="连接本机 Streamable HTTP 服务")
    mcp.add_argument("--invoke", help="明确指定工具名，调用前显示参数并审批")
    mcp.add_argument("--args", default="{}", help="仅限 JSON 对象")
    mcp.add_argument("argv", nargs=argparse.REMAINDER)
    runtime = add("runtime", "在本机提供有独立口令的只读任务队列 HTTP API")
    runtime.add_argument("--port", type=int, required=True)
    jobs = add("jobs", "本地只读任务队列").add_subparsers(dest="job", required=True)
    enqueue = jobs.add_parser("add")
    enqueue.add_argument("question")
    enqueue.add_argument("--request")
    for name in ("status", "cancel"):
        jobs.add_parser(name).add_argument("id")
    jobs.add_parser("list")
    worker = jobs.add_parser("work")
    worker.add_argument("--lease", type=float, default=30)
    _model_options(worker)
    return top


def _emit(args, event, **fields):
    if args.audit_log:
        args.audit_log.emit(dict(event=event, **fields))


def _run(args):
    labels = {}

    def event(row):
        if args.audit_log:
            args.audit_log.emit(row)
        if args.trace:
            if "step" in row:
                alias = labels.setdefault(row["step"], len(labels) + 1)
                row = {**row, "step": alias}
            print(encode(row), file=sys.stderr, flush=True)

    return Run(
        Limits(
            args.seconds,
            args.call_timeout,
            args.calls,
            args.tools,
            args.context,
            args.output,
            args.tokens,
        ),
        event if args.trace or args.audit_log else None,
    )


@asynccontextmanager
async def _online(args):
    model = OpenAIModel(args.model, stream=args.stream)
    try:
        yield model
    finally:
        try:
            await model.close()
        except Exception:
            print("模型连接关闭失败，操作可能已成功，请检查回执。", file=sys.stderr)


async def _approval(args, name, detail):
    allowed = await console.approve(detail)
    _emit(args, "approval", name=name, ok=allowed)
    if not allowed:
        raise Stopped("approval_denied")


@contextmanager
def _effect(args, name):
    _emit(args, "effect_start", name=name)
    outcome = {"ok": True}
    try:
        yield outcome
    except BaseException:
        outcome["ok"] = False
        raise
    finally:
        _emit(args, "effect_end", name=name, ok=outcome["ok"])


@asynccontextmanager
async def _channel(args, argv, http=None):
    if http is None and argv is None:
        yield None
        return
    from .mcp_io import remote, remote_http, validate_http_url

    if http is not None:
        if argv:
            raise ValueError("MCP 只能选择一种连接方式")
        endpoint = validate_http_url(http)
        await _approval(
            args, "mcp_start", "连接本机 MCP HTTP 服务并提供该服务的独立口令\n" + endpoint
        )
        connection = remote_http(endpoint)
    else:
        if argv and argv[0] == "--":
            argv = argv[1:]
        if not argv:
            raise ValueError("请提供可信 MCP 服务的绝对路径和启动参数")
        await _approval(args, "mcp_start", "启动本机 MCP 进程（非沙箱）\n" + encode(argv))
        connection = remote(argv)
    with _effect(args, "mcp_start"):
        async with connection as channel:
            yield channel


async def _chat(project, args, pinned, shell_rules=None):
    if args.mcp and any(s.split("=", 1)[0] == "--shell-rule" for s in args.mcp):
        raise ValueError("--shell-rule 必须写在 --mcp 之前，避免被当作外部服务参数")
    if pinned and (not args.question or args.session):
        raise ValueError("指定交接组时请使用无会话的单次 chat 问题")
    if (args.mcp is not None or args.mcp_http is not None) and not args.write:
        raise ValueError("MCP 工具需要 --write 及逐次人工确认")
    async with _channel(args, args.mcp, args.mcp_http) as channel:

        async def submit(question, session):
            run = _run(args)
            try:
                async with _online(args) as model:
                    if args.stream and not args.trace and console.live_terminal():
                        model.display = partial(
                            console.stream_display,
                            preview=not (pinned or args.recall or args.consult or args.write),
                        )
                    agent = Assistant(
                        project,
                        model,
                        run,
                        approve=console.approve if args.write else None,
                        channel=channel,
                        recall=args.recall,
                        delegate=args.consult,
                        pinned=pinned,
                        shell_rules=shell_rules,
                    )
                    return await agent.chat(
                        question,
                        session=session,
                        skill_name=args.skill,
                        auto_skill=args.auto_skill,
                        image=args.image,
                    )
            finally:
                run.log("summary", **{k: v for k, v in run.summary().items() if k != "run"})

        if args.question is None:
            return await console.repl(project, submit, args.session or "default")
        return await submit(args.question, args.session)


async def _queue(project, args):
    queue = Jobs(project.db)
    match args.job:
        case "add":
            return {"id": queue.enqueue(args.question, request_id=args.request)}
        case "status":
            return queue.get(args.id)
        case "cancel":
            queue.cancel(args.id)
            return queue.get(args.id)
        case "list":
            return queue.list()
        case "work":
            run = _run(args)
            async with _online(args) as model:

                async def worker(q):
                    return await Assistant(project, model, run).chat(q, role="research")

                result = await queue.work_one(worker, lease=args.lease)
            return {"job": result, "usage": run.summary()}


async def _agent(project, args):
    pinned = None
    shell_rules = None
    if getattr(args, "shell_rule", None):
        if not args.write or getattr(args, "checkpoint", None):
            raise ValueError("--shell-rule 需要 --write，且不能复用 --checkpoint")
        shell_rules = {}
        for ref, command in args.shell_rule:
            if command in shell_rules:
                raise ValueError("同一命令只能绑定一个交接组，请将所需前提合并到该组")
            shell_rules[command] = memory_cli.parse_pins([ref]).popitem()
        shell_rules = shell_bindings(shell_rules)
    if args.command in {"chat", "plan", "team"} and args.group:
        if getattr(args, "recall", False) or getattr(args, "checkpoint", None):
            raise ValueError("--group 不与 --recall 或 --checkpoint 同用")
        pinned = PinnedContext(project, memory_cli.parse_pins(args.group))
    match args.command:
        case "chat":
            return await _chat(project, args, pinned, shell_rules)
        case "jobs":
            return await _queue(project, args)
        case "team":
            if args.rework and not args.review:
                raise ValueError("--rework 需要 --review")
            if args.checkpoint and (args.subplan or args.review):
                raise ValueError("子计划和自动评审暂不复用历史检查点")
            raw = project.workspace.source(args.file).decode("utf-8")
            plan = validate_plan(raw, pinned)
            if not args.run:
                return {"status": "checked", "plan": plan.model_dump()}
            if args.retry and not args.checkpoint:
                raise ValueError("--retry 需要 --checkpoint")
        case "ask":
            topic = Topic(args.session, args.part, args.from_group)
            query = Briefing(
                project,
                args.questions,
                memory_cli.parse_pins(args.group),
                topic=topic,
                budget=args.budget,
                delivery=args.delivery,
            )
            if not args.online:
                return query.preview()
    run = _run(args)
    try:
        async with _online(args) as model:
            match args.command:
                case "ask":
                    return await query.answer(model, run, args.confirm)
                case "plan":
                    return await plan_document(args.goal, model, run, pinned)
                case "team":
                    agent = Assistant(
                        project,
                        model,
                        run,
                        approve=console.approve if args.write else None,
                        recall=args.recall,
                        pinned=pinned,
                        shell_rules=shell_rules,
                    )
                    checkpoint = (
                        project.folder / ("task-" + identifier(args.checkpoint) + ".json")
                        if args.checkpoint
                        else None
                    )
                    out = await team(
                        agent,
                        plan,
                        parallel=args.parallel,
                        checkpoint=checkpoint,
                        retry=args.retry,
                        review=args.review,
                        rework=args.rework,
                        subplan=args.subplan,
                    )
                    return {
                        "status": "finished"
                        if all(r.status == "ok" for r in out.values())
                        else "partial",
                        "steps": {k: r.model_dump() for k, r in out.items()},
                        "usage": run.summary(),
                    }
                case "split":
                    return await split(args.question, model, run)
    finally:
        run.log("summary", **{k: v for k, v in run.summary().items() if k != "run"})


async def _ops(project, args):
    w = project.workspace
    match args.command:
        case "skill":
            from .skills import draft_skill, match_skill

            if args.skill_action == "match":
                return {"skill": match_skill(w, args.question)}
            text = draft_skill(project, args.session, args.name)
            target = f"skills/{args.name}/SKILL.md"
            if not args.apply:
                return {"path": target, "draft": text}
            await _approval(
                args, "skill_save", f"创建项目技能草稿（可能被 Git 跟踪） {target}\n{text}"
            )
            if draft_skill(project, args.session, args.name) != text:
                raise Stopped("skill_draft_changed")
            with _effect(args, "skill_save"):
                return w.create_skill(args.name, text)
        case "shell":
            await _approval(args, "shell", "执行本机命令（非沙箱）\n" + encode(args.script))
            with _effect(args, "shell") as outcome:
                output = await w.run(args.script, args.timeout)
                outcome["ok"] = output.startswith("exit=0\n")
                return output
        case "edit":
            patch = w.prepare(args.path, args.before, args.after)
            if not args.apply:
                return patch.diff
            await _approval(args, "edit", "批准文件修改\n" + patch.diff)
            with _effect(args, "edit"):
                return w.apply(patch)
        case "undo":
            identifier(args.ticket)
            await _approval(
                args, "undo", "恢复这次编辑，若当时是新建文件将删除该文件\n" + args.ticket
            )
            with _effect(args, "undo"):
                return w.restore(args.ticket)
        case "mcp":
            async with _channel(args, args.argv, args.http) as channel:
                if not args.invoke:
                    return await channel.list_tools()
                parameters = arguments(args.args)
                await _approval(
                    args, "mcp_invoke", "调用外部工具\n" + encode([args.invoke, parameters])
                )
                with _effect(args, "mcp_invoke"):
                    return await channel.invoke(args.invoke, parameters)
        case _:
            return await _agent(project, args)


def dispatch(args):
    if args.command == "auth":
        return credentials.configure(args.action)
    if args.command == "demo":
        return tour()
    p = Project(
        args.root,
        args.profile,
        args.env,
        state=args.state,
        readonly=args.command == "serve",
        model_dir=args.semantic,
        rerank_dir=args.rerank,
        postgres=args.pgvector,
        redis=args.redis,
    )
    args.audit_log = Audit(p.folder, args.command) if args.audit else None
    _emit(args, "command_start")
    status = "failed"
    try:
        result = _dispatch_project(p, args)
        status = "ok"
        if args.command == "shell" and not result.startswith("exit=0\n"):
            status = "failed"
        if isinstance(result, dict) and result.get("status") in (
            "partial",
            "abstained",
            "missing",
            "expired",
            "stale",
            "dropped",
        ):
            status = result["status"]
        if args.command == "jobs" and args.job == "work" and result.get("job"):
            status = result["job"]["status"]
        return result
    except (KeyboardInterrupt, EOFError, asyncio.CancelledError):
        status = "cancelled"
        raise
    except TimeoutError:
        status = "timeout"
        raise
    except Stopped as exc:
        status = "denied" if str(exc) == "approval_denied" else "stopped"
        raise
    finally:
        _emit(args, "command_end", status=status)


def _dispatch_project(p, args):
    if hasattr(args, "memory_action"):
        with p.evidence.batch():
            return args.memory_action(args, p.book, p.evidence)
    match args.command:
        case "doctor":
            return {
                "version": version("reporelay"),
                "python": sys.version.split()[0],
                "sqlite": sqlite3.sqlite_version,
                "environment": p.environment,
                "model": os.getenv("OPENAI_MODEL") or credentials.DEFAULT_MODEL,
                "has_key": bool(credentials.load()[1]),
            }
        case "runtime":
            from .runtime_http import serve_runtime

            return serve_runtime(p, args.port, audit=args.audit_log)
        case "serve":
            from .mcp_io import serve, serve_http

            pins = memory_cli.parse_pins([args.group])

            def reader():
                with _effect(args, "mcp_read"):
                    return export(p, pins, args.budget)

            if args.http_port is not None:
                return serve_http(reader, args.http_port)
            return serve(reader)
        case "tree":
            return p.workspace.browse(args.path, args.depth)
        case "read":
            return p.workspace.read(args.path, args.start, args.lines)
        case "search":
            return p.workspace.search(args.query, args.path, args.limit)
        case "outline":
            from .resources import outline

            return outline(p.workspace, args.path)
        case "session":
            return {c: vars(p.sessions.read(c, args.name)) for c in ("chat", "evidence")}
        case "clear-session":
            p.sessions.clear(args.name)
            return {"status": "cleared"}
        case _:
            return asyncio.run(_ops(p, args))


def main(argv: list[str] | None = None) -> int:
    top = parser()
    argv = list(sys.argv[1:] if argv is None else argv)
    try:
        args = top.parse_args(argv)
        require_safe(
            {
                k: v
                for k, v in vars(args).items()
                if k not in {"root", "state", "semantic", "rerank", "argv", "mcp"}
            }
        )
        if args.prompt is not None and args.command:
            top.error("-p 不能与其他命令同时使用")
        if not args.command:
            question = args.prompt
            argv = argv + ["chat"]
            args = top.parse_args(argv)
            args.question = question
        result = dispatch(args)
        if result is not None:
            console.print_output(result)
        if isinstance(result, dict):
            if result.get("status") in (
                "partial",
                "abstained",
                "stale",
                "missing",
                "expired",
                "dropped",
            ):
                return 1
            if isinstance(result.get("job"), dict) and result["job"]["status"] != "succeeded":
                return 1
        return 0
    except (KeyboardInterrupt, EOFError):
        return 130
    except ValidationError as exc:
        message = "参数无效 " + str(exc.error_count()) + " 处，请检查字段、类型和依赖关系"
    except (Stopped, ProviderError, ValueError) as exc:
        message = str(exc)
    except TimeoutError:
        message = "执行超时，结果可能未知，请核实后再决定是否重试"
    except (OSError, sqlite3.Error, ExceptionGroup, RecursionError) as exc:
        message = f"本机操作失败（{type(exc).__name__}）"
    try:
        require_safe(message)
    except ValueError:
        message = "操作未通过检查"
    print("RepoRelay · " + terminal(message), file=sys.stderr)
    return 2
