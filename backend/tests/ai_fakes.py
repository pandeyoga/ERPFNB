"""Model Claude tiruan untuk tes AI (tanpa jaringan).

- `stream_from_create(fake_create)`: ubah `create` tiruan (mengembalikan objek respons) menjadi `stream_create` tiruan —
  teks tiap blok `text` dikirim ke `on_text` lalu respons dikembalikan. Untuk tes runtime agen yang memalsukan model.
- `FakeAnthropic(*turns)`: pengganti `anthropic.AsyncAnthropic` pada lapisan SDK. `beta.messages.stream(...)` /
  `messages.stream(...)` memakai helper stream SDK ASLI (`BetaAsyncMessageStreamManager`) di atas event mentah buatan
  `message_events(...)`, sehingga `stream_create` diuji lewat jalur SDK sungguhan (akumulasi, `get_final_message`).
"""
from __future__ import annotations

import asyncio
import copy
import inspect
import types
from typing import Any, Optional


def stream_from_create(fake_create):
    async def stream_create(*, on_text=None, **kw):
        resp = await fake_create(**kw)
        if on_text is not None:
            for b in resp.content or []:
                d = b.model_dump() if hasattr(b, "model_dump") else dict(b)
                if d.get("type") == "text" and d.get("text"):
                    out = on_text(d["text"])
                    if inspect.isawaitable(out):
                        await out
        return resp
    return stream_create


# ---------------- lapisan SDK ----------------

def message_events(blocks: list[dict], *, stop_reason: str = "end_turn", model: str = "claude-opus-5-5",
                   input_tokens: int = 100, output_tokens: int = 40, chunk: int = 7) -> list[dict]:
    """Event SSE mentah Messages API untuk satu pesan. Blok `text` dipecah per `chunk` karakter (text_delta); blok lain
    dikirim utuh lewat `content_block_start` (mis. `fallback`, `tool_use` dengan input lengkap)."""
    evs: list[dict] = [{"type": "message_start", "message": {
        "id": "msg_test", "type": "message", "role": "assistant", "model": model, "content": [], "stop_reason": None,
        "stop_sequence": None, "usage": {"input_tokens": input_tokens, "output_tokens": 1}}}]
    for i, b in enumerate(blocks):
        if b.get("type") == "text":
            evs.append({"type": "content_block_start", "index": i, "content_block": {"type": "text", "text": ""}})
            t = b["text"]
            for j in range(0, len(t), chunk):
                evs.append({"type": "content_block_delta", "index": i,
                            "delta": {"type": "text_delta", "text": t[j:j + chunk]}})
        else:
            evs.append({"type": "content_block_start", "index": i, "content_block": b})
        evs.append({"type": "content_block_stop", "index": i})
    evs.append({"type": "message_delta", "delta": {"stop_reason": stop_reason, "stop_sequence": None},
                "usage": {"output_tokens": output_tokens}})
    evs.append({"type": "message_stop"})
    return evs


class _RawStream:
    """Seperti `AsyncStream[BetaRawMessageStreamEvent]` SDK: iterasi event; `raise_after` = putus di tengah,
    `delay` = jeda per event (detik)."""

    def __init__(self, events: list[dict], raise_after: Optional[int] = None, delay: float = 0.0):
        from anthropic._models import construct_type_unchecked
        from anthropic.types.beta import BetaRawMessageStreamEvent
        self._events = [construct_type_unchecked(type_=BetaRawMessageStreamEvent, value=e) for e in events]
        self._raise_after = raise_after
        self._delay = delay
        self.response = types.SimpleNamespace(request=types.SimpleNamespace(headers={}), headers={})
        self.closed = False

    def __aiter__(self):
        return self._gen()

    async def _gen(self):
        for i, e in enumerate(self._events):
            if self._raise_after is not None and i >= self._raise_after:
                raise ConnectionError("koneksi stream putus (tiruan)")
            if self._delay:
                await asyncio.sleep(self._delay)
            yield e

    async def close(self):
        self.closed = True


class FakeAnthropic:
    """`turns`: daftar giliran; tiap giliran = list event (`message_events`) atau Exception (dilempar saat request).
    `gate` (asyncio.Event): request pertama menunggu sampai di-set (mis. sampai klien SSE tersambung)."""

    def __init__(self, *turns: Any, raise_after: Optional[int] = None, delay: float = 0.0,
                 gate: Optional[asyncio.Event] = None):
        self.turns = list(turns)
        self.raise_after = raise_after
        self.delay = delay
        self.gate = gate
        self.calls: list[dict] = []
        self.beta = self
        self.messages = self

    def __call__(self, **kw):              # anthropic.AsyncAnthropic(api_key=..., ...)
        self.client_kw = kw
        return self

    def stream(self, **kw):
        from anthropic.lib.streaming._beta_messages import BetaAsyncMessageStreamManager
        self.calls.append(copy.deepcopy(kw))        # salinan: runtime menambah riwayat setelah panggilan
        turn = self.turns.pop(0) if self.turns else message_events([{"type": "text", "text": "OK."}])

        async def request():
            if self.gate is not None:
                await self.gate.wait()
            if isinstance(turn, BaseException):
                raise turn
            return _RawStream(turn, self.raise_after, self.delay)
        return BetaAsyncMessageStreamManager(request())

    async def create(self, **kw):           # jalur non-streaming tidak boleh dipakai oleh stream_create
        raise AssertionError("stream_create tidak boleh memanggil messages.create")
