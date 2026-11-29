"""Credentials for an agent's own Gemini Live session.

Preferred: a short-lived, single-use ephemeral token, so the real Gemini key
never leaves the server. Fallback (only if switched on in settings): the key."""
from __future__ import annotations

import datetime as dt
import hashlib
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


def _usable_key() -> str:
    """The Gemini key, or "" when tokens must not be made (no key, or Ghost is unplugged)."""
    if store.get("unplugged"):
        return ""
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
    """Top the pool up to POOL_SIZE. Never while unplugged. Returns how many were made."""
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
    import asyncio
    await asyncio.sleep(5)              # let the server finish starting first
    while True:
        await asyncio.to_thread(refill)
        await asyncio.sleep(10 * 60)


def credentials() -> dict:
    key = str(store.get("gemini_api_key") or "").strip()
    out = {"model": store.get("gemini_live_model"), "voice": store.get("gemini_voice"), "api_version": "v1alpha"}
    if store.get("unplugged"):
        # Ghost Unplugged: no Gemini at all. Apps talk through the server's own voice instead.
        out.update(error="Ghost is unplugged — voice runs on the AI PC.", unplugged=True,
                   voice_ws="/api/v1/room-voice")
        return out
    if key:
        from . import cloudlog
        cloudlog.cloud("gemini", "voice session")
    if not key:
        out["error"] = "No Gemini key on the server — add it on the admin page."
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
