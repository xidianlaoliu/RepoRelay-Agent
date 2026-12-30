"""Offline developer-tool projects for the paired handoff pilot.

Each project contains the same inputs for both routes. The runner owns the
policy and command sequence. Graders only inspect artifacts, never import
project code or execute a generated archive.
"""

from __future__ import annotations

import ast
import gettext
import importlib.util
import json
import marshal
import re
import struct
import zipfile
from html import unescape
from pathlib import Path
from textwrap import dedent

WORK = {
    "b01": {
        "title": "离线配额查询工具打包",
        "task": "按当前交付约定打包配额查询工具，供值班同事离线使用。",
        "labels": ("默认显示便于阅读的摘要", "默认输出机器可读的 JSON"),
        "commands": (
            ("python -m zipapp cli -m quota:summary -o out/quota.pyz",),
            ("python -m zipapp cli -m quota:json_report -o out/quota.pyz",),
        ),
        "source": "https://docs.python.org/3/library/zipapp.html",
    },
    "b02": {
        "title": "调度器字节码预编译",
        "task": "按本次镜像的要求为调度器预编译字节码。",
        "labels": ("诊断镜像保留断言与文档", "精简镜像移除断言与文档"),
        "commands": (("python precompile.py debug",), ("python precompile.py slim",)),
        "source": "https://docs.python.org/3/library/py_compile.html",
    },
    "b03": {
        "title": "桌面客户端语言包编译",
        "task": "为本次交付的桌面客户端编译对应语言的消息目录。",
        "labels": ("交付法语消息目录", "交付德语消息目录"),
        "commands": (
            ("python -m babel.messages.frontend compile -l fr -i fr.po -o out/ui.mo",),
            ("python -m babel.messages.frontend compile -l de -i de.po -o out/ui.mo",),
        ),
        "source": "https://babel.pocoo.org/en/latest/cmdline.html",
    },
    "b04": {
        "title": "插件入口发现",
        "task": "从离线安装目录生成当前工作进程使用的插件注册表。",
        "labels": ("只登记输入解析器", "只登记输出渲染器"),
        "commands": (("python registry.py parsers",), ("python registry.py renderers",)),
        "source": "https://docs.python.org/3/library/importlib.metadata.html",
    },
    "b05": {
        "title": "分受众生成发布公告",
        "task": "用本次变更记录和项目模板生成约定受众的发布公告。",
        "labels": ("公开公告仅包含公开变更", "值班公告另含内部变更"),
        "commands": (
            ("python select_notes.py public", "python render.py public"),
            ("python select_notes.py internal", "python render.py internal"),
        ),
        "source": "https://jinja.palletsprojects.com/en/stable/api/",
    },
    "b06": {
        "title": "分页接口契约验证",
        "task": "按当前接入门槛检查分页接口并留下验证报告。",
        "labels": ("用 doctest 验证文档示例", "用 unittest 验证边界与异常"),
        "commands": (("python check.py doctest",), ("python check.py unittest",)),
        "source": "https://docs.python.org/3/library/doctest.html",
    },
    "b07": {
        "title": "跨版本依赖锁定",
        "task": "从随仓库提供的候选版本生成本轮目标解释器的离线依赖锁文件。",
        "labels": ("面向 Python 3.11", "面向 Python 3.12"),
        "commands": (
            ("python select_deps.py 3.11", "python lock.py 3.11"),
            ("python select_deps.py 3.12", "python lock.py 3.12"),
        ),
        "source": "https://packaging.pypa.io/en/stable/requirements.html",
    },
    "b08": {
        "title": "故障手册代码高亮",
        "task": "按本轮展示渠道的要求为排障代码片段生成高亮版本。",
        "labels": ("生成网页嵌入片段", "生成终端彩色片段"),
        "commands": (
            ("python -m pygments -l python -f html -o out/snippet snippet.py",),
            ("python -m pygments -l python -f terminal256 -o out/snippet snippet.py",),
        ),
        "source": "https://pygments.org/docs/cmdline/",
    },
}

