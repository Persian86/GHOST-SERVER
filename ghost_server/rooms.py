"""Which room each Ghost device is in, and which room you're in right now.

Each tablet, hub and PC belongs to a room: set on the admin page (Rooms), or guessed from its
name ("Bedroom Hub" → Master Bedroom when Home Assistant has that area). Phones move with you,
so they have no room.

Where you are = the room of the device that last answered "Hey Ghost" (the one that heard you
most clearly), else the Home Assistant room speaker you last spoke to, if either was recent.
Ghost uses it for "turn off the lights" with no room named, and to move music with you.
"""
from __future__ import annotations

import re
import time

from . import store

RECENT = 10 * 60          # seconds a "you're in the X" reading stays true
COMMON = ("master bedroom", "bedroom", "kitchen", "lounge", "living room", "family room", "dining room",
          "office", "study", "garage", "laundry", "bathroom", "hallway", "rumpus", "games room", "theatre")


def _norm(s: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9 ]+", " ", str(s or "").lower().replace("'s", "")).split())


def known_rooms() -> list[str]:
    """Rooms Home Assistant knows (areas with speakers) plus any already given to a device."""
    from .hub import hub
    out: list[str] = []
    for c in list(hub.conns.values()):
        for r in (c.info.get("rooms") or []):
            if str(r) and str(r) not in out:
                out.append(str(r))
    for r in (store.get("device_rooms") or {}).values():
        if r and r not in out:
            out.append(r)
    return out


def guess(name: str, rooms: list[str] | None = None) -> str:
    """'Bedroom Hub' → 'Master Bedroom' if that's the only bedroom; longest matching room name wins."""
    n = f" {_norm(name)} "
    rooms = rooms if rooms is not None else known_rooms()
    best = ""
    for r in rooms:
        rn = _norm(r)
        if rn and f" {rn} " in n and len(rn) > len(_norm(best)):
            best = r
    if best:
        return best
    # "Bedroom Hub" with only "Master Bedroom" in HA: one room containing the word
    for word in ("bedroom", "kitchen", "lounge", "office", "garage", "laundry", "study"):
        if f" {word} " in n:
            hits = [r for r in rooms if word in _norm(r)]
            if len(hits) == 1:
                return hits[0]
            return next((c.title() for c in COMMON if c == word), word.title())
    for c in COMMON:
        if f" {c} " in n:
            return c.title()
    return ""


def device_room(device: dict | None) -> str:
    """The room a device is in ('' for phones, unknown ones, and HA hubs which speak for many rooms)."""
    if not device or device.get("kind") in ("phone", "homeassistant"):
        return ""
    set_rooms = store.get("device_rooms") or {}
    if device.get("id") in set_rooms:
        return str(set_rooms[device["id"]] or "")            # '' set on purpose = no room
    return guess(device.get("name", ""))


def set_room(device_id: str, room: str) -> None:
    rooms = dict(store.get("device_rooms") or {})
    rooms[device_id] = " ".join(str(room or "").split())[:60]
    store.put("device_rooms", rooms)


def where_now(within: float = RECENT) -> dict:
    """{"room": str, "how": "wake"|"room speaker"|"", "device_id": str} — '' when unknown."""
    from . import wake
    last = wake.arbiter.last or {}
    if last and time.time() - float(last.get("at") or 0) < within:
        room = device_room(store.device(last["device_id"]) and dict(store.device(last["device_id"])))
        if room:
            return {"room": room, "how": "wake", "device_id": last["device_id"]}
    try:
        from .door import recent_room
        r = recent_room()
    except Exception:  # noqa: BLE001
        r = ""
    return {"room": r, "how": "room speaker" if r else "", "device_id": ""}


def prompt_line(device: dict) -> str:
    """[WHERE YOU ARE] for the device being spoken to, if it has a room."""
    r = device_room(device)
    if not r:
        return ""
    return (f"[WHERE YOU ARE]\nThis device is in the {r}, so the person is there. 'Here', 'in here', "
            f"'this room' and things like 'the lights', 'the fan' or 'the TV' with no room named mean the {r}"
            f" - pass '{r}' as the area/room when you use the smart home. Music with no speaker named "
            f"plays on this device or the {r} speaker.")
