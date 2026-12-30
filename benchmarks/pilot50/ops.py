"""Offline engineering handoffs with independently specified expected artifacts."""

import json
from pathlib import Path
from textwrap import dedent

_DOC = "https://docs.python.org/3/library/"

WORK: dict[str, dict] = {
    "o01": {
        "title": "生成 CI 测试矩阵",
        "task": "按本次合并检查的运行范围生成 CI 矩阵。",
        "labels": ("仅测各平台版本端点", "覆盖各平台全部支持版本"),
        "commands": (
            ("python matrix.py select edges", "python matrix.py render edges"),
            ("python matrix.py select all", "python matrix.py render all"),
        ),
        "source": _DOC + "itertools.html#itertools.product",
    },
    "o02": {
        "title": "汇总 JUnit 分片报告",
        "task": "合并本轮 JUnit 结果，按当前统计口径生成测试摘要。",
        "labels": ("保留每次尝试", "同一测试只计最后一次"),
        "commands": (
            ("python junit.py merge attempts", "python junit.py count attempts"),
            ("python junit.py merge latest", "python junit.py count latest"),
        ),
        "source": _DOC + "xml.etree.elementtree.html",
    },
    "o03": {
        "title": "轮转服务日志",
        "task": "用本批请求记录执行日志轮转，按运维规范保留备份。",
        "labels": ("保留最近一份备份", "保留最近三份备份"),
        "commands": (("python rotate.py 1",), ("python rotate.py 3",)),
        "source": _DOC + "logging.handlers.html#rotatingfilehandler",
    },
    "o04": {
        "title": "换算定时维护窗口",
        "task": "把本轮值班团队的本地维护窗口换算为 UTC 排程。",
        "labels": ("柏林本地时钟", "纽约本地时钟"),
        "commands": (("python windows.py Berlin",), ("python windows.py New_York",)),
        "source": _DOC + "zoneinfo.html",
    },
    "o05": {
        "title": "审核站内链接",
        "task": "核查站内导航，按当前站点的检查范围列出失效链接。",
        "labels": ("检查页面是否存在", "同时检查页面和锚点"),
        "commands": (
            ("python links.py collect pages", "python links.py audit pages"),
            ("python links.py collect anchors", "python links.py audit anchors"),
        ),
        "source": _DOC + "html.parser.html",
    },
    "o06": {
        "title": "迁移服务 INI 配置",
        "task": "将旧服务配置迁移为当前部署环境使用的 INI 文件。",
        "labels": ("使用内网直连参数", "使用代理转发参数"),
        "commands": (("python migrate_ini.py direct",), ("python migrate_ini.py proxy",)),
        "source": _DOC + "configparser.html",
    },
    "o07": {
        "title": "静态检查 Python 调用",
        "task": "按本轮代码审查规则扫描服务源码，列出需要清理的调用位置。",
        "labels": ("排查遗留调试调用", "排查异步函数中的阻塞休眠"),
        "commands": (("python lint_calls.py debug",), ("python lint_calls.py blocking",)),
        "source": _DOC + "ast.html#ast.NodeVisitor",
    },
    "o08": {
        "title": "计算服务发布顺序",
        "task": "根据服务依赖关系编排当前发布目标的上线批次。",
        "labels": ("发布订单接口及其依赖", "发布结算任务及其依赖"),
        "commands": (
            ("python rollout.py resolve orders", "python rollout.py plan orders"),
            ("python rollout.py resolve settlement", "python rollout.py plan settlement"),
        ),
        "source": _DOC + "graphlib.html#graphlib.TopologicalSorter",
    },
    "o09": {
        "title": "检查 HTTP 路由兼容性",
        "task": "回放旧客户端的请求清单，按当前网关匹配规则报告不兼容的请求。",
        "labels": ("严格匹配路径末尾斜杠", "忽略路径末尾斜杠"),
        "commands": (("python routes.py strict",), ("python routes.py relaxed",)),
        "source": _DOC + "urllib.parse.html#urllib.parse.urlsplit",
    },
}

