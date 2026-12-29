"""Bounded, provisional previews of assistant text. Final validation stays separate."""

import re
from collections.abc import Callable

from .privacy import require_safe, visible

_ENDS = "\n。！？"
# A short prefix at a line break may not yet match the complete secret policy.
# Suppress previews early instead of printing the first half of a credential.
_HINT = re.compile(
    r"(?i)(?<![A-Za-z0-9_])(?:sk-|gh[pours]_|github_pat_|AKIA|AIza|xox[baprs]-|bearer\b)"
    r"|-----BEGIN |/(?:Users|home)/"
    r"|(?:https?|postgres(?:ql)?|rediss?)://[^/\s:@]*:[^/\s@]*$"
    r"|(?:api[_-]?key|password|passwd|private[_-]?key|access[_-]?token|"
    r"client[_-]?secret|refresh[_-]?token)[\"']?\s*[:=]"
)


class StreamPreview:
    """One response per instance. Only complete lines or Chinese sentences are shown."""

    def __init__(self, write: Callable[[str], None]):
        self._write = write
        self._text = ""
        self._sent = 0
        self._checks = 0
        self._closed = False

    def feed(self, delta: str) -> None:
        if self._closed or not delta:
            return
        # Bound both the held prefix and repeated full-prefix privacy checks.
        if len(self._text) + len(delta) > 32768 or self._checks >= 128:
            self.finish()
            return
        self._text += delta
        end = max(delta.rfind(ch) for ch in _ENDS)
        if end < 0:
            return
        self._checks += 1
        boundary = len(self._text) - len(delta) + end + 1
        # Check the entire response so far, including previous previews, both
        # verbatim and with wrapped lines joined (e.g. an assignment split at '=').
        joined = "".join(line.strip(" \t") for line in self._text.splitlines())
        try:
            require_safe([self._text, joined])
        except ValueError:
            self.finish()
            return
        if _HINT.search(joined) or _HINT.search(self._text[:boundary].rstrip()):
            self.finish()
            return
        fragment = self._text[self._sent : boundary]
        self._sent = boundary
        for line in fragment.split("\n"):
            if line.strip():
                self._write(visible(line))

    def finish(self) -> None:
        """Discard any unconfirmed tail on completion, cancellation or failure."""
        self._closed = True
        self._text = ""
