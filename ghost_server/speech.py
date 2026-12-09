"""Announcements in Ghost's own voice.

A tablet or phone that's in a conversation says an announcement (Guard mode, the doorbell, a call button,
a safety alert) in Ghost's voice — the live Gemini voice. When nobody is talking to it there's no live
voice open, so it used to fall back to Android's built-in text-to-speech: a different, robotic voice.

Now the device asks Ghost Server for the announcement as audio: GET /api/v1/speech?text=… returns a WAV
in the same Gemini voice (admin setting gemini_voice, e.g. Fenrir), made with Gemini's text-to-speech
model. The same sentence going to several screens is made once (cached). Unplugged, Piper on the AI PC
speaks it instead. If neither is possible the device still uses its own voice, so nothing is lost.
"""
from __future__ import annotations

import asyncio
import hashlib
import io
import threading
import wave
from collections import OrderedDict

from . import store

MODEL_KEY = "gemini_tts_model"
MODELS = ("gemini-3.1-flash-tts-preview", "gemini-2.5-flash-preview-tts", "gemini-2.5-pro-preview-tts")
MAX_CHARS = 600
CACHE = 40
_cache: "OrderedDict[str, bytes]" = OrderedDict()
_locks: dict[str, threading.Lock] = {}
_guard = threading.Lock()


def voice() -> str:
    return str(store.get("gemini_voice") or "Fenrir").strip() or "Fenrir"


def wav(pcm: bytes, rate: int) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return out.getvalue()


def _gemini(text: str) -> bytes:
    key = str(store.get("gemini_api_key") or "").strip()
    if not key:
        raise RuntimeError("no Gemini key")
    from . import cloudlog
    cloudlog.cloud("gemini", "announcement voice")
    from google import genai
    from google.genai import types
    client = genai.Client(api_key=key, http_options={"timeout": 30000})
    cfg = types.GenerateContentConfig(
        response_modalities=["AUDIO"],
        speech_config=types.SpeechConfig(voice_config=types.VoiceConfig(
            prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=voice()))))
    chosen = str(store.get(MODEL_KEY) or "").strip()
    err: Exception | None = None
    for model in ([chosen] if chosen else []) + [m for m in MODELS if m != chosen]:
        try:
            r = client.models.generate_content(
                model=model, config=cfg,
                contents="Say calmly: " + text)
            part = r.candidates[0].content.parts[0].inline_data
        except Exception as e:  # noqa: BLE001 — a retired or unavailable model: try the next one
            err = e
            continue
        data = bytes(part.data)
        if data[:4] == b"RIFF":
            return data
        rate = 24000
        for bit in str(getattr(part, "mime_type", "") or "").split(";"):
            if bit.strip().startswith("rate="):
                rate = int(bit.split("=", 1)[1])
        return wav(data, rate)
    raise RuntimeError(f"no text-to-speech model answered ({type(err).__name__ if err else 'none'})")


def _piper(text: str) -> bytes:
    from . import local_voice

    async def run():
        return b"".join([c async for c in local_voice.speak(text)])
    return wav(asyncio.run(run()), 16000)


def make(text: str) -> bytes:
    """The sentence as WAV audio in Ghost's voice (cached). Raises if it can't be made."""
    text = " ".join(str(text or "").split())[:MAX_CHARS]
    if not text:
        raise ValueError("nothing to say")
    from . import local_voice
    unplugged = local_voice.on()
    k = hashlib.sha256(f"{'piper' if unplugged else voice()}|{text}".encode()).hexdigest()
    with _guard:
        if k in _cache:
            _cache.move_to_end(k)
            return _cache[k]
        lock = _locks.setdefault(k, threading.Lock())
    with lock:                                   # several screens asking at once: made once
        with _guard:
            if k in _cache:
                return _cache[k]
        audio = _piper(text) if unplugged else _gemini(text)
        with _guard:
            _cache[k] = audio
            while len(_cache) > CACHE:
                _cache.popitem(last=False)
            _locks.pop(k, None)
        return audio
