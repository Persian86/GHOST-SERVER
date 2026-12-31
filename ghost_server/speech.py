"""Announcements in Ghost's own voice.

A tablet or phone that's in a conversation says an announcement (Guard mode, the doorbell, a call button,
a safety alert) in Ghost's voice — the live Gemini voice. When nobody is talking to it there's no live
voice open, so it used to fall back to Android's built-in text-to-speech: a different, robotic voice.

Now the device asks Ghost Server for the announcement as audio: GET /api/v1/speech?text=… returns a WAV
in the same Gemini voice (admin setting gemini_voice, e.g. Fenrir), made with Gemini's text-to-speech
model. The same sentence going to several screens is made once (cached). If that isn't possible the device
still uses its own voice, so nothing is lost.
"""
from __future__ import annotations

import hashlib
import io
import re
import threading
import wave
from collections import OrderedDict

from . import store

MODEL_KEY = "gemini_tts_model"
MODELS = ("gemini-3.8-flash-tts", "gemini-3.8-flash-lite-tts", "gemini-3.1-flash-tts-preview", "gemini-2.5-flash-preview-tts", "gemini-2.5-pro-preview-tts")
MAX_CHARS = 600
# Google's ready-made voices (ai.google.dev/gemini-api/docs/speech-generation); the live voice uses the same ones.
VOICES = ("Achernar", "Achird", "Algenib", "Algieba", "Alnilam", "Aoede", "Autonoe", "Callirrhoe", "Charon", "Despina",
          "Enceladus", "Erinome", "Fenrir", "Gacrux", "Iapetus", "Kore", "Laomedeia", "Leda", "Orus", "Puck", "Pulcherrima",
          "Rasalgethi", "Sadachbia", "Sadaltager", "Schedar", "Sulafat", "Umbriel", "Vindemiatrix", "Zephyr", "Zubenelgenubi")
CACHE = 40
_cache: "OrderedDict[str, bytes]" = OrderedDict()
_locks: dict[str, threading.Lock] = {}
_guard = threading.Lock()


def verbatim(model: str) -> bool:
    """From 3.8 on, every word sent is read out: an instruction in front of the sentence would be spoken too."""
    m = re.match(r"(?:models/)?gemini-(\d+)(?:\.(\d+))?", model)
    return bool(m) and (int(m[1]), int(m[2] or 0)) >= (3, 8)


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


_last = {"model": ""}


def try_out() -> str:
    """Make a short sentence now and say which model did it."""
    _gemini("This is Ghost's announcement voice.")
    return _last["model"]


def _gemini(text: str, name: str = "") -> bytes:
    key = str(store.get("gemini_api_key") or "").strip()
    if not key:
        raise RuntimeError("no Gemini key")
    from google import genai
    from google.genai import types
    client = genai.Client(api_key=key, http_options={"timeout": 30000})
    cfg = types.GenerateContentConfig(
        response_modalities=["AUDIO"],
        speech_config=types.SpeechConfig(voice_config=types.VoiceConfig(
            prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=name or voice()))))
    chosen = str(store.get(MODEL_KEY) or "").strip()
    err: Exception | None = None
    for model in ([chosen] if chosen else []) + [m for m in MODELS if m != chosen]:
        try:
            r = client.models.generate_content(
                model=model, config=cfg,
                contents=text if verbatim(model) else "Say calmly: " + text)
            part = r.candidates[0].content.parts[0].inline_data
        except Exception as e:  # noqa: BLE001 — a retired or unavailable model: try the next one
            err = e
            continue
        _last["model"] = model
        data = bytes(part.data)
        if data[:4] == b"RIFF":
            return data
        rate = 24000
        for bit in str(getattr(part, "mime_type", "") or "").split(";"):
            if bit.strip().startswith("rate="):
                rate = int(bit.split("=", 1)[1])
        return wav(data, rate)
    raise RuntimeError(f"no text-to-speech model answered ({type(err).__name__ if err else 'none'})")


def make(text: str, name: str = "") -> bytes:
    """The sentence as WAV audio in Ghost's voice, or in the voice named, to hear it before choosing it (cached).
    Raises if it can't be made."""
    if name and name not in VOICES:
        raise ValueError("no such voice")
    text = " ".join(str(text or "").split())[:MAX_CHARS]
    if not text:
        raise ValueError("nothing to say")
    k = hashlib.sha256(f"{name or voice()}|{text}".encode()).hexdigest()
    with _guard:
        if k in _cache:
            _cache.move_to_end(k)
            return _cache[k]
        lock = _locks.setdefault(k, threading.Lock())
    with lock:                                   # several screens asking at once: made once
        with _guard:
            if k in _cache:
                return _cache[k]
        audio = _gemini(text, name) if name else _gemini(text)
        with _guard:
            _cache[k] = audio
            while len(_cache) > CACHE:
                _cache.popitem(last=False)
            _locks.pop(k, None)
        return audio
