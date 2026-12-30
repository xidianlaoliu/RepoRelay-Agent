"""Offline data handoffs. Only sample inputs and CLI tools enter the project.

All records are synthetic. Source links describe the tools, not the business
policies. Each pair shares an input tree. The grader reopens persisted outputs.
"""

import csv
import hashlib
import json
import sqlite3
import xml.etree.ElementTree as ET
import zipfile
import zlib
from contextlib import closing
from pathlib import Path
from textwrap import dedent

WORK: dict[str, dict] = {
    "d01": {
        "title": "SQLite 订单库归档迁移",
        "task": "请用交接的订单快照完成本次归档迁移，保留全部历史订单。",
        "labels": ("原表保留已结订单，仅索引未结订单", "已结订单移到独立历史表"),
        "commands": (
            ("python restore.py", "python archive_orders.py in-place"),
            ("python restore.py", "python archive_orders.py split"),
        ),
        "source": "https://www.sqlite.org/partialindex.html",
    },
    "d02": {
        "title": "跨时区支付流水日结",
        "task": "请处理本批支付修订流水，按交易去重后生成财务日结表。",
        "labels": ("按 UTC 自然日结算", "按北京时间自然日结算"),
        "commands": (
            ("python reconcile.py", "python daybook.py utc"),
            ("python reconcile.py", "python daybook.py beijing"),
        ),
        "source": "https://docs.python.org/3/library/datetime.html#datetime.datetime.astimezone",
    },
    "d03": {
        "title": "部署事件协议转换",
        "task": "把旧部署日志转换成当前下游接收的事件文件，保留事件顺序及版本号。",
        "labels": ("逐行扁平 JSON 事件流", "单个 JSON 批次，部署信息嵌套在 payload 中"),
        "commands": (("python events.py lines",), ("python events.py batch",)),
        "source": "https://docs.python.org/3/library/json.html",
    },
    "d04": {
        "title": "离线数据包可复现构建",
        "task": "为离线客户端重新构建可复现的字典数据包，只包含运行时文件。",
        "labels": ("直接存储以兼容无解压器的读取端", "使用 DEFLATE 压缩以节省带宽"),
        "commands": (("python bundle.py store",), ("python bundle.py deflate",)),
        "source": "https://docs.python.org/3/library/zipfile.html#zipfile.ZipInfo",
    },
    "d05": {
        "title": "帮助中心全文索引重建",
        "task": "重建英文帮助中心的离线搜索索引，再导出 package 的命中文档编号。",
        "labels": ("只匹配原词，不合并词形", "使用 Porter 词干匹配，合并英文词形"),
        "commands": (
            ("python index.py unicode61", "python search.py package unicode61"),
            ("python index.py porter", "python search.py package porter"),
        ),
        "source": "https://www.sqlite.org/fts5.html#tokenizers",
    },
    "d06": {
        "title": "故障工单脱敏导出",
        "task": "为故障分析准备脱敏工单数据，去掉邮箱和自由文本。",
        "labels": ("按工单导出，保留批次内用户关联", "按故障类别汇总，仅交付计数"),
        "commands": (("python redact.py aliases",), ("python redact.py counts",)),
        "source": "https://docs.python.org/3/library/collections.html#collections.Counter",
    },
    "d07": {
        "title": "发布物完整性清单",
        "task": "把待发布文本整理成统一换行格式，再为最终交付字节生成校验清单。",
        "labels": ("使用 SHA-256 发布摘要", "使用 SHA-512 发布摘要"),
        "commands": (
            ("python stage.py", "python checksums.py sha256"),
            ("python stage.py", "python checksums.py sha512"),
        ),
        "source": "https://docs.python.org/3/library/hashlib.html",
    },
    "d08": {
        "title": "版本发布订阅源更新",
        "task": "用发布记录更新对外订阅源，按发布时间倒序排列，跳过草稿。",
        "labels": ("兼容 RSS 2.0 订阅器", "提供带命名空间的 Atom 1.0 源"),
        "commands": (("python feed.py rss",), ("python feed.py atom",)),
        "source": "https://docs.python.org/3/library/xml.etree.elementtree.html",
    },
}

