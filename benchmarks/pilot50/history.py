"""Reconstruct the pilot's original dirty source tree for offline report verification."""

import re
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from reporelay.privacy import encode

from ..handoff_e2e.cases import sha
from .run import HERE, ROOT, content


def historical_digest(snap):
    actual = content()
    expected = snap["sources"]
    changed = [k for k, v in expected.items() if actual.get(k) != v]
    if changed:
        rev = snap["base"]
        if not re.fullmatch("[0-9a-f]{40}", rev) or any(
            not re.fullmatch(r"src/reporelay/(?:[a-z_]+/)*[a-z_0-9]+\.py", key) for key in changed
        ):
            raise ValueError("frozen benchmark assets changed")
        with TemporaryDirectory() as tmp:
            for name in changed:
                dest = Path(tmp, name)
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(
                    subprocess.check_output(
                        ["git", "--no-replace-objects", "cat-file", "blob", rev + ":" + name],
                        cwd=ROOT,
                    )
                )
            subprocess.run(
                [
                    "git",
                    "apply",
                    *["--include=" + name for name in changed],
                    "--allow-empty",
                    str(HERE / "source.patch"),
                ],
                cwd=tmp,
                check=True,
            )
            if any(sha(Path(tmp, k).read_bytes()) != expected[k] for k in changed):
                raise ValueError("historical source mismatch")
    return sha(encode(snap).encode())
