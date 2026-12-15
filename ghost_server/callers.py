"""Call buttons: a press opens a camera on the tablets and Ghost says who's calling.

Zoey's caller is a Tuya alarm panel in Home Assistant. A press of her button turns it from
"disarmed" to "triggered" (changed_by SosButton1). While it stays "triggered" another press changes
nothing Home Assistant can see, so Ghost resets it (disarms it) a little after each call, ready for
the next one. Only the entities listed here are ever reset.

Admin page → Front door card → "Call buttons", one per line:
    alarm_control_panel.zoey_bedrrom_zoey_caller = Zoey Camera = Zoey's calling from her room
(entity = camera = what Ghost says; the last part is optional).
"""
from __future__ import annotations

import re
import threading
import time

from . import cameras, store

SETTING = "camera_callers"
RESET_AFTER = 15.0           # s: let the siren finish, then get ready for the next press
COOLDOWN = 10.0              # s: a held or double press is one call
_ON = {"triggered", "on", "pressed", "ringing"}
_last: dict[str, str] = {}
_fired: dict[str, float] = {}
_lock = threading.Lock()


def rules() -> list[dict]:
    out = []
    for line in str(store.get(SETTING) or "").splitlines():
        parts = [p.strip() for p in line.split("=")]
        if len(parts) < 2 or not re.fullmatch(r"[a-z_]+\.[a-z0-9_]+", parts[0]) or not parts[1]:
            continue
        out.append({"entity": parts[0], "camera": parts[1], "say": "=".join(parts[2:]).strip()[:200]})
    return out


def save(text: str) -> None:
    lines = [l.strip() for l in str(text or "").splitlines() if l.strip()][:10]
    for l in lines:
        parts = [p.strip() for p in l.split("=")]
        if len(parts) < 2 or not re.fullmatch(r"[a-z_]+\.[a-z0-9_]+", parts[0]) or not parts[1]:
            raise ValueError(f"Couldn't read {l!r}: write it as  entity = Camera name = what to say")
    store.put(SETTING, "\n".join(lines))


def _fires(entity: str, state: str, last: str | None) -> bool:
    if last is None:                          # first look after a restart: just remember it
        return False
    if entity.startswith("event."):           # an event entity's state is the time of the last press
        return state != last and state not in ("unknown", "unavailable", "")
    return state in _ON and last not in _ON


def check(states: dict[str, str], now: float | None = None) -> list[str]:
    """Feed the latest states; returns what was said for each call that went out."""
    now = now or time.time()
    said = []
    for r in rules():
        e = r["entity"]
        if e not in states:
            continue
        st = str(states[e])
        with _lock:
            last = _last.get(e)
            _last[e] = st
            fire = _fires(e, st, last) and now - _fired.get(e, 0) > COOLDOWN
            if fire:
                _fired[e] = now
        if fire:
            said.append(call(r))
            if e.startswith("alarm_control_panel."):
                threading.Timer(RESET_AFTER, reset, args=(e,)).start()
    return said


def call(rule: dict) -> str:
    """Open the camera on the tablets, picture to the phones, say it in the room you're in."""
    from . import door
    cam = next(iter(cameras.find(rule["camera"])), None) if rule["camera"] else None
    text = rule["say"] or f"{rule['camera']}: the call button was pressed."
    if cam is None:
        cam = cameras.Cam("caller", rule["camera"] or "Call button", "ha")
        door.deliver(text, cam, urgent=True, kind="caller")
        return text
    jpeg = b""
    try:
        jpeg = cameras.snapshot(cam, timeout=8)
    except Exception:  # noqa: BLE001
        pass
    door.deliver(text, cam, jpeg, urgent=True, kind="caller")   # a child calling gets through Do Not Disturb
    return text


def reset(entity: str) -> None:
    """Disarm the caller so the next press is a new call (only entities listed as call buttons)."""
    if entity not in {r["entity"] for r in rules()} or not entity.startswith("alarm_control_panel."):
        return
    try:
        from .tools.home import _req
        _req("POST", "/api/services/alarm_control_panel/alarm_disarm", json={"entity_id": entity})
        with _lock:
            _last[entity] = "disarmed"
    except Exception:  # noqa: BLE001
        pass


async def loop(every: float = 1.5) -> None:
    import asyncio
    while True:
        try:
            ents = [r["entity"] for r in rules()]
            if ents and store.get("ha_token"):
                def fetch(ents=ents):
                    from .tools.home import _req
                    got = {}
                    for e in ents:
                        r = _req("GET", f"/api/states/{e}")
                        if r.status_code == 200:
                            got[e] = r.json().get("state", "")
                    return got
                await asyncio.to_thread(check, await asyncio.to_thread(fetch))
        except Exception:  # noqa: BLE001
            pass
        await asyncio.sleep(every)