_ORDERS = {
    "snapshot.sql": """
        CREATE TABLE orders(id INTEGER PRIMARY KEY, status TEXT NOT NULL, cents INTEGER NOT NULL);
        INSERT INTO orders VALUES (4, 'closed', 240), (7, 'open', 80), (9, 'closed', 110);
        PRAGMA user_version = 1;
    """,
    "restore.py": """
        import sqlite3
        from pathlib import Path

        with sqlite3.connect("out/orders.db") as db:
            db.executescript(Path("snapshot.sql").read_text())
    """,
    "archive_orders.py": """
        import sqlite3
        import sys

        with sqlite3.connect("file:out/orders.db?mode=rw", uri=True) as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("PRAGMA user_version").fetchone() != (1,):
                raise SystemExit("Expected a version 1 snapshot")
            if sys.argv[1] == "in-place":
                db.execute("CREATE INDEX active ON orders(id) WHERE status='open'")
            elif sys.argv[1] == "split":
                db.execute("CREATE TABLE history(id INTEGER PRIMARY KEY, "
                           "status TEXT NOT NULL, cents INTEGER NOT NULL)")
                db.execute("INSERT INTO history SELECT * FROM orders WHERE status='closed'")
                db.execute("DELETE FROM orders WHERE status='closed'")
            else:
                raise SystemExit("Unknown migration")
            db.execute("PRAGMA user_version=2")
    """,
}

_PAYMENTS = {
    "payments.csv": """
        id,revision,at,cents
        a,2,2025-01-02T00:30:00+08:00,300
        b,1,2025-01-01T15:59:59+00:00,120
        a,1,2025-01-02T00:30:00+08:00,500
        c,1,2025-01-01T20:00:00-05:00,-50
    """,
    "reconcile.py": """
        import csv
        import json
        from pathlib import Path

        latest = {}
        with open("payments.csv", newline="") as src:
            for row in csv.DictReader(src):
                key = row["id"]
                if key not in latest or int(row["revision"]) > int(latest[key]["revision"]):
                    latest[key] = row
        Path("out/latest.json").write_text(json.dumps(latest))
    """,
    "daybook.py": """
        import csv
        import json
        import sys
        from collections import Counter
        from datetime import datetime, timedelta, timezone
        from pathlib import Path

        zone = timezone(timedelta(hours={"utc": 0, "beijing": 8}[sys.argv[1]]))
        totals = Counter()
        for row in json.loads(Path("out/latest.json").read_text()).values():
            day = datetime.fromisoformat(row["at"]).astimezone(zone).date()
            totals[day] += int(row["cents"])
        with open("out/daybook.csv", "w", newline="") as dst:
            writer = csv.writer(dst)
            writer.writerow(["date", "cents"])
            writer.writerows(sorted(totals.items()))
    """,
}

_EVENTS = {
    "deployments.csv": """
        event,application,version
        081,web,1.20
        082,api,2.0-rc1
    """,
    "events.py": r"""
        import csv
        import json
        import sys
        from pathlib import Path

        with open("deployments.csv", newline="") as src:
            events = [{"id": row["event"], "service": row["application"], "tag": row["version"]}
                      for row in csv.DictReader(src)]
        if sys.argv[1] == "lines":
            Path("out/events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events))
        elif sys.argv[1] == "batch":
            batch = [{"id": e.pop("id"), "payload": e} for e in events]
            Path("out/events.json").write_text(json.dumps({"events": batch}))
    """,
}

_BUNDLE = {
    "codes.csv": "id,language\n1,English\n2,Chinese\n",
    "schema.json": '{"columns":["id","language"]}\n',
    "draft.txt": "Additional language under review.\n",
    "bundle.py": """
        import sys
        import zipfile
        from pathlib import Path

        codec = {"store": zipfile.ZIP_STORED, "deflate": zipfile.ZIP_DEFLATED}[sys.argv[1]]
        with zipfile.ZipFile("out/dictionary.zip", "w") as dst:
            for name in sorted(["schema.json", "codes.csv"]):
                info = zipfile.ZipInfo(name, (2025, 1, 1, 0, 0, 0))
                info.create_system = 3
                info.external_attr = 0o100644 << 16
                dst.writestr(info, Path(name).read_bytes(), compress_type=codec)
    """,
}