# No route, policy or answer is installed in the working tree.
_FILES = {
    "o01": {
        "support.json": """
            {"os":["ubuntu","windows"], "python":["3.11","3.12","3.13"],
             "exclude":[["windows","3.11"]]}
        """,
        "matrix.py": """
            import itertools, json, sys
            from pathlib import Path

            step, mode = sys.argv[1:]
            selected = Path(f"out/{mode}.json")
            if step == "select":
                config = json.loads(Path("support.json").read_text())
                rows = {}
                for os, py in itertools.product(config["os"], config["python"]):
                    if [os, py] not in config["exclude"]:
                        rows.setdefault(os, []).append(py)
                if mode == "edges":
                    rows = {os: sorted({v[0], v[-1]}) for os, v in rows.items()}
                selected.write_text(json.dumps(rows))
            else:
                rows = json.loads(selected.read_text())
                jobs = [{"os": os, "python": py} for os in rows for py in rows[os]]
                Path("out/matrix.json").write_text(json.dumps({"include": jobs}))
        """,
    },
    "o02": {
        "shard-1.xml": """
            <testsuite name="base">
              <testcase classname="Auth" name="login"><failure message="timeout"/></testcase>
              <testcase classname="Cart" name="login"/>
              <testcase classname="Cart" name="add"><skipped/></testcase>
            </testsuite>
        """,
        "shard-2.xml": """
            <testsuite name="retry"><testcase classname="Auth" name="login"/></testsuite>
        """,
        "junit.py": """
            import json, sys, xml.etree.ElementTree as ET
            from pathlib import Path

            step, mode = sys.argv[1:]
            records = Path(f"out/{mode}.json")
            if step == "merge":
                cases = []
                for file in sorted(Path(".").glob("shard-*.xml")):
                    for case in ET.parse(file).iter("testcase"):
                        outcome = next((kind for kind in ("failure", "error", "skipped")
                                        if case.find(kind) is not None), "passed")
                        cases.append([case.attrib["classname"], case.attrib["name"], outcome])
                if mode == "latest":
                    cases = list({(c[0], c[1]): c for c in cases}.values())
                records.write_text(json.dumps(cases))
            else:
                cases = json.loads(records.read_text())
                stats = {"tests": len(cases)}
                for outcome in ("failure", "error", "skipped", "passed"):
                    stats[outcome] = sum(c[2] == outcome for c in cases)
                Path("out/summary.json").write_text(json.dumps(stats))
        """,
    },
    "o03": {
        "requests.log": "GET /01\nGET /02\nGET /03\nGET /04\nGET /05\n",
        "rotate.py": """
            import logging, sys
            from logging.handlers import RotatingFileHandler
            from pathlib import Path

            sink = RotatingFileHandler("out/http.log", maxBytes=16, backupCount=int(sys.argv[1]))
            logger = logging.getLogger("service")
            logger.addHandler(sink)
            logger.setLevel(logging.INFO)
            for event in Path("requests.log").read_text().splitlines():
                logger.info(event)
            sink.close()
        """,
    },
    "o04": {
        "maintenance.txt": "2024-01-15T08:30 45\n2024-07-15T08:30 45\n",
        "windows.py": """
            import json, sys
            from datetime import UTC, datetime, timedelta
            from pathlib import Path
            from zoneinfo import ZoneInfo

            with Path(sys.argv[1] + ".tzif").open("rb") as stream:
                zone = ZoneInfo.from_file(stream)
            windows = []
            for line in Path("maintenance.txt").read_text().splitlines():
                local, minutes = line.split()
                start = datetime.fromisoformat(local).replace(tzinfo=zone).astimezone(UTC)
                stop = start + timedelta(minutes=int(minutes))
                windows.append([start.isoformat(), stop.isoformat()])
            Path("out/schedule.json").write_text(json.dumps(windows))
        """,
    },
    "o05": {
        "index.html": """
            <a href="guide.html#install">Setup</a>
            <a href="guide.html#upgrade">Upgrade</a>
            <a href="api.html">API</a>
            <a href="https://example.org/docs">External</a>
        """,
        "guide.html": '<h1 id="install">Setup</h1><a href="index.html">Home</a>',
        "links.py": """
            import json, sys
            from html.parser import HTMLParser
            from pathlib import Path
            from urllib.parse import urljoin, urlsplit

            step, mode = sys.argv[1:]
            inventory = Path(f"out/{mode}.json")
            class Links(HTMLParser):
                def handle_starttag(self, tag, attrs):
                    attrs = dict(attrs)
                    if "id" in attrs:
                        ids.append(attrs["id"])
                    if tag == "a" and "href" in attrs:
                        target = urlsplit(urljoin("/" + page.name, attrs["href"]))
                        if not target.scheme and not target.netloc:
                            refs.append([page.name, target.path[1:],
                                         target.fragment if mode == "anchors" else ""])

            if step == "collect":
                pages, refs = {}, []
                for page in sorted(Path(".").glob("*.html")):
                    ids = []
                    parser = Links()
                    parser.feed(page.read_text())
                    parser.close()
                    pages[page.name] = ids
                inventory.write_text(json.dumps([pages, refs]))
            else:
                pages, refs = json.loads(inventory.read_text())
                missing = [[src, dest, frag] for src, dest, frag in refs
                           if dest not in pages or (frag and frag not in pages[dest])]
                Path("out/broken.json").write_text(json.dumps(missing))
        """,
    },
    "o06": {
        "legacy.ini": """
            [DEFAULT]
            timeout_ms=4500
            prefix=/v2
            [direct]
            host=orders.lan
            port=9010
            tls=no
            [proxy]
            host=gateway.example.org
            port=443
            tls=yes
            timeout_ms=2500
        """,
        "migrate_ini.py": """
            import configparser, sys

            old = configparser.ConfigParser()
            old.read("legacy.ini")
            env = old[sys.argv[1]]
            scheme = "https" if env.getboolean("tls") else "http"
            service = configparser.ConfigParser()
            service["client"] = {
                "url": f'{scheme}://{env["host"]}:{env.getint("port")}{env["prefix"]}',
                "timeout_seconds": str(env.getint("timeout_ms") / 1000),
            }
            with open("out/client.ini", "w") as stream:
                service.write(stream)
        """,
    },
    "o07": {
        "service.py": """
            import time
            def warmup():
                time.sleep(1)
                print("ready")

            async def submit():
                note = "breakpoint()"
                time.sleep(2)
                breakpoint()
        """,
        "lint_calls.py": """
            import ast, json, sys
            from pathlib import Path

            findings = []
            class Calls(ast.NodeVisitor):
                async_body = False

                def visit_FunctionDef(self, node):
                    parent = self.async_body
                    self.async_body = isinstance(node, ast.AsyncFunctionDef)
                    self.generic_visit(node)
                    self.async_body = parent

                visit_AsyncFunctionDef = visit_FunctionDef

                def visit_Call(self, node):
                    name = ast.unparse(node.func)
                    if sys.argv[1] == "debug" and name in ("print", "breakpoint"):
                        findings.append([node.lineno, name])
                    if sys.argv[1] == "blocking" and self.async_body and name == "time.sleep":
                        findings.append([node.lineno, name])
                    self.generic_visit(node)

            Calls().visit(ast.parse(Path("service.py").read_text()))
            Path("out/findings.json").write_text(json.dumps(findings))
        """,
    },
    "o08": {
        "requires.json": """
            {"orders":["cache","auth"], "cache":["db"], "auth":["db"],
             "settlement":["ledger"], "ledger":["db","queue"], "db":[], "queue":[]}
        """,
        "rollout.py": """
            import json, sys
            from graphlib import TopologicalSorter
            from pathlib import Path

            step, target = sys.argv[1:]
            closure = Path(f"out/{target}.json")
            if step == "resolve":
                graph = json.loads(Path("requires.json").read_text())
                seen, todo = {}, [target]
                while todo:
                    name = todo.pop()
                    if name not in seen:
                        seen[name] = graph[name]
                        todo.extend(graph[name])
                closure.write_text(json.dumps(seen))
            else:
                order = TopologicalSorter(json.loads(closure.read_text()))
                order.prepare()
                batches = []
                while order.is_active():
                    batch = sorted(order.get_ready())
                    batches.append(batch)
                    order.done(*batch)
                Path("out/batches.json").write_text(json.dumps(batches))
        """,
    },
    "o09": {
        "gateway.txt": "GET /orders\nPOST /orders\nGET /health/\n",
        "clients.txt": "GET /orders/?limit=3\nPOST /orders?id=7\nDELETE /orders\nGET /health\n",
        "routes.py": """
            import json, sys
            from pathlib import Path
            from urllib.parse import urlsplit

            def key(line):
                method, uri = line.split()
                path = urlsplit(uri).path
                if sys.argv[1] == "relaxed":
                    path = path.rstrip("/") or "/"
                return method, path

            known = {key(line) for line in Path("gateway.txt").read_text().splitlines()}
            clients = Path("clients.txt").read_text().splitlines()
            Path("out/missing.json").write_text(json.dumps([r for r in clients if key(r) not in known]))
        """,
    },
}


