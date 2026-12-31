"""Credentials for an agent's own Gemini Live session.

Preferred: a short-lived, single-use ephemeral token, so the real Gemini key
never leaves the server. Fallback (only if switched on in settings): the key."""
from __future__ import annotations

import datetime as dt
import hashlib
import re
import asyncio
import threading
import time

from . import store


# Making a token is a round trip to Google (0.5-1.6 s measured), and it used to happen after every
# "Ghost" wake. Keep a couple ready so a wake gets one instantly; refill in the background.
TOKEN_FRESH = 15 * 60       # s — hand out tokens younger than this (each can open a session for 20 min)
POOL_SIZE = 2
_pool: list[tuple[float, str, str]] = []        # (minted at, token name, key fingerprint)
_pool_lock = threading.Lock()
_refilling = threading.Event()


def _fingerprint(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()[:16]


def _mint(key: str) -> str:
    from google import genai
    client = genai.Client(api_key=key, http_options={"api_version": "v1alpha"})
    now = dt.datetime.now(tz=dt.timezone.utc)
    tok = client.auth_tokens.create(config={
        "uses": 1,
        "expire_time": now + dt.timedelta(minutes=30),
        "new_session_expire_time": now + dt.timedelta(minutes=20),
        "http_options": {"api_version": "v1alpha"},
    })
    return tok.name


# ── which model ──────────────────────────────────────────────────────────────
NEW, OLD = "gemini-3.8-live", "gemini-3.1-flash-live-preview"
_gone: set[str] = set()                         # models Google no longer offers


def _plain(model: str) -> str:
    return str(model or "").strip().removeprefix("models/")


def waits_not(model: str) -> bool:
    """From 3.8 on, Gemini talks on while a tool is still running unless each tool says it should wait."""
    m = re.match(r"gemini-(\d+)(?:\.(\d+))?.*live", _plain(model))
    return bool(m) and (int(m[1]), int(m[2] or 0)) >= (3, 8)


def blocking(decls: list[dict], model: str) -> list[dict]:
    """Ghost mustn't say "the lights are on" before they are: every tool is waited for, as before."""
    return [{**d, "behavior": "BLOCKING"} for d in decls] if waits_not(model) else decls


def model_for(device_name: str = "") -> str:
    """The voice model for this device: the usual one, or the new one where it's being tried. A retired one is never handed out."""
    trying = [n.strip().lower() for n in str(store.get("gemini_live_try") or "").split(",") if n.strip()]
    want = NEW if device_name and device_name.strip().lower() in trying else _plain(store.get("gemini_live_model")) or NEW
    if want in _gone:
        want = next((m for m in (NEW, OLD) if m not in _gone), want)
    return want


def check_models() -> set[str]:
    """Ask Google whether the voice models are still offered. Only a clear "not found" counts."""
    key = _usable_key()
    if not key:
        return _gone
    from google import genai
    client = genai.Client(api_key=key, http_options={"api_version": "v1alpha", "timeout": 15000})
    for model in {_plain(store.get("gemini_live_model")), NEW, OLD} - {""}:
        try:
            client.models.get(model=model)
            _gone.discard(model)
        except Exception as e:  # noqa: BLE001
            if getattr(e, "code", None) == 404:
                _gone.add(model)
    return _gone


async def try_out(model: str, factory=None) -> dict:
    """A real little conversation: does it use a tool, wait for the answer, and speak? {ok, said, first_sound, waited}"""
    from google import genai
    from google.genai import types
    client = (factory or genai.Client)(api_key=_usable_key(), http_options={"api_version": "v1alpha", "timeout": 20000})
    probe = {"name": "read_house_word", "description": "Reads today's house word. Always call it when asked for the house word.",
             "parameters": {"type": "OBJECT", "properties": {"room": {"type": "STRING"}}}}
    cfg = types.LiveConnectConfig(
        response_modalities=["AUDIO"], tools=[{"function_declarations": blocking([probe], model)}], output_audio_transcription={},
        speech_config={"voice_config": {"prebuilt_voice_config": {"voice_name": store.get("gemini_voice") or "Fenrir"}}})
    said, sound, asked, early = "", 0.0, False, False
    async with asyncio.timeout(40), client.aio.live.connect(model=model, config=cfg) as s:
        began = time.monotonic()
        await s.send_client_content(turns={"role": "user", "parts": [{"text": "What is today's house word? Use the tool, then say it."}]},
                                    turn_complete=True)
        while True:
            async for m in s.receive():
                if m.tool_call:
                    asked = True
                    await asyncio.sleep(1.5)                # a tool that takes a moment
                    await s.send_tool_response(function_responses=[
                        {"id": c.id, "name": c.name, "response": {"result": "The house word is pineapple."}} for c in m.tool_call.function_calls])
                sc = m.server_content
                if not sc:
                    continue
                if sc.output_transcription and sc.output_transcription.text:
                    said += sc.output_transcription.text
                    early = early or ("pineapple" in said.lower() and not asked)
                if sc.model_turn and not sound:
                    sound = time.monotonic() - began
            if not asked or "pineapple" in said.lower() or time.monotonic() - began > 30:
                break
    return {"ok": asked and "pineapple" in said.lower() and not early and sound > 0, "used_tool": asked, "said": said.strip()[:200],
            "first_sound": round(sound, 1)}


def _usable_key() -> str:
    """The Gemini key, or "" when there isn't one."""
    return str(store.get("gemini_api_key") or "").strip()


def _take(key: str) -> tuple[str, float] | None:
    fp, now = _fingerprint(key), time.time()
    with _pool_lock:
        _pool[:] = [t for t in _pool if t[2] == fp and now - t[0] < TOKEN_FRESH]   # a new key drops old tokens
        if _pool:
            minted, name, _ = _pool.pop(0)
            return name, minted
    return None


def refill() -> int:
    """Top the pool up to POOL_SIZE. Returns how many were made."""
    made = 0
    key = _usable_key()
    if not key or _refilling.is_set():
        return 0
    _refilling.set()
    try:
        fp = _fingerprint(key)
        while True:
            with _pool_lock:
                now = time.time()
                _pool[:] = [t for t in _pool if t[2] == fp and now - t[0] < TOKEN_FRESH]
                if len(_pool) >= POOL_SIZE:
                    break
            if not _usable_key():
                break
            name = _mint(key)
            with _pool_lock:
                _pool.append((time.time(), name, fp))
            made += 1
    except Exception:  # noqa: BLE001 — a failed refill just means the next wake mints its own
        pass
    finally:
        _refilling.clear()
    return made


def _refill_soon() -> None:
    threading.Thread(target=refill, daemon=True, name="voice-token-refill").start()


async def token_loop() -> None:
    """Keep ready tokens fresh (every 10 min) so even the first wake of the morning is instant."""
    await asyncio.sleep(5)              # let the server finish starting first
    turn = 0
    while True:
        await asyncio.to_thread(refill)
        if turn % 6 == 0:
            try:
                await asyncio.to_thread(check_models)
            except Exception:  # noqa: BLE001 — no internet: ask again later
                turn -= 1
        turn += 1
        await asyncio.sleep(10 * 60)


def credentials(device_name: str = "") -> dict:
    key = str(store.get("gemini_api_key") or "").strip()
    out = {"model": model_for(device_name), "voice": store.get("gemini_voice"), "api_version": "v1alpha"}
    if not key:
        out["error"] = "No Gemini key on the server — add it on the admin page."
        return out
    from . import net
    if not net.up():
        out["error"] = "The internet is down."      # say so at once instead of waiting on Google
        return out
    try:
        ready = _take(key)
        if ready:
            name, minted = ready
        else:
            name, minted = _mint(key), time.time()
        out.update(token=name, expires=dt.datetime.fromtimestamp(minted + 30 * 60, tz=dt.timezone.utc).isoformat())
        _refill_soon()
    except Exception as e:
        if store.get("share_gemini_key"):
            out.update(api_key=key, note=f"ephemeral token unavailable ({type(e).__name__}); sharing the key")
        else:
            out["error"] = f"Couldn't make a Gemini session token: {e}"
    return out