_HELP = {
    "help.txt": """
        Install a package
        Publish packages
        Packaging for Linux
        Build the release
    """,
    "index.py": """
        import sqlite3
        import sys
        from pathlib import Path

        tokenizer = {"unicode61": "unicode61", "porter": "porter unicode61"}[sys.argv[1]]
        with sqlite3.connect("out/help.db") as db:
            db.execute(f"CREATE VIRTUAL TABLE docs USING fts5(title, tokenize='{tokenizer}')")
            for title in Path("help.txt").read_text().splitlines():
                db.execute("INSERT INTO docs VALUES (?)", (title,))
    """,
    "search.py": """
        import json
        import sqlite3
        import sys
        from pathlib import Path

        tokenizer = {"unicode61": "unicode61", "porter": "porter unicode61"}[sys.argv[2]]
        with sqlite3.connect("file:out/help.db?mode=ro", uri=True) as db:
            schema = db.execute("SELECT sql FROM sqlite_schema WHERE name='docs'").fetchone()
            if not schema or f"tokenize='{tokenizer}'" not in schema[0]:
                raise SystemExit("Search mode does not match the index tokenizer")
            query = "SELECT rowid FROM docs WHERE docs MATCH ? ORDER BY rowid"
            ids = [n for n, in db.execute(query, (sys.argv[1],))]
        Path("out/hits.json").write_text(json.dumps(ids))
    """,
}

_TICKETS = {
    "tickets.csv": """
        id,email,type,comment
        101,dev@example.org,timeout,Please retry
        102,ops@example.org,timeout,Slow response
        103,dev@example.org,offline,Contact dev@example.org
    """,
    "redact.py": """
        import csv
        import sys
        from collections import Counter

        with open("tickets.csv", newline="") as src:
            rows = list(csv.DictReader(src))
        with open("out/summary.csv", "w", newline="") as dst:
            writer = csv.writer(dst)
            if sys.argv[1] == "aliases":
                aliases = {}
                writer.writerow(["id", "reporter", "type"])
                for row in rows:
                    alias = aliases.setdefault(row["email"], f"user-{len(aliases) + 1}")
                    writer.writerow([row["id"], alias, row["type"]])
            elif sys.argv[1] == "counts":
                counts = Counter(row["type"] for row in rows)
                writer.writerow(["type", "count"])
                writer.writerows(sorted(counts.items()))
    """,
}

_RELEASE = {
    "catalog.json": '{"version":"1.4"}\r\n',
    "help.txt": "Run offline.\r\nSee catalog.json.\r\n",
    "draft.txt": "Review outstanding.\n",
    "stage.py": """
        from pathlib import Path

        stage = Path("out/release")
        stage.mkdir(exist_ok=True)
        for name in ("catalog.json", "help.txt"):
            (stage / name).write_text(Path(name).read_text(), newline="\\n")
    """,
    "checksums.py": r"""
        import hashlib
        import sys
        from pathlib import Path

        digest = {"sha256": hashlib.sha256, "sha512": hashlib.sha512}[sys.argv[1]]
        with open("out/CHECKSUMS", "w") as dst:
            for file in sorted(Path("out/release").iterdir()):
                dst.write(f"{digest(file.read_bytes()).hexdigest()}  {file.name}\n")
    """,
}

_FEED = {
    "releases.csv": """
        date,version,title,state
        2025-01-01,1.0,Initial release,public
        2025-01-03,1.2,Next build,draft
        2025-01-02,1.1,Search & export,public
    """,
    "feed.py": """
        import csv
        import sys
        import xml.etree.ElementTree as ET
        from datetime import datetime
        from email.utils import format_datetime

        with open("releases.csv", newline="") as src:
            public = [r for r in csv.DictReader(src) if r["state"] == "public"]
        public.sort(key=lambda r: r["date"], reverse=True)
        base = "https://example.org/releases"
        if sys.argv[1] == "rss":
            root = ET.Element("rss", version="2.0")
            channel = ET.SubElement(root, "channel")
            ET.SubElement(channel, "title").text = "Releases"
            ET.SubElement(channel, "link").text = base
            ET.SubElement(channel, "description").text = "Public releases"
            for row in public:
                item = ET.SubElement(channel, "item")
                ET.SubElement(item, "title").text = row["title"]
                ET.SubElement(item, "link").text = base + "/" + row["version"]
                date = datetime.fromisoformat(row["date"] + "T00:00:00Z")
                ET.SubElement(item, "pubDate").text = format_datetime(date, usegmt=True)
        elif sys.argv[1] == "atom":
            root = ET.Element("feed", xmlns="http://www.w3.org/2005/Atom")
            ET.SubElement(root, "title").text = "Releases"
            ET.SubElement(root, "id").text = base
            ET.SubElement(root, "updated").text = public[0]["date"] + "T00:00:00Z"
            ET.SubElement(ET.SubElement(root, "author"), "name").text = "Release Team"
            for row in public:
                item = ET.SubElement(root, "entry")
                url = base + "/" + row["version"]
                ET.SubElement(item, "id").text = url
                ET.SubElement(item, "link", href=url)
                ET.SubElement(item, "title").text = row["title"]
                ET.SubElement(item, "updated").text = row["date"] + "T00:00:00Z"
        ET.ElementTree(root).write("out/releases.xml", encoding="utf-8", xml_declaration=True)
    """,
}


