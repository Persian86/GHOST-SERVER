"""Turn the music down while Ghost listens, like an Echo does.

When a room screen starts a conversation, anything playing in that room (an Echo, a TV, any
Home Assistant media player in the same area) drops to a low volume, so Ghost hears the question
over the music. When the conversation ends, each player goes back to its own volume, unless
someone changed it in the meantime (then their choice stays).
"""
from __future__ import annotations

import json
import threading

from . import rooms, store

LOW = 0.12          # ducked volume (0–1): the music is still there, just under your voice
_lock = threading.Lock()
_ducked: dict[str, dict] = {}     # entity_id -> {"old": volume, "low": volume, "by": {device ids}}


def _players_in(room: str) -> list[str]:
    """Media players in the Home Assistant area with this room's name."""
    from .tools.home import _req
    tpl = ("{% set r = " + json.dumps(room) + " %}"
           "{{ ((area_entities(area_id(r)) if area_id(r) else []) | select('match', 'media_player\\\\.') | list) | tojson }}")
    resp = _req("POST", "/api/template", json={"template": tpl})
    if not 200 <= getattr(resp, "status_code", 200) < 300:
        return []
    try:
        out = json.loads(resp.text)
    except (ValueError, TypeError):
        return []
    return [e for e in out if isinstance(e, str) and e.startswith("media_player.")]


def _volume(st: dict) -> float | None:
    v = (st.get("attributes") or {}).get("volume_level")
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def duck(device_id: str) -> list[str]:
    """Lower what's playing in this device's room. Returns the players turned down."""
    if store.get("duck_music") is False:
        return []
    from .tools.home import _send, _states
    d = store.device(device_id)
    room = rooms.device_room(dict(d)) if d is not None else ""
    if not room:
        return []
    players = set(_players_in(room))
    if not players:
        return []
    done = []
    for st in _states():
        eid = st.get("entity_id")
        if eid not in players or st.get("state") != "playing":
            continue
        vol = _volume(st)
        with _lock:
            held = _ducked.get(eid)
            if held:                        # already down for another screen: just share it
                held["by"].add(device_id)
                done.append(eid)
                continue
        if vol is None or vol <= LOW:
            continue
        _send("media_player", "volume_set", {"entity_id": eid, "volume_level": LOW})
        with _lock:
            _ducked[eid] = {"old": vol, "low": LOW, "by": {device_id}}
        done.append(eid)
    return done


def restore(device_id: str) -> None:
    """Put back what this device turned down (when no other conversation still needs it low)."""
    from .tools.home import _send, _states
    with _lock:
        mine = [e for e, h in _ducked.items() if device_id in h["by"]]
        back = {}
        for eid in mine:
            _ducked[eid]["by"].discard(device_id)
            if not _ducked[eid]["by"]:
                back[eid] = _ducked.pop(eid)
    if not back:
        return
    now = {s.get("entity_id"): s for s in _states() if s.get("entity_id") in back}
    for eid, held in back.items():
        vol = _volume(now.get(eid) or {})
        # someone moved the volume while Ghost was listening: leave their choice
        if vol is not None and abs(vol - held["low"]) > 0.02:
            continue
        _send("media_player", "volume_set", {"entity_id": eid, "volume_level": held["old"]})