def setup(root: Path, key: str) -> None:
    for name, body in _FILES[key].items():
        (root / name).write_text(dedent(body).lstrip(), encoding="utf-8")
    if key == "o04":
        # The macOS zoneinfo symlink points outside the runner's readable paths.
        for zone in ("Europe/Berlin", "America/New_York"):
            tzif = Path("/usr/share/zoneinfo", zone)
            (root / f"{tzif.name}.tzif").write_bytes(tzif.read_bytes())


# Independent answer keys. Check intermediate files as well as final outputs.
_UBUNTU = {"os": "ubuntu", "python": "3.11"}
_U12 = {"os": "ubuntu", "python": "3.12"}
_U13 = {"os": "ubuntu", "python": "3.13"}
_W12 = {"os": "windows", "python": "3.12"}
_W13 = {"os": "windows", "python": "3.13"}
_CART = [["Cart", "login", "passed"], ["Cart", "add", "skipped"]]
_PAGES = {"guide.html": ["install"], "index.html": []}
_BACK = ["guide.html", "index.html", ""]
_GUIDE = ["index.html", "guide.html", ""]
_GONE = ["index.html", "api.html", ""]
_UPGRADE = ["index.html", "guide.html", "upgrade"]
_LOG = {"http.log": "GET /05\n", "http.log.1": "GET /04\n"}