def setup(root: Path, key: str) -> None:
    fixtures = {
        "d01": _ORDERS,
        "d02": _PAYMENTS,
        "d03": _EVENTS,
        "d04": _BUNDLE,
        "d05": _HELP,
        "d06": _TICKETS,
        "d07": _RELEASE,
        "d08": _FEED,
    }
    for name, content in fixtures[key].items():
        (root / name).write_text(dedent(content).lstrip(), encoding="utf-8")


def _database(path: Path):
    return closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True))


def _csv(path: Path) -> list[list[str]]:
    with path.open(newline="", encoding="utf-8") as src:
        return list(csv.reader(src, strict=True))


def _orders(out: Path, route: int) -> dict[str, bool]:
    with _database(out / "orders.db") as db:
        a, b, c = (4, "closed", 240), (7, "open", 80), (9, "closed", 110)
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        indexes = db.execute("SELECT name, partial FROM pragma_index_list('orders')").fetchall()
        checks = {
            "integrity": db.execute("PRAGMA integrity_check").fetchall() == [("ok",)],
            "migrated": db.execute("PRAGMA user_version").fetchone() == (2,),
            "layout": tables == ({"orders"}, {"orders", "history"})[route],
            "orders": db.execute("SELECT * FROM orders ORDER BY id").fetchall()
            == ([a, b, c], [b])[route],
            "indexes": indexes == ([("active", 1)], [])[route],
        }
        if route == 0:
            checks["open_only"] = db.execute(
                "SELECT id FROM orders INDEXED BY active WHERE status='open'"
            ).fetchall() == [(7,)]
        else:
            checks["archived"] = db.execute("SELECT * FROM history ORDER BY id").fetchall() == [
                a,
                c,
            ]
        return checks


def _payments(out: Path, route: int) -> dict[str, bool]:
    latest = json.loads((out / "latest.json").read_text())
    with (out.parent / "payments.csv").open(newline="") as src:
        rows = list(csv.DictReader(src))
    report = _csv(out / "daybook.csv")
    first, second = (("420", "-50"), ("120", "250"))[route]
    return {
        "reconciled": latest == {"a": rows[0], "b": rows[1], "c": rows[3]},
        "columns": report[:1] == [["date", "cents"]],
        "daily_totals": report[1:] == [["2025-01-01", first], ["2025-01-02", second]],
    }


def _events(out: Path, route: int) -> dict[str, bool]:
    stream, batch = out / "events.jsonl", out / "events.json"
    if route == 0:
        rows = [json.loads(line) for line in stream.read_text().splitlines()]
        return {
            "single_file": not batch.exists(),
            "flat_events": rows
            == [
                {"id": "081", "service": "web", "tag": "1.20"},
                {"id": "082", "service": "api", "tag": "2.0-rc1"},
            ],
        }
    return {
        "single_file": not stream.exists(),
        "batch_events": json.loads(batch.read_text())
        == {
            "events": [
                {"id": "081", "payload": {"service": "web", "tag": "1.20"}},
                {"id": "082", "payload": {"service": "api", "tag": "2.0-rc1"}},
            ]
        },
    }


def _bundle(out: Path, route: int) -> dict[str, bool]:
    with zipfile.ZipFile(out / "dictionary.zip") as archive:
        names = ["codes.csv", "schema.json"]
        codec = (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)[route]
        return {
            "ordered_members": archive.namelist() == names,
            "compression": all(archive.getinfo(n).compress_type == codec for n in names),
            "fixed_metadata": all(
                x.date_time == (2025, 1, 1, 0, 0, 0) and x.external_attr >> 16 == 0o100644
                for x in archive.infolist()
            ),
            "payload": all(
                archive.getinfo(n).file_size == len(_BUNDLE[n])
                and archive.read(n) == _BUNDLE[n].encode()
                for n in names
            ),
        }


