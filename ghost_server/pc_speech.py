"""Hearing and speaking on the AI PC (Whisper and Piper, the services Home Assistant's own voice uses).

Used when the internet is down, and all the time by devices that think on this PC (local_brain.py). Both talk the Wyoming
protocol, one JSON line, optional JSON data, optional audio.

If they're running, a better Whisper on the graphics card (ears_url) and the Kokoro voice (kokoro_url) are used first
(docs/LOCAL_BRAIN.md). When either doesn't answer it's left alone for a minute and the usual one does the job.
"""
from __future__ import annotations

import asyncio
import json
import time
from urllib.parse import urlparse

import httpx
import numpy as np

from . import store

RATE = 16000
MAX_LINE = 1 << 20
MAX_SPOKEN = RATE * 2 * 60          # a minute of speech is far more than any reply here


def _endpoint(key: str, port: int) -> tuple[str, int]:
    raw = str(store.get(key) or "").strip()
    u = urlparse(raw if "://" in raw else "tcp://" + raw)
    return u.hostname or "127.0.0.1", u.port or port


def encode(kind: str, data: dict | None = None, payload: bytes = b"") -> bytes:
    body = json.dumps(data or {}).encode()
    head = {"type": kind, "data_length": len(body)}
    if payload:
        head["payload_length"] = len(payload)
    return json.dumps(head).encode() + b"\n" + body + payload


async def _event(reader) -> tuple[str, dict, bytes]:
    line = await reader.readline()
    if not line:
        raise ConnectionError("speech service closed the connection")
    head = json.loads(line)
    n, m = int(head.get("data_length") or 0), int(head.get("payload_length") or 0)
    if n > MAX_LINE or m > MAX_LINE:
        raise ValueError("speech message too large")
    data = dict(head.get("data") or {})
    if n:
        data.update(json.loads(await reader.readexactly(n)))
    return str(head.get("type", "")), data, await reader.readexactly(m) if m else b""


async def _open(key: str, port: int):
    host, port = _endpoint(key, port)
    return await asyncio.wait_for(asyncio.open_connection(host, port, limit=MAX_LINE), 3)


_rest = {"ears_url": 0.0, "kokoro_url": 0.0}
failed: dict[str, tuple[float, str]] = {}        # when each last let us down, for the health check


def _failed(key: str, e: Exception) -> None:
    _rest[key] = time.monotonic() + 60
    failed[key] = (time.time(), type(e).__name__)


def _try(key: str) -> bool:
    return bool(str(store.get(key) or "").strip()) and time.monotonic() >= _rest[key]


async def transcribe(pcm: bytes, timeout: float = 15) -> str:
    """16 kHz mono 16-bit audio → words."""
    if _try("ears_url"):
        try:
            return await _transcribe(pcm, 6, "ears_url", 10301)
        except Exception as e:  # noqa: BLE001 — the usual one hears it instead
            _failed("ears_url", e)
    return await _transcribe(pcm, timeout, "whisper_url", 10300)


async def _transcribe(pcm: bytes, timeout: float, key: str, port: int) -> str:
    reader, writer = await _open(key, port)
    try:
        fmt = {"rate": RATE, "width": 2, "channels": 1}
        writer.write(encode("transcribe", {"language": "en"}) + encode("audio-start", fmt))
        for i in range(0, len(pcm), 8192):
            writer.write(encode("audio-chunk", fmt, pcm[i:i + 8192]))
        writer.write(encode("audio-stop"))
        await writer.drain()
        async with asyncio.timeout(timeout):
            while True:
                kind, data, _ = await _event(reader)
                if kind == "transcript":
                    return str(data.get("text") or "").strip()
    finally:
        writer.close()


def _resample(pcm: bytes, src: int) -> bytes:
    if src == RATE or not pcm:
        return pcm
    x = np.frombuffer(pcm[: len(pcm) // 2 * 2], dtype="<i2").astype(np.float64)
    y = np.interp(np.linspace(0, len(x) - 1, int(len(x) * RATE / src)), np.arange(len(x)), x)
    return np.clip(y, -32768, 32767).astype("<i2").tobytes()


KOKORO_RATE = 24000
KOKORO_SPEED = 1.05
# id: what it's called on the admin page. Two with a + are mixed half and half, and the first one's accent is used.
KOKORO = {"bm_fable+am_michael": "Fable and Michael mixed", "am_michael+am_fenrir": "Michael and Fenrir mixed", "bm_george": "George (British)", "bm_fable": "Fable (British)", "bm_lewis": "Lewis (British)", "bm_daniel": "Daniel (British)",
          "am_michael": "Michael (American)", "am_fenrir": "Fenrir (American)", "am_puck": "Puck (American)", "am_onyx": "Onyx (American)",
          "bf_emma": "Emma (British)", "bf_isabella": "Isabella (British)", "af_heart": "Heart (American)", "af_bella": "Bella (American)"}


async def kokoro(text: str, voice: str = "", timeout: float = 12) -> bytes:
    """Words → 24 kHz mono 16-bit audio in Kokoro's voice."""
    name = voice or str(store.get("kokoro_voice") or "")
    if name not in KOKORO:
        name = next(iter(KOKORO))
    async with httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=1.5)) as c:
        r = await c.post(str(store.get("kokoro_url")).rstrip("/") + "/v1/audio/speech", json={
            "model": "kokoro", "input": text, "voice": name, "lang_code": name[0], "speed": KOKORO_SPEED, "response_format": "pcm", "stream": False})
        r.raise_for_status()
    pcm = r.content[:KOKORO_RATE * 2 * 60]
    if len(pcm) < 1000:
        raise ValueError("it said nothing")
    return pcm[:len(pcm) // 2 * 2]


async def say(text: str) -> tuple[bytes, int]:
    """Words → (mono 16-bit audio, its rate), in the best voice that's running."""
    if _try("kokoro_url"):
        try:
            return await kokoro(text), KOKORO_RATE
        except Exception as e:  # noqa: BLE001 — Piper says it instead
            _failed("kokoro_url", e)
    return await speak(text), RATE


async def speak(text: str, timeout: float = 12) -> bytes:
    """Words → 16 kHz mono 16-bit audio."""
    reader, writer = await _open("piper_url", 10200)
    try:
        writer.write(encode("synthesize", {"text": text}))
        await writer.drain()
        rate, out = 22050, bytearray()
        async with asyncio.timeout(timeout):
            while len(out) < MAX_SPOKEN * 2:
                kind, info, payload = await _event(reader)
                if kind in ("audio-start", "audio-chunk"):
                    rate = int(info.get("rate") or rate)
                    if int(info.get("channels") or 1) != 1 or int(info.get("width") or 2) != 2:
                        raise ValueError("unexpected speech format")
                    out += payload
                elif kind == "audio-stop":
                    break
        return _resample(bytes(out), rate)[:MAX_SPOKEN]
    finally:
        writer.close()


async def probe() -> dict:
    """{'whisper': 'ok' | why not, 'piper': …} for the health check."""
    out = {}
    for name, key, port in (("whisper", "whisper_url", 10300), ("piper", "piper_url", 10200)):
        try:
            r, w = await _open(key, port)
            try:
                w.write(encode("describe"))
                await w.drain()
                kind, _, _ = await asyncio.wait_for(_event(r), 4)
                out[name] = "ok" if kind == "info" else f"answered {kind}"
            finally:
                w.close()
        except Exception as e:  # noqa: BLE001
            out[name] = f"no answer ({type(e).__name__})"
    return out