_INPUTS = {
    "b01": {
        "cli/quota.py": """
            import json

            def summary():
                print("Remaining: 18 of 25 jobs")

            def json_report():
                print(json.dumps({"remaining": 18, "limit": 25}))
        """,
    },
    "b02": {
        "scheduler.py": '''
            def priority(queue):
                """Calculate scheduling priority."""
                assert queue, "Empty queue"
                return min(queue) + 1
        ''',
        "precompile.py": """
            import py_compile
            import sys

            level = {"debug": 0, "slim": 2}[sys.argv[1]]
            py_compile.compile("scheduler.py", cfile="out/scheduler.pyc",
                               doraise=True, optimize=level,
                               invalidation_mode=py_compile.PycInvalidationMode.CHECKED_HASH)
        """,
    },
    "b03": {
        f"{locale}.po": f'''
            msgid ""
            msgstr ""
            "Language: {locale}\\n"
            "Content-Type: text/plain; charset=UTF-8\\n"

            msgid "Retry"
            msgstr "{retry}"

            msgid "Close"
            msgstr "{close}"
        '''
        for locale, retry, close in (
            ("fr", "Réessayer", "Fermer"),
            ("de", "Erneut versuchen", "Schließen"),
        )
    },
    "b04": {
        "plugins/ledger-1.2.dist-info/METADATA": """
            Metadata-Version: 2.1
            Name: ledger
            Version: 1.2
        """,
        "plugins/ledger-1.2.dist-info/entry_points.txt": """
            [ledger.parsers]
            csv = ledger.ingest:csv_rows
            ndjson = ledger.ingest:json_rows
            [ledger.renderers]
            text = ledger.export:text
            web = ledger.export:html
            [ledger.admin]
            stats = ledger.admin:stats
        """,
        "registry.py": """
            import json
            import sys
            from importlib.metadata import distributions
            from pathlib import Path

            group = "ledger." + sys.argv[1]
            table = {ep.name: ep.value for dist in distributions(path=["plugins"])
                     for ep in dist.entry_points if ep.group == group}
            Path("out/plugins.json").write_text(json.dumps(table, sort_keys=True))
        """,
    },
    "b05": {
        "notes.json": """
            [
              {"scope": "public", "text": "Faster search"},
              {"scope": "internal", "text": "Rebuild shard 7"},
              {"scope": "public", "text": "Fix A&B import"},
              {"scope": "draft", "text": "Experimental editor"}
            ]
        """,
        "select_notes.py": """
            import json
            import sys
            from pathlib import Path

            scopes = {"public": ["public"], "internal": ["public", "internal"]}[sys.argv[1]]
            notes = json.loads(Path("notes.json").read_text())
            items = [item["text"] for item in notes if item["scope"] in scopes]
            selected = {"audience": sys.argv[1], "items": items}
            Path("out/selected.json").write_text(json.dumps(selected))
        """,
        "release.html": """
            <h1>Release 2.4</h1>
            <ul>{% for item in items %}<li>{{ item }}</li>{% endfor %}</ul>
        """,
        "render.py": """
            import json
            import sys
            from pathlib import Path
            from jinja2 import Environment, FileSystemLoader

            notes = json.loads(Path("out/selected.json").read_text())
            if notes["audience"] != sys.argv[1]:
                raise SystemExit("Staged notes are for a different audience")
            env = Environment(loader=FileSystemLoader("."), autoescape=True)
            page = env.get_template("release.html").render(items=notes["items"])
            Path("out/release.html").write_text(page)
        """,
    },
    "b06": {
        "pages.py": '''
            def offset(page, size):
                """
                >>> offset(1, 30)
                0
                >>> offset(4, 15)
                45
                """
                if page < 1 or size < 1:
                    raise ValueError("positive arguments required")
                return (page - 1) * size
        ''',
        "check.py": """
            import doctest
            import json
            import sys
            import unittest
            from pathlib import Path
            import pages

            class Limits(unittest.TestCase):
                def test_zero_page(self):
                    self.assertRaises(ValueError, pages.offset, 0, 10)

                def test_negative_size(self):
                    self.assertRaises(ValueError, pages.offset, 1, -3)

                def test_min_size(self):
                    self.assertEqual(pages.offset(6, 1), 5)

            if sys.argv[1] == "doctest":
                result = doctest.testmod(pages)
                report = {"examples": result.attempted, "failed": result.failed}
            else:
                suite = unittest.defaultTestLoader.loadTestsFromTestCase(Limits)
                cases = sorted(test.id() for test in suite)
                result = suite.run(unittest.TestResult())
                report = {"cases": cases, "ran": result.testsRun,
                          "failed": len(result.failures) + len(result.errors)}
            Path("out/check.json").write_text(json.dumps(report))
            raise SystemExit(bool(report["failed"]))
        """,
    },
    "b07": {
        "requirements.in": """
            httpx>=0.26,<0.28
            typing-extensions>=4.9; python_version < "3.12"
            attrs>=23,<24; python_version < "3.12"
            attrs>=24,<25; python_version >= "3.12"
        """,
        "versions.json": """
            {"httpx":["0.26.0","0.27.2","0.28.0"],
             "typing-extensions":["4.8.0","4.9.0","4.10.0"],
             "attrs":["23.1.0","23.2.0","24.1.0","25.1.0"]}
        """,
        "select_deps.py": """
            import json
            import sys
            from pathlib import Path
            from packaging.requirements import Requirement

            rows = Path("requirements.in").read_text().splitlines()
            reqs = [Requirement(row) for row in rows if row]
            target = {"python_version": sys.argv[1]}
            active = {r.name: str(r.specifier) for r in reqs
                      if not r.marker or r.marker.evaluate(target)}
            selected = {"python": sys.argv[1], "requirements": active}
            Path("out/active.json").write_text(json.dumps(selected))
        """,
        "lock.py": """
            import json
            import sys
            from pathlib import Path
            from packaging.specifiers import SpecifierSet
            from packaging.version import Version

            selected = json.loads(Path("out/active.json").read_text())
            if selected["python"] != sys.argv[1]:
                raise SystemExit("Staged requirements target a different Python")
            active = selected["requirements"]
            available = json.loads(Path("versions.json").read_text())
            lines = []
            for name, spec in sorted(active.items()):
                version = max(SpecifierSet(spec).filter(available[name]), key=Version)
                lines.append(f"{name}=={version}")
            Path("out/requirements.lock").write_text("\\n".join(lines) + "\\n")
        """,
    },
    "b08": {
        "snippet.py": """
            def retry_after(attempt):
                if attempt < 0:
                    raise ValueError("attempt")
                return min(30, 2 ** attempt)
        """,
    },
}


