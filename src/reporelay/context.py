"""Keep request-sized observations while retaining the exact captured receipts locally."""

import hashlib
import json
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path

from .limits import Stopped
from .privacy import encode, observation, require_safe
from .project import private_directory
from .provider import Action, Request


@dataclass
class Receipt:
    action: Action
    ok: bool
    value: str
    artifact: str | None = None

    @property
    def signature(self):
        return (
            self.action.name,
            json.dumps(self.action.arguments, sort_keys=True),
            self.ok,
            hashlib.sha256(self.value.encode()).digest(),
        )


class Context:
    def __init__(self, folder: Path, limit: int):
        self.folder = private_directory(folder)
        self.limit = limit
        self.receipts: list[Receipt] = []
        self.allowed = set()

    def append(self, action: Action, ok: bool, value: str):
        try:
            require_safe(value)
        except ValueError:
            ok, value = False, "输出包含疑似敏感材料，未存档、未转交。"
        row = Receipt(action, ok, value)
        self.receipts.append(row)
        if len(value) > 32768:
            self._preserve(row)
        # Stop once a suffix of one or more actions repeats three times unchanged.
        tail = [r.signature for r in self.receipts[-18:]]
        for n in range(1, len(tail) // 3 + 1):
            if tail[-n:] == tail[-2 * n : -n] == tail[-3 * n : -2 * n]:
                raise Stopped("no_progress")

    def _preserve(self, row: Receipt) -> str:
        if not row.artifact:
            raw = row.value.encode()
            key = hashlib.sha256(raw).hexdigest()
            path = self.folder / key
            if not path.exists():
                temp = self.folder / f"{key}.{time.time_ns()}"
                try:
                    with temp.open("xb") as f:
                        f.write(raw)
                    os.replace(temp, path)
                finally:
                    temp.unlink(missing_ok=True)
            self.allowed.add(key)
            row.artifact = key
        return row.artifact

    def page(self, key: str, start: int, chars: int) -> str:
        if key not in self.allowed or not re.fullmatch("[0-9a-f]{64}", key):
            raise ValueError("该回执不属于本轮")
        path = self.folder / key
        if path.is_symlink():
            raise ValueError("非法归档")
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != key:
            raise ValueError("归档内容已变化")
        return raw.decode()[start : start + chars]

    def _entry(self, row: Receipt, n: int) -> dict:
        text = row.value
        result = {"ok": row.ok}
        if len(text) > min(32768, n):
            result.update(
                artifact=self._preserve(row),
                characters=len(text),
                preview=text[: n // 2] + " … " + text[-(n // 2) :] if n else "",
            )
        else:
            result["data"] = text
        return result

    def build(
        self,
        question: str,
        history: tuple,
        extras: dict,
        *,
        instructions: str = "",
        tools: list[dict] | None = None,
        image: str | None = None,
        parallel: bool = False,
    ) -> Request:
        """Drop old complete turns first; compact receipts without repeating their effects."""
        past = list(history)
        rows = [self._entry(r, 2048 if r.artifact else 32768) for r in self.receipts]

        def render():
            data = {"history": past, "materials": extras}
            transcript = []
            for receipt, payload in zip(self.receipts, rows, strict=True):
                action = receipt.action
                transcript.extend(
                    [
                        {
                            "type": "function_call",
                            "call_id": action.id,
                            "name": action.name,
                            "arguments": encode(action.arguments),
                        },
                        {
                            "type": "function_call_output",
                            "call_id": action.id,
                            "output": observation(payload),
                        },
                    ]
                )
            if len(past) < len(history):
                data["omitted_turns"] = len(history) - len(past)
            content = encode({"request": question}) + "\n" + observation(data)
            return Request(
                instructions,
                content,
                tools or [],
                image=image,
                transcript=tuple(transcript),
                parallel=parallel,
            )

        body = render()
        while body.size > self.limit and past:
            past.pop(0)
            body = render()
        for allowance in (1024, 0):
            for i, r in enumerate(self.receipts):
                if body.size <= self.limit:
                    return body
                if len(r.value) > allowance:
                    rows[i] = self._entry(r, allowance)
                    body = render()
        if body.size > self.limit:
            raise Stopped("context_limit")
        return body
