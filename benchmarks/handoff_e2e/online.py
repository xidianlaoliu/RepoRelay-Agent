"""Cross-process expense reservation. One private ledger for the entire run."""

import fcntl
import json
import os
import time
from contextlib import contextmanager
from pathlib import Path

from reporelay.limits import Stopped
from reporelay.provider import OpenAIModel, ProviderError

MODEL = "gpt-6-luna"
# Units are nanodollars. Input preflight adds headroom. Account at standard
# uncached short-context rates; the estimate is not a provider invoice.
CAP = 100_000_000


def save(path: Path, data):
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False) + "\n")
    tmp.replace(path)


def load(path):
    return json.loads(path.read_text())


@contextmanager
def ledger(folder):
    path = folder / "charges.json"
    with (folder / "charges.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        rows = load(path) if path.exists() else []
        yield rows
        save(path, rows)


class Meter:
    def __init__(self, folder, label):
        self.folder, self.label = folder, label
        self.remote = OpenAIModel(MODEL)
        self.preflight = None
        self.index = 0

    async def count(self, request):
        size = await self.remote.count(request)
        self.preflight = request, size
        return size

    async def generate(self, request, cap):
        if not self.preflight or self.preflight[0] is not request:
            raise Stopped("preflight_required")
        _, size = self.preflight
        self.preflight = None
        self.index += 1
        reserve = (size + 256) * 250 + cap * 500
        with ledger(self.folder) as rows:
            if any(r["state"] == "unknown" for r in rows) or (self.folder / "STOP").exists():
                raise Stopped("halted")
            if any(r["trial"] == self.label and r["index"] == self.index for r in rows):
                raise Stopped("repeat_charge")
            if sum(r.get("estimated", r["reserved"]) for r in rows) + reserve > CAP:
                (self.folder / "STOP").touch()
                raise Stopped("cost_ceiling")
            slot = len(rows)
            rows.append(
                dict(
                    trial=self.label,
                    index=self.index,
                    state="pending",
                    size=size,
                    max_output=cap,
                    reserved=reserve,
                )
            )
        usage = None
        state = "unknown"
        start = time.monotonic()
        try:
            result = await self.remote.generate(request, cap)
            usage = result.usage
            state = "returned"
            return result
        except ProviderError as exc:
            usage = exc.usage
            state = "provider_error"
            raise
        finally:
            with ledger(self.folder) as rows:
                entry = rows[slot]
                entry["ms"] = round(1000 * (time.monotonic() - start))
                if usage is None:
                    entry["state"] = "unknown"
                    (self.folder / "STOP").touch()
                else:
                    inp, out = usage
                    entry.update(
                        input=inp, output=out, state=state, estimated=100 * inp + 500 * out
                    )
                    if entry["estimated"] > reserve:
                        (self.folder / "STOP").touch()