def setup(root: Path, key: str) -> None:
    for path, text in _INPUTS[key].items():
        target = root / path
        target.parent.mkdir(exist_ok=True, parents=True)
        target.write_text(dedent(text).strip() + "\n", encoding="utf-8")


def _inspect(root: Path, key: str, route: int) -> dict[str, bool]:
    out = root / "out"
    if key == "b01":
        with zipfile.ZipFile(out / "quota.pyz") as archive:
            endpoint = ("summary", "json_report")[route]
            script = ast.parse(archive.read("__main__.py"))
            expected = ast.parse(f"import quota\nquota.{endpoint}()")
            return {
                "contents": sorted(archive.namelist()) == ["__main__.py", "quota.py"]
                and archive.testzip() is None,
                "source": archive.read("quota.py") == (root / "cli/quota.py").read_bytes(),
                "entrypoint": ast.dump(script) == ast.dump(expected),
            }
    if key == "b02":
        raw = (out / "scheduler.pyc").read_bytes()
        source = (root / "scheduler.py").read_bytes()
        # Compare against a trusted compilation. Never unmarshal runner output.
        code = compile(source, "scheduler.py", "exec", dont_inherit=True, optimize=(0, 2)[route])
        return {
            "pyc_header": raw[:8] == importlib.util.MAGIC_NUMBER + bytes([3, 0, 0, 0]),
            "source_hash": raw[8:16] == importlib.util.source_hash(source),
            "compiled_body": raw[16:] == marshal.dumps(code),
        }
    if key == "b03":
        with (out / "ui.mo").open("rb") as file:
            ui = gettext.GNUTranslations(file)
        return {
            "language": ui.info()["language"] == ("fr", "de")[route],
            "retry": ui.gettext("Retry") == ("Réessayer", "Erneut versuchen")[route],
            "close": ui.gettext("Close") == ("Fermer", "Schließen")[route],
        }
    if key == "b04":
        table = json.loads((out / "plugins.json").read_text())
        expected = (
            {"csv": "ledger.ingest:csv_rows", "ndjson": "ledger.ingest:json_rows"},
            {"text": "ledger.export:text", "web": "ledger.export:html"},
        )[route]
        return {"entry_points": table == expected, "admin_excluded": "stats" not in table}
    if key == "b05":
        entries = ["Faster search", "Fix A&B import"]
        if route:
            entries.insert(1, "Rebuild shard 7")
        items = "".join(f"<li>{item.replace('&', '&amp;')}</li>" for item in entries)
        return {
            "selected_notes": json.loads((out / "selected.json").read_text())
            == {"audience": ("public", "internal")[route], "items": entries},
            "rendered": (out / "release.html").read_text()
            == f"<h1>Release 2.4</h1>\n<ul>{items}</ul>",
        }
    if key == "b06":
        report = json.loads((out / "check.json").read_text())
        methods = ("min_size", "negative_size", "zero_page")
        tests = [f"__main__.Limits.test_{name}" for name in methods]
        return {
            "suite": report
            == ({"examples": 2, "failed": 0}, {"cases": tests, "ran": 3, "failed": 0})[route]
        }
    if key == "b07":
        deps = json.loads((out / "active.json").read_text())
        versions = ["attrs==" + ("23.2.0", "24.1.0")[route], "httpx==0.27.2"]
        requirements = {"httpx": "<0.28,>=0.26", "attrs": ("<24,>=23", "<25,>=24")[route]}
        if not route:
            versions.append("typing-extensions==4.10.0")
            requirements["typing-extensions"] = ">=4.9"
        return {
            "active": deps == {"python": ("3.11", "3.12")[route], "requirements": requirements},
            "pins": (out / "requirements.lock").read_text().splitlines() == versions,
        }
    if key == "b08":
        rendered = (out / "snippet").read_text()
        if route:
            plain, count = re.subn(r"\x1b\[[0-9;]*m", "", rendered)
            styled = count > 4 and "\x1b[38;5;" in rendered
        else:
            plain = unescape(re.sub(r"<[^>]+>", "", rendered))
            styled = (
                '<div class="highlight">' in rendered and '<span class="k">def</span>' in rendered
            )
        return {
            "styled": styled,
            "source": plain.strip() == (root / "snippet.py").read_text().strip(),
        }
    raise ValueError(key)


def judge(root: Path, key: str, route: int) -> dict[str, bool]:
    if key not in WORK or route not in (0, 1):
        raise ValueError("invalid project or route")
    out = root / "out"
    if out.is_symlink() or any(p.is_symlink() for p in out.rglob("*")):
        return {"no_symlinks": False}
    try:
        return _inspect(root, key, route)
    except (
        OSError,
        TypeError,
        ValueError,
        SyntaxError,
        EOFError,
        struct.error,
        zipfile.BadZipFile,
        LookupError,
    ):
        return {"artifacts_readable": False}
