"""Music follows you: when you talk to Ghost in another room, the music moves with you.

Off unless you turn it on ("music, follow me"). "Move the music here" works any time. The
speaker for a room is the Spotify speaker named after it ("Kitchen Echo" for the Kitchen,
"Bedroom Echo" for the Master Bedroom when it's the only bedroom one), or one picked on the
admin page (Rooms → Spotify speaker).
"""
from __future__ import annotations

import re
import time

from . import rooms, store

_last_move = {"at": 0.0}


def _words(s: str) -> set[str]:
    return set(re.sub(r"[^a-z0-9 ]+", " ", str(s or "").lower().replace("'s", "")).split()) - {"the", "room"}


def _ha_speakers() -> list[dict]:
    """Echos and other speakers Home Assistant reports, with the area each is in."""
    from .hub import hub
    out = []
    for c in list(hub.conns.values()):
        out += [x for x in (c.info.get("speakers") or []) if isinstance(x, dict)]
    return out


def _by_ha_area(room: str, speakers: list[dict], ha: list[dict]) -> dict | None:
    """The Spotify speaker whose Echo sits in this room in Home Assistant ("adam's 2nd Echo" in the
    Kitchen area), so names like "adam's Echo" still land in the right room."""
    names = {_norm_name(x.get("name")) for x in ha if str(x.get("area") or "").strip().lower() == room.strip().lower()}
    hits = [s for s in speakers if _norm_name(s["name"]) in names]
    if len(hits) > 1:                       # an Echo and a Fire TV in one room: the Echo plays music
        hits = [s for s in hits if "echo" in _norm_name(s["name"])] or hits
    return hits[0] if len(hits) == 1 else None


def _norm_name(s) -> str:
    return " ".join(re.sub(r"[^a-z0-9 ]+", " ", str(s or "").lower().replace("’", "'")).split())


def speaker_for(room: str, speakers: list[dict]) -> dict | None:
    """The Spotify speaker that belongs to a room, or None."""
    if not room:
        return None
    chosen = (store.get("room_speakers") or {}).get(room)
    if chosen:
        hit = next((s for s in speakers if s["name"].lower() == str(chosen).lower()), None)
        if hit:
            return hit
    by_area = _by_ha_area(room, speakers, _ha_speakers())
    if by_area:
        return by_area
    want = _words(room)
    full = [s for s in speakers if want and want <= _words(s["name"])]
    if full:
        return min(full, key=lambda s: len(s["name"]))
    # "Zoey Bedroom" ↔ "Zoey's Echo Dot", "Master Bedroom" ↔ "Bedroom Echo": the room's words in
    # order (the first is usually the most particular), taking one only if a single speaker has it
    order = [w for w in re.sub(r"[^a-z0-9 ]+", " ", room.lower().replace("'s", "")).split() if w in want]
    for word in order:
        hits = [s for s in speakers if word in _words(s["name"])]
        if len(hits) == 1:
            return hits[0]
    return None


def move_to_room(room: str) -> str:
    """Move whatever Spotify is playing to the room's speaker. Returns what to say."""
    from . import spotify
    if not spotify.connected():
        return "Spotify isn't connected, so I can't move the music."
    if not room:
        return "I'm not sure which room you're in. Say the speaker, like 'move the music to the kitchen Echo'."
    st = spotify.state(fresh=True)
    if not st.get("item"):
        return "Nothing is playing on Spotify right now."
    target = speaker_for(room, spotify.devices())
    if target is None:
        return f"I can't find a Spotify speaker for the {room}. Pick one on the admin page under Rooms."
    if (st.get("device") or {}).get("id") == target["id"]:
        return f"It's already playing on {target['name']}."
    spotify.control("transfer", device_id=target["id"])
    _last_move["at"] = time.time()
    return f"Moved the music to {target['name']}."


def on_wake(device_id: str) -> None:
    """A device just answered 'Hey Ghost'. With follow-me on, bring the music to that room."""
    from . import spotify
    following = store.get("music_follow") or time.time() < float(store.get("music_follow_until") or 0)
    if not following or not spotify.connected():
        return
    d = store.device(device_id)
    room = rooms.device_room(dict(d)) if d is not None else ""
    if not room or time.time() - _last_move["at"] < 20:
        return
    try:
        st = spotify.state(fresh=True)
        if not st.get("playing"):
            return
        target = speaker_for(room, spotify.devices())
        if target and (st.get("device") or {}).get("id") != target["id"]:
            spotify.control("transfer", device_id=target["id"])
            _last_move["at"] = time.time()
    except Exception:  # noqa: BLE001 — never get in the way of answering
        pass
