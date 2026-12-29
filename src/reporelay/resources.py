"""Explicit project resource readers. No imports or execution of project code."""

import ast
import base64
import re
from io import BytesIO
from pathlib import Path

from .workspace import Workspace

_IMAGE_TYPES = {".png": "PNG", ".jpeg": "JPEG", ".jpg": "JPEG", ".webp": "WEBP"}


def _text(workspace: Workspace, path: str, limit: int) -> str:
    data = workspace.source(path)
    if len(data) > limit or b"\0" in data:
        raise ValueError(f"仅支持不超过 {limit} 字节的 UTF-8 文本")
    return data.decode("utf-8-sig")


def skill(workspace: Workspace, name: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", name):
        raise ValueError("技能名称无效")
    text = _text(workspace, f"skills/{name}/SKILL.md", 32 * 1024)
    if not text.strip():
        raise ValueError("技能内容为空")
    return text


def _dimensions(width: int, height: int) -> None:
    if min(width, height) < 1 or width * height > 4_000_000 or max(width, height) > 8192:
        raise ValueError("图片尺寸超出限制")


def _webp_header(data: bytes) -> None:
    # Pillow constructs libwebp's animation decoder at open time. Bound its canvas first.
    if len(data) < 30 or data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        raise ValueError("WebP 文件头无效")
    kind = data[12:16]
    if kind == b"VP8X":
        if data[20] & 2:
            raise ValueError("不允许动画或多帧图片")
        _dimensions(
            int.from_bytes(data[24:27], "little") + 1, int.from_bytes(data[27:30], "little") + 1
        )
    elif kind == b"VP8L":
        bits = int.from_bytes(data[21:25], "little")
        _dimensions((bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1)
    elif kind == b"VP8 ":
        _dimensions(
            int.from_bytes(data[26:28], "little") & 0x3FFF,
            int.from_bytes(data[28:30], "little") & 0x3FFF,
        )
    else:
        raise ValueError("不支持的 WebP 数据块")


def image_url(workspace: Workspace, path: str) -> str:
    from PIL import Image, ImageOps

    kind = _IMAGE_TYPES.get(Path(path).suffix.lower())
    if not kind:
        raise ValueError("仅支持 PNG、JPEG、WebP 图片")
    data = workspace.source(path)
    if len(data) > 2 * 1024 * 1024:
        raise ValueError("图片文件超过 2 MiB")
    if kind == "WEBP":
        _webp_header(data)
    try:
        with Image.open(BytesIO(data), formats=[kind]) as header:
            _dimensions(*header.size)
            if getattr(header, "n_frames", 1) != 1 or getattr(header, "is_animated", False):
                raise ValueError("不允许动画或多帧图片")
            header.verify()
        with Image.open(BytesIO(data), formats=[kind]) as source:
            source.load()
            pixels = ImageOps.exif_transpose(source).convert("RGBA")
            pixels.info.clear()
            output = BytesIO()
            pixels.save(output, format="PNG")
    except (OSError, SyntaxError, Image.DecompressionBombError, OverflowError) as exc:
        raise ValueError("图片格式无效或数据损坏") from exc
    if output.tell() > 4 * 1024 * 1024:
        raise ValueError("重编码后图片超过 4 MiB")
    return "data:image/png;base64," + base64.b64encode(output.getvalue()).decode("ascii")


def outline(workspace: Workspace, path: str) -> str:
    if Path(path).suffix.lower() not in {".py", ".pyi"}:
        raise ValueError("只支持 Python 源文件")
    text = _text(workspace, path, 256 * 1024)
    try:
        tree = ast.parse(text)
    except (RecursionError, SyntaxError) as exc:
        raise ValueError(f"无法解析 Python 文件，行号 {getattr(exc, 'lineno', None)}") from exc

    lines = []
    total = 0
    pending = [(tree, "", False)]
    while pending:
        node, prefix, in_class = pending.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            name = prefix + node.name
            kind = "method" if in_class else "function"
            in_class = isinstance(node, ast.ClassDef)
            if in_class:
                kind = "class"
            elif isinstance(node, ast.AsyncFunctionDef):
                kind = "async " + kind
            line = f"{node.lineno} {kind} {name}"
            total += len(line) + 1
            if total > 16000:
                lines.append("…符号列表已截断")
                break
            lines.append(line)
            prefix = name + "."
        pending.extend(
            (child, prefix, in_class) for child in reversed(list(ast.iter_child_nodes(node)))
        )
    return "\n".join(lines) or "未找到函数或类"
