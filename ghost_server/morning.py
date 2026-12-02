"""The morning routine: music fades in on the bedroom speaker, then Ghost says good morning.

At the wake-up time (weekdays and weekends set separately on the admin page):
  1. your chosen Spotify playlist starts quietly on the bedroom's speaker and slowly gets louder;
  2. the music dips and the bedroom Ghost device says good morning with the weather, today's
     calendar and a headline or two, then the music comes back up;
  3. for the next while, music follows you as you move through the house (Rooms → follow-me).
Skipped when Security Guard is on (nobody's home). "Start my morning" runs it now.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import threading
import time

from . import store

DEFAULTS = {"enabled": False, "weekday": "06:45", "weekend": "08:00", "device_id": "", "playlist": "",
            "volume_start": 12, "volume_end": 35, "ramp_minutes": 4, "briefing": True, "follow_minutes": 90}
_running = threading.Lock()


def settings() -> dict:
    return {**DEFAULTS, **(store.get("morning") or {})}


def save(body: dict) -> dict:
    cur = settings()
    for k, v in (body or {}).items():
        if k not in DEFAULTS:
            continue
        if k in ("weekday", "weekend"):
            hh, mm = str(v).split(":")
            v = f"{max(0, min(23, int(hh))):02d}:{max(0, min(59, int(mm))):02d}"
        elif k in ("volume_start", "volume_end"):
            v = max(0, min(100, int(v)))
        elif k in ("ramp_minutes", "follow_minutes"):
            v = max(0, min(240, int(v)))
        elif k in ("enabled", "briefing"):
            v = bool(v)
        else:
            v = " ".join(str(v or "").split())[:120]
        cur[k] = v
    store.put("morning", cur)
    return cur


def _now() -> dt.datetime:
    from .prompt import _now as now
    return now()


def due(s: dict, now: dt.datetime, last_day: str) -> bool:
    """Time to start: enabled, past today's wake time (within 15 min), not already done today."""
    if not s.get("enabled") or last_day == now.date().isoformat():
        return False
    hh, mm = (s["weekend"] if now.weekday() >= 5 else s["weekday"]).split(":")
    start = now.replace(hour=int(hh), minute=int(mm), second=0, microsecond=0)
    return start <= now < start + dt.timedelta(minutes=15)


def _greeting(parts: dict, owner: str) -> str:
    """The words Ghost says: written by Claude from the briefing, or a plain version if it can't be."""
    data = "\n\n".join(f"== {k} ==\n{v}" for k, v in parts.items())
    try:
        from .tools.brain import claude
        text, _ = claude(fast=True).complete([
            {"role": "system", "content": "You write what a friendly home assistant says aloud to wake someone up. "
                                          "Plain spoken sentences only, no lists or markdown, under 90 words."},
            {"role": "user", "content": f"Say good morning{(' to ' + owner) if owner else ''}, then the weather, "
                                        f"what's on today, and one or two headlines, from this:\n\n{data[:6000]}"}],
            tools=None, timeout=40, max_tokens=300)
        if text and text.strip():
            return text.strip()
    except Exception:  # noqa: BLE001 — fall back to plain sentences
        pass
    bits = [f"Good morning{(', ' + owner) if owner else ''}."]
    for k in ("Weather", "Today"):
        if parts.get(k):
            bits.append(parts[k].split("\n")[0][:220])
    return " ".join(bits)


def _speaker(s: dict) -> dict | None:
    """The Spotify speaker in the bedroom device's room."""
    from . import follow, rooms, spotify
    d = store.device(s["device_id"]) if s.get("device_id") else None
    room = rooms.device_room(dict(d)) if d is not None else ""
    return follow.speaker_for(room, spotify.devices()) if room else None


def run(s: dict | None = None, sleep=time.sleep) -> str:
    """The routine itself (in a worker thread). Returns a short summary."""
    s = s or settings()
    if not _running.acquire(blocking=False):
        return "The morning routine is already running."
    try:
        from . import spotify
        from .hub import hub
        said = []
        speaker = None
        if s.get("playlist") and spotify.connected():
            try:
                speaker = _speaker(s)
                item = spotify.best(s["playlist"])
                if speaker and item:
                    spotify.control("volume", volume=s["volume_start"], device_id=speaker["id"])
                    spotify.control("play", item["uri"], speaker["id"])
                    said.append(f"{item['title']} on {speaker['name']}")
                    steps = max(1, int(s["ramp_minutes"] * 2))           # every 30 s
                    for i in range(1, steps + 1):
                        sleep(30)
                        v = s["volume_start"] + (s["volume_end"] - s["volume_start"]) * i // steps
                        spotify.control("volume", volume=v, device_id=speaker["id"])
            except Exception:  # noqa: BLE001 — the greeting still happens
                speaker = None
        if s.get("briefing") and s.get("device_id"):
            from .tools.web import briefing_parts
            text = _greeting(briefing_parts(), str(store.get("owner_name") or ""))
            if speaker:
                try:
                    spotify.control("volume", volume=s["volume_start"], device_id=speaker["id"])
                except Exception:  # noqa: BLE001
                    pass
            if hub.send_sync(s["device_id"], {"type": "say", "from": "your morning routine", "text": text, "at": time.time()}):
                said.append("good morning")
            if speaker:
                sleep(max(20, len(text.split()) // 2.5))                 # ≈ how long it takes to say
                try:
                    spotify.control("volume", volume=s["volume_end"], device_id=speaker["id"])
                except Exception:  # noqa: BLE001
                    pass
        if s.get("follow_minutes"):
            store.put("music_follow_until", time.time() + s["follow_minutes"] * 60)
        return ("Morning routine: " + ", then ".join(said) + ".") if said else \
            "Morning routine ran, but there was nothing to play or say — check the Morning card on the admin page."
    finally:
        _running.release()


async def morning_loop() -> None:
    while True:
        await asyncio.sleep(30)
        try:
            s = settings()
            now = _now()
            if not due(s, now, str(store.get("morning_last") or "")):
                continue
            store.put("morning_last", now.date().isoformat())
            from . import guard
            if guard.state().get("on"):
                continue                                   # Security Guard on: nobody's home
            await asyncio.to_thread(run, s)
        except Exception as e:  # noqa: BLE001 — keep the loop alive
            print(f"[Ghost Server] morning routine: {type(e).__name__}: {e}")