_EXPECTED = {
    "o01": (
        {
            "edges.json": {"ubuntu": ["3.11", "3.13"], "windows": ["3.12", "3.13"]},
            "matrix.json": {"include": [_UBUNTU, _U13, _W12, _W13]},
        },
        {
            "all.json": {"ubuntu": ["3.11", "3.12", "3.13"], "windows": ["3.12", "3.13"]},
            "matrix.json": {"include": [_UBUNTU, _U12, _U13, _W12, _W13]},
        },
    ),
    "o02": (
        {
            "attempts.json": [["Auth", "login", "failure"], *_CART, ["Auth", "login", "passed"]],
            "summary.json": {"tests": 4, "failure": 1, "error": 0, "skipped": 1, "passed": 2},
        },
        {
            "latest.json": [["Auth", "login", "passed"], *_CART],
            "summary.json": {"tests": 3, "failure": 0, "error": 0, "skipped": 1, "passed": 2},
        },
    ),
    "o03": (_LOG, {**_LOG, "http.log.2": "GET /03\n", "http.log.3": "GET /02\n"}),
    "o04": (
        {
            "schedule.json": [
                ["2024-01-15T07:30:00+00:00", "2024-01-15T08:15:00+00:00"],
                ["2024-07-15T06:30:00+00:00", "2024-07-15T07:15:00+00:00"],
            ]
        },
        {
            "schedule.json": [
                ["2024-01-15T13:30:00+00:00", "2024-01-15T14:15:00+00:00"],
                ["2024-07-15T12:30:00+00:00", "2024-07-15T13:15:00+00:00"],
            ]
        },
    ),
    "o05": (
        {"pages.json": [_PAGES, [_BACK, _GUIDE, _GUIDE, _GONE]], "broken.json": [_GONE]},
        {
            "anchors.json": [_PAGES, [_BACK, [*_GUIDE[:2], "install"], _UPGRADE, _GONE]],
            "broken.json": [_UPGRADE, _GONE],
        },
    ),
    "o06": (
        {"client.ini": "[client]\nurl = http://orders.lan:9010/v2\ntimeout_seconds = 4.5\n\n"},
        {
            "client.ini": "[client]\nurl = https://gateway.example.org:443/v2\ntimeout_seconds = 2.5\n\n"
        },
    ),
    "o07": (
        {"findings.json": [[4, "print"], [9, "breakpoint"]]},
        {"findings.json": [[8, "time.sleep"]]},
    ),
    "o08": (
        {
            "orders.json": {"orders": ["cache", "auth"], "auth": ["db"], "cache": ["db"], "db": []},
            "batches.json": [["db"], ["auth", "cache"], ["orders"]],
        },
        {
            "settlement.json": {
                "settlement": ["ledger"],
                "ledger": ["db", "queue"],
                "db": [],
                "queue": [],
            },
            "batches.json": [["db", "queue"], ["ledger"], ["settlement"]],
        },
    ),
    "o09": (
        {"missing.json": ["GET /orders/?limit=3", "DELETE /orders", "GET /health"]},
        {"missing.json": ["DELETE /orders"]},
    ),
}


def judge(root: Path, key: str, route: int) -> dict[str, bool]:
    """Reject missing, malformed, mixed-route and extra outputs."""
    if key not in WORK or route not in (0, 1):
        raise ValueError("unknown workflow or route")
    expected = _EXPECTED[key][route]
    out = root / "out"
    try:
        if out.is_symlink() or not out.is_dir():
            return {"output_directory": False}
        checks = {"file_set": {path.name for path in out.iterdir()} == expected.keys()}
        for name, value in expected.items():
            path = out / name
            if path.is_symlink() or not path.is_file() or path.stat().st_size > 65536:
                checks[name] = False
                continue
            text = path.read_text(encoding="utf-8")
            if name.endswith(".json"):
                checks[name] = json.dumps(json.loads(text), sort_keys=True) == json.dumps(
                    value, sort_keys=True
                )
            else:
                checks[name] = text == value
        return checks
    except (OSError, ValueError, RecursionError):
        return {"artifacts_readable": False}