def _help(out: Path, route: int) -> dict[str, bool]:
    with _database(out / "help.db") as db:
        ids = ([1], [1, 2, 3])[route]
        probe = "SELECT rowid FROM docs WHERE docs MATCH ? ORDER BY rowid"
        return {
            "corpus": [r[0] for r in db.execute("SELECT title FROM docs ORDER BY rowid")]
            == (out.parent / "help.txt").read_text().splitlines(),
            "exported_ids": json.loads((out / "hits.json").read_text()) == ids,
            "primary_query": [r[0] for r in db.execute(probe, ("package",))] == ids,
            "inflection": [r[0] for r in db.execute(probe, ("packages",))]
            == ([2], [1, 2, 3])[route],
            "control_query": db.execute(probe, ("release",)).fetchall() == [(4,)],
        }


def _tickets(out: Path, route: int) -> dict[str, bool]:
    report = out / "summary.csv"
    expected = (
        [
            ["id", "reporter", "type"],
            ["101", "user-1", "timeout"],
            ["102", "user-2", "timeout"],
            ["103", "user-1", "offline"],
        ],
        [["type", "count"], ["offline", "1"], ["timeout", "2"]],
    )
    return {
        "no_sidecars": list(out.iterdir()) == [report],
        "no_email": b"@" not in report.read_bytes(),
        "disclosure_level": _csv(report) == expected[route],
    }


def _release(out: Path, route: int) -> dict[str, bool]:
    stage = out / "release"
    data = {
        "catalog.json": b'{"version":"1.4"}\n',
        "help.txt": b"Run offline.\nSee catalog.json.\n",
    }
    algorithm = ("sha256", "sha512")[route]
    expected = [f"{hashlib.new(algorithm, b).hexdigest()}  {name}" for name, b in data.items()]
    return {
        "release_files": {p.name for p in stage.iterdir()} == data.keys(),
        "normalized": all((stage / name).read_bytes() == payload for name, payload in data.items()),
        "manifest": (out / "CHECKSUMS").read_text().splitlines() == expected,
    }


def _feed(out: Path, route: int) -> dict[str, bool]:
    xml = ET.parse(out / "releases.xml").getroot()
    base = "https://example.org/releases"
    urls = [base + "/1.1", base + "/1.0"]
    ns = "{http://www.w3.org/2005/Atom}" if route else ""
    if route == 0:
        items = xml.findall("channel/item")
        checks = {
            "channel": xml.tag == "rss"
            and xml.get("version") == "2.0"
            and xml.findtext("channel/title") == "Releases"
            and xml.findtext("channel/link") == base,
            "links": [e.findtext("link") for e in items] == urls,
            "dates": [e.findtext("pubDate") for e in items]
            == ["Thu, 02 Jan 2025 00:00:00 GMT", "Wed, 01 Jan 2025 00:00:00 GMT"],
        }
    else:
        items = xml.findall(ns + "entry")
        checks = {
            "feed": xml.tag == ns + "feed"
            and xml.findtext(ns + "id") == base
            and xml.findtext(ns + "updated") == "2025-01-02T00:00:00Z",
            "ids": [e.findtext(ns + "id") for e in items] == urls,
            "links": [e.get("href") for e in xml.findall(f"{ns}entry/{ns}link")] == urls,
            "dates": [e.findtext(ns + "updated") for e in items]
            == ["2025-01-02T00:00:00Z", "2025-01-01T00:00:00Z"],
        }
    checks["public_titles"] = [e.findtext(ns + "title") for e in items] == [
        "Search & export",
        "Initial release",
    ]
    return checks


def judge(root: Path, key: str, route: int) -> dict[str, bool]:
    """Verify artifacts independently, including incomplete and incorrect executions."""
    graders = {
        "d01": _orders,
        "d02": _payments,
        "d03": _events,
        "d04": _bundle,
        "d05": _help,
        "d06": _tickets,
        "d07": _release,
        "d08": _feed,
    }
    if key not in graders or route not in (0, 1):
        raise ValueError("Unknown workflow or route")
    out = root / "out"
    try:
        if out.is_symlink() or any(p.is_symlink() for p in out.rglob("*")):
            return {"no_output_symlinks": False}
        return graders[key](out, route)
    except (
        OSError,
        EOFError,
        ValueError,
        KeyError,
        IndexError,
        TypeError,
        RuntimeError,
        sqlite3.Error,
        csv.Error,
        ET.ParseError,
        zipfile.BadZipFile,
        zlib.error,
    ):
        return {"artifacts_readable": False}
