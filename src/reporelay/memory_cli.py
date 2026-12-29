"""Human-operated memory commands. The host owns output and evidence batching."""

import re

from .evidence import Evidence
from .memory import Notebook
from .privacy import require_safe


def _safe(data):
    require_safe(data)
    return data


def _delivery(rows):
    fields = ("key", "rev", "text", "expires", "group", "group_rev")
    return _safe([{key: row[key] for key in fields if key in row} for row in rows])


def parse_pins(values):
    pins = {}
    for value in values:
        name, _, rev = value.rpartition("@")
        if not name or not re.fullmatch("[1-9][0-9]{0,15}", rev) or name in pins:
            raise ValueError("请按 NAME@REV 指定不重复的交接组")
        pins[name] = int(rev)
    return pins


def _remember(args, book, evidence):
    token = None
    if args.file is not None:
        source = evidence.preview(args.file, heading=args.heading, symbol=args.symbol)
        if args.digest is None and args.token is None:
            return source
        if args.digest is not None and args.digest != source["file_digest"]:
            raise ValueError("文件摘要不匹配，请重新预览")
        if args.token is not None and args.token != source["token"]:
            raise ValueError("来源已变化，请重新预览")
        token = source["token"]
    elif any(v is not None for v in (args.heading, args.symbol, args.token, args.digest)):
        raise ValueError("请先用 --file 指定来源")
    rev = book.put(
        args.key,
        args.text,
        expected=args.expect,
        evidence=token,
        ttl=args.ttl,
        temporary=args.temporary,
        request_id=args.request,
    )
    return {"key": args.key, "rev": rev}


def _run(a, book: Notebook, evidence: Evidence):
    match a.memory_command:
        case "remember":
            return _remember(a, book, evidence)
        case "get":
            return book.get(a.key)
        case "history":
            return book.history(a.key)
        case "explain":
            row = book.at(a.key, a.at) if a.at is not None else book.get(a.key)
            if a.at is None and row["status"] == "ok" and row["evidence"]:
                row["source"] = evidence.locate(row["evidence"])
            return row
        case "memories":
            return [
                {k: v for k, v in row.items() if k not in ("text", "evidence")}
                for row in book.list_current()
            ]
        case "forget":
            rev = book.drop(a.key, expected=a.expect, request_id=a.request)
            return {"key": a.key, "rev": rev}
        case "restore":
            rev = book.restore(a.key, base=a.base, expected=a.expect, request_id=a.request)
            return {"key": a.key, "rev": rev}
        case "link" | "unlink":
            rev = book.connect(
                a.left, a.right, kind=a.kind, expected=a.expect, active=a.memory_command == "link"
            )
            return {"left": a.left, "right": a.right, "kind": a.kind, "rev": rev}
        case "links":
            return book.edges()
        case "brief":
            return _delivery(
                book.search(a.query, limit=a.limit, budget=a.budget, literal=a.literal)
            )
        case "discover":
            return _safe(book.discover(a.queries, limit=a.limit, literal=a.literal))
        case "compose":
            if a.token is None:
                return book.prepare(a.keys)
            rev = book.publish(a.name, a.keys, token=a.token, expected=a.expect)
            return {"group": a.name, "group_rev": rev}
        case "handoff":
            return _delivery(book.resolve(parse_pins(a.pins), budget=a.budget))
        case "retire":
            return {"group": a.name, "group_rev": book.withdraw(a.name, expected=a.expect)}
        case "catalog":
            return book.catalog()
        case "scan":
            return evidence.scan()
        case "accept":
            text, token = evidence.accept(a.key, a.digest)
            rev = book.put(a.key, text, evidence=token, expected=a.expect, request_id=a.request)
            return {"key": a.key, "rev": rev}
        case "section":
            return evidence.preview(a.file, heading=a.heading)
        case "symbol":
            return evidence.preview(a.file, symbol=a.name)
        case _:
            raise ValueError("未知的记忆命令")


def install(commands):
    def command(name, help_text, *fields, version=False, request=False):
        parser = commands.add_parser(
            name, help=help_text, description=help_text, allow_abbrev=False
        )
        parser.set_defaults(memory_command=name, memory_action=_run)
        for field in fields:
            parser.add_argument(field)
        if version:
            parser.add_argument(
                "--expect", required=True, type=int, help="预期当前版本，首次写入填 0"
            )
        if request:
            parser.add_argument("--request", help="分区内唯一的重试标识")
        return parser

    p = command(
        "remember", "保存事实，有文件时先预览再确认", "key", "text", version=True, request=True
    )
    p.add_argument("--ttl", type=int, help="有效秒数")
    p.add_argument("--temporary", action="store_true", help="临时覆盖已有事实，需提供 --ttl")
    p.add_argument("--file")
    selector = p.add_mutually_exclusive_group()
    selector.add_argument("--heading", action="append", help="按父标题到子标题依次传入")
    selector.add_argument("--symbol")
    confirmation = p.add_mutually_exclusive_group()
    confirmation.add_argument("--digest", help="已核对的文件摘要")
    confirmation.add_argument("--token", help="已核对的来源令牌")
    command("get", "本机查看当前事实", "key")
    command("forget", "删除该键各版正文和证据，保留版本号", "key", version=True, request=True)
    command("history", "本机查看修订历史", "key")
    p = command("explain", "定位当前来源或解释历史时点", "key")
    p.add_argument("--at", type=float, help="Unix 秒")
    p = command("restore", "确认恢复临时覆盖前的版本", "key", version=True, request=True)
    p.add_argument("--base", type=int, required=True)
    command("memories", "列举各键当前状态")
    for name, description in [("link", "建立或重绑依赖、互斥"), ("unlink", "停用关系")]:
        p = command(name, description, "left", "right", version=True)
        p.add_argument("--kind", choices=["requires", "excludes"], default="requires")
    command("links", "列举关系列表")
    brief = command("brief", "搜索事实并补齐前提", "query")
    brief.add_argument("--budget", type=int, default=4000)
    discover = command("discover", "按问题轮换推荐已发布的组")
    discover.add_argument("queries", nargs="+")
    for p in (brief, discover):
        p.add_argument("--limit", type=int, default=5)
        p.add_argument("--literal", action="store_true")
    p = command("compose", "预览成员或用 --token 确认发布", "name", version=True)
    p.add_argument("keys", nargs="+")
    p.add_argument("--token")
    p = command("handoff", "读取指定版本的完整交接组")
    p.add_argument("pins", nargs="+", metavar="NAME@REV")
    p.add_argument("--budget", type=int, default=6000)
    command("retire", "撤销交接组", "name", version=True)
    command("catalog", "列出未撤销交接组及版本")
    command("scan", "预览 pyproject.toml 中支持的配置")
    command("accept", "确认收录一项配置", "key", version=True, request=True).add_argument(
        "--digest", required=True
    )
    command("section", "预览 Markdown 标题路径", "file").add_argument("heading", nargs="+")
    command("symbol", "预览 Python 函数或类方法", "file", "name")
