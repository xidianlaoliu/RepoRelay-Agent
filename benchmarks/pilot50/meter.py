"""One shared, pre-reserved expense ledger for the pilot. No response bodies on disk."""

import time
from pathlib import Path

from reporelay.limits import Stopped
from reporelay.provider import OpenAIModel, ProviderError, Reply, Request

from ..handoff_e2e.online import ledger

MODEL = "gpt-6-luna"
CAP = 300_000_000  # nanodollars across all trials, not a provider invoice


class Meter:
    """One serial assistant session. The shared ledger serializes only disk updates."""

    def __init__(self, folder: Path, label: str):
        self.folder = folder
        self.label = label
        self.stop = folder / "STOP"
        self.index = 0
        self.preflight: tuple[Request, int] | None = None
        # RepoRelay's official client disables SDK retries and enforces the endpoint.
        self.remote = OpenAIModel(MODEL)
        self._responses = self.remote.client.responses
        self._create = self._responses.create
        self._responses.create = self._observe
        self._model = None
        self._cached = None

    async def _observe(self, **kwargs):
        """Observe metadata before the production parser handles incomplete replies."""
        response = await self._create(**kwargs)
        name = getattr(response, "model", None)
        self._model = name if isinstance(name, str) and name else None
        detail = getattr(getattr(response, "usage", None), "input_tokens_details", None)
        cached = getattr(detail, "cached_tokens", None)
        self._cached = cached if type(cached) is int and cached >= 0 else None
        return response

    async def close(self):
        self.preflight = None
        self._responses.create = self._create
        await self.remote.close()

    async def count(self, request: Request) -> int:
        self.preflight = None
        if self.stop.exists():
            raise Stopped("halted")
        size = await self.remote.count(request)
        if type(size) is not int or size < 0:
            raise Stopped("count_unavailable")
        self.preflight = request, size
        return size

    def _reserve(self, size: int, cap: int) -> int:
        # Charge at the uncached rate, with additional headroom in the reservation.
        reserve = (size + 256) * 250 + cap * 500
        with ledger(self.folder) as rows:
            if self.stop.exists() or any(r["state"] == "unknown" for r in rows):
                self.stop.touch()
                raise Stopped("halted")
            if any(r["trial"] == self.label and r["index"] == self.index for r in rows):
                raise Stopped("repeat_charge")
            committed = sum(r.get("estimated", r["reserved"]) for r in rows)
            if committed + reserve > CAP:
                self.stop.touch()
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
        return slot

    def _settle(self, slot, elapsed, state, usage):
        with ledger(self.folder) as rows:
            entry = rows[slot]
            if usage is None:
                inp = out = None
                # Keep the entire reservation unavailable if the charge is uncertain.
                estimated = entry["reserved"]
                state = "unknown"
            else:
                inp, out = usage
                estimated = inp * 100 + out * 500
            entry.update(
                state=state,
                ms=elapsed,
                model=self._model,
                cached_input=self._cached,
                input=inp,
                output=out,
                estimated=estimated,
            )
            if state == "unknown" or self._model is None or estimated > entry["reserved"]:
                self.stop.touch()

    async def generate(self, request: Request, cap: int) -> Reply:
        prior, self.preflight = self.preflight, None
        if prior is None or prior[0] is not request or type(cap) is not int or cap <= 0:
            raise Stopped("preflight_required")
        self.index += 1
        slot = self._reserve(prior[1], cap)
        self._model = self._cached = None
        usage = None
        state = "unknown"
        start = time.monotonic()
        try:
            reply = await self.remote.generate(request, cap)
            usage = reply.usage
            state = "returned"
            return reply
        except ProviderError as exc:
            usage = exc.usage
            state = "provider_error"
            raise
        finally:
            # Synchronous settlement also runs when an outer timeout cancels the call.
            elapsed = round(1000 * (time.monotonic() - start))
            try:
                self._settle(slot, elapsed, state, usage)
            except Exception:
                self.stop.touch()
                raise
