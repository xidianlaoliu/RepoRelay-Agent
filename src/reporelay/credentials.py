"""Read one private credential without executing shell syntax or scanning the workspace."""

import os
import re
import stat
import tempfile
from pathlib import Path

from pydantic import SecretStr

DEFAULT_MODEL = "gpt-6-luna"


def location() -> Path:
    return Path.home() / ".config" / "reporelay" / "openai.env"


def _check(value: str) -> SecretStr:
    if not re.fullmatch(r"sk-[A-Za-z0-9_.-]{12,508}", value):
        raise ValueError("OpenAI 凭据格式无效，请用 reporelay auth set 重新设置")
    return SecretStr(value)


def _directory(folder: Path) -> None:
    meta = folder.lstat()
    if not stat.S_ISDIR(meta.st_mode) or meta.st_uid != os.getuid() or meta.st_mode & 0o077:
        raise ValueError("凭据目录须由当前用户独占，权限为 700")


def _check_file(meta: os.stat_result) -> None:
    if not (
        stat.S_ISREG(meta.st_mode)
        and meta.st_uid == os.getuid()
        and meta.st_nlink == 1
        and not meta.st_mode & 0o077
    ):
        raise ValueError("凭据文件须为本人独占的普通文件，权限为 600")


def load() -> tuple[str, SecretStr | None]:
    env = os.environ.get("OPENAI_API_KEY")
    if env:
        return "environment", _check(env.strip())
    path = location()
    if not path.parent.exists():
        return "missing", None
    _directory(path.parent)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return "missing", None
    with os.fdopen(fd, "rb") as file:
        _check_file(os.fstat(fd))
        raw = file.read(1025)
    if len(raw) > 1024 or not raw.isascii():
        raise ValueError("凭据配置格式错误")
    line = raw.decode("ascii").strip()
    prefix = "OPENAI_API_KEY="
    if not line or line == prefix:
        return "missing", None
    if not line.startswith(prefix):
        raise ValueError("配置只允许 OPENAI_API_KEY 一行")
    return "private_file", _check(line.removeprefix(prefix))


def save(value: str) -> None:
    """Replace the credential atomically in an owner-only directory."""
    secret = _check(value.strip())
    path = location()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    _directory(path.parent)
    if path.exists() or path.is_symlink():
        _check_file(path.lstat())
    fd, temp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="ascii") as stream:
            stream.write("OPENAI_API_KEY=" + secret.get_secret_value() + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    finally:
        Path(temp).unlink(missing_ok=True)


def configure(action: str) -> dict:
    if action == "set":
        import getpass
        import sys
        import warnings

        if not sys.stdin.isatty() or not sys.stderr.isatty():
            raise ValueError("请在交互终端里设置密钥")
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            try:
                save(getpass.getpass("OpenAI API Key（隐藏输入）> "))
            except getpass.GetPassWarning:
                raise ValueError("终端无法安全隐藏输入，已取消") from None
    source, secret = load()
    return {
        "configured": bool(secret),
        "source": source,
        "config": "~/.config/reporelay/openai.env",
        "model": os.getenv("OPENAI_MODEL") or DEFAULT_MODEL,
    }
