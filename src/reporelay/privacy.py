"""Conservative screens at model, terminal and handoff boundaries."""

import json
import os
import re
import unicodedata

_SECRET = re.compile(
    r"(?i)(?<![A-Za-z0-9_])(?:sk-[\w-]{12,}|gh[pours]_[\w-]{16,}|github_pat_[\w-]{12,}|"
    r"AKIA[0-9A-Z]{16}|AIza[\w-]{25,}|xox[baprs]-[\w-]{10,}|"
    r"bearer\s+[A-Za-z0-9_./=+-]{8,})"
    r"|-----BEGIN (?:[A-Z ]+ )?PRIVATE KEY-----"
    r"|(?:https?|postgres(?:ql)?|rediss?)://[^/\s:@]*:[^/\s@]+@"
    r"|(?:api[_-]?key|password|passwd|private[_-]?key|access[_-]?token|"
    r"client[_-]?secret|refresh[_-]?token)[\"']?\s*[:=]\s*[\"']?[^\s\"',;]{5,}"
    r"|/(?:Users|home)/[^/\s]+/"
)
_UNSAFE_TTY = re.compile(r"[\x00-\x09\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")


def require_safe(value: object) -> None:
    """Fail closed for known secrets. Does not classify arbitrary personal data."""
    if isinstance(value, str):
        secrets = (
            os.getenv(k)
            for k in (
                "OPENAI_API_KEY",
                "REPORELAY_PG_DSN",
                "REPORELAY_REDIS_URL",
                "REPORELAY_MCP_TOKEN",
                "REPORELAY_RUNTIME_TOKEN",
            )
        )
        if any(s and s in value for s in secrets) or _SECRET.search(value):
            raise ValueError("内容可能含有密钥或私人路径，已暂停处理")
    elif isinstance(value, dict):
        for k, v in value.items():
            if (
                re.fullmatch(
                    r"(?i)(?:password|passwd|api[_-]?key|private[_-]?key|access[_-]?token|refresh[_-]?token|client[_-]?secret)",
                    str(k),
                )
                and v
            ):
                raise ValueError("内容包含敏感字段")
            require_safe(k)
            require_safe(v)
    elif isinstance(value, (tuple, list, set)):
        for v in value:
            require_safe(v)


def terminal(s: str) -> str:
    return _UNSAFE_TTY.sub(lambda m: ascii(m[0])[1:-1], s)


def encode(value: object) -> str:
    """Single JSON value. Embedded tags cannot terminate the outer boundary."""
    return (
        json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        .replace("<", r"\u003c")
        .replace(">", r"\u003e")
        .replace("&", r"\u0026")
    )


def observation(value: object) -> str:
    require_safe(value)
    return "<untrusted-data>" + encode(value) + "</untrusted-data>"


def visible(text: str) -> str:
    # Keep JSON escapes valid even for C1 controls, invisible format characters
    # and Unicode line separators, which json.dumps may otherwise leave intact.
    return "".join(
        json.dumps(c, ensure_ascii=True)[1:-1]
        if c != "\n" and unicodedata.category(c) in {"Cc", "Cf", "Cs", "Zl", "Zp"}
        else c
        for c in text
    )
