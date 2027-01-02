"""Night watch for a bedroom: tells the owner's phone when somebody is out of bed during the hours set.

Only the model on this PC (local_brain.see) ever sees these pictures. They are never kept, and never sent to Gemini or Claude,
here or when somebody asks Ghost about that camera. If the model or the camera stops answering, the phone is told that
nobody is watching, rather than another AI being asked.

One look can be wrong, so it takes two in a row to say somebody is up, and four to say the bed is empty. Nothing more is
said until they're back in bed, except a reminder every quarter of an hour.
"""
from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass

from . import cameras, local_brain, store

EVERY, AGAIN_SOON = 20.0, 5.0            # seconds between looks; sooner when something seems to have changed
UP_LOOKS, GONE_LOOKS, BACK_LOOKS = 2, 4, 2
REMIND = 900.0
BLIND = 600.0                            # not able to look for this long: say so
DELIVER = 1800.0                         # how long an alert waits for the phone
ASK = ("This picture is from a camera in a child's bedroom, often in the dark in black and white. Look at the bed, then at the rest of the room. "
       'Answer with JSON: {"bed": "person" if somebody is lying or sitting in the bed, even mostly under the covers, "empty" if the bed clearly has '
       'nobody in it, otherwise "unsure", "up": true only if a real person is clearly standing, walking or sitting somewhere that is not the bed, '
       'otherwise false}. Toys, dolls, posters, clothes, pillows and shadows are not people.')

SHAPE = {"type": "object", "properties": {"bed": {"type": "string", "enum": ["person", "empty", "unsure"]}, "up": {"type": "boolean"}}, "required": ["bed", "up"]}


@dataclass
class Room:
    in_bed: bool = False                 # somebody has been seen in the bed tonight
    up: int = 0
    gone: int = 0
    back: int = 0
    told: float = 0.0                    # when the last alert went, 0 = nothing to follow up
    blind_since: float = 0.0
    blind_told: bool = False
    seen: str = ""
    at: float = 0.0
    error: str = ""


rooms: dict[str, Room] = {}
_waiting: list[tuple[float, str, str]] = []          # (when, camera, text) for a phone that was off


def names() -> list[str]:
    return [n.strip() for n in str(store.get("bed_cameras") or "").split(",") if n.strip()]


def private(cam: cameras.Cam) -> bool:
    """A camera whose pictures stay on this PC, whether or not the watch is switched on."""
    return any(cameras.same(cam, n) for n in names())


def on() -> bool:
    return store.get("bed_watch") is True and bool(names())


def hours() -> tuple[int, int]:
    """Start and end, in minutes after midnight."""
    from .quiet import parse_clock
    got = [parse_clock(store.get(k)) or d for k, d in (("bed_from", (22, 0)), ("bed_to", (6, 0)))]
    return tuple(h * 60 + m for h, m in got)


def watching(now: float | None = None) -> bool:
    from .quiet import _local
    t, (start, end) = _local(now), hours()
    m = t.hour * 60 + t.minute
    return on() and (start <= m < end if start < end else m >= start or m < end)


def look(cam: cameras.Cam) -> dict:
    """{"bed": person|empty|unsure, "up": bool}, from this PC's model. Anything else it says is an error, never a guess."""
    d = json.loads(local_brain.see(cameras.snapshot(cam, timeout=12), ASK, 60, SHAPE))
    if not isinstance(d, dict) or d.get("bed") not in ("person", "empty", "unsure") or not isinstance(d.get("up"), bool):
        raise RuntimeError("its answer made no sense")
    return d


def words(v: dict) -> str:
    return "Somebody is out of bed." if v["up"] else {"person": "Somebody is in bed.", "empty": "The bed is empty."}.get(v["bed"], "It can't tell.")


def step(r: Room, name: str, v: dict, now: float) -> str:
    """Take in one look → what to tell the phone, or ''."""
    r.seen, r.at, r.error, r.blind_since, r.blind_told = words(v), now, "", 0.0, False
    if v["up"]:
        r.up, r.gone, r.back = r.up + 1, 0, 0
    elif v["bed"] == "person":
        r.in_bed, r.up, r.gone, r.back = True, 0, 0, r.back + 1
        if r.back >= BACK_LOOKS:
            r.told = 0.0
    elif v["bed"] == "empty":
        r.up, r.back, r.gone = 0, 0, r.gone + 1
    if r.told and now - r.told < REMIND:
        return ""
    text = ""
    if r.up >= UP_LOOKS:
        text = f"Somebody is {'still ' if r.told else ''}out of bed in {name}."
    elif r.in_bed and r.gone >= GONE_LOOKS:
        text = f"The bed in {name} is {'still ' if r.told else ''}empty, and nobody is in view."
    if text:
        r.told = now
    return text


def blind(r: Room, name: str, e: Exception, now: float) -> str:
    """It couldn't look. Worth telling once it has gone on for a while."""
    r.error = cameras.redact(str(e))[:120] or type(e).__name__
    r.blind_since = r.blind_since or now
    if r.blind_told or now - r.blind_since < BLIND:
        return ""
    r.blind_told = True
    return f"I haven't been able to watch {name} for 10 minutes, so you won't be told if somebody gets up."


def tell(cam_name: str, text: str, now: float | None = None) -> bool:
    """To the owner's phone, through Do Not Disturb. Kept for a while if it's off."""
    from . import security
    if security.notify(text, title=cam_name, data={"action": "camera_alert", "camera": cam_name}):
        return True
    _waiting.append((time.time() if now is None else now, cam_name, text))
    return False


def deliver(now: float) -> None:
    from .quiet import _local
    held, _waiting[:] = list(_waiting), []
    for at, name, text in held:
        if now - at < DELIVER:
            from . import security
            late = f"At {_local(at).strftime('%H:%M')}: {text}" if now - at > 120 else text
            if not security.notify(late, title=name, data={"action": "camera_alert", "camera": name}):
                _waiting.append((at, name, text))


def once() -> float:
    """One look round every watched bedroom → seconds until the next."""
    now = time.time()
    if _waiting:
        deliver(now)
    if not watching(now):
        rooms.clear()                    # tomorrow night starts afresh
        return EVERY
    soon = False
    try:
        cams = {n: next((c for c in cameras.all_cameras() if cameras.same(c, n)), None) for n in names()}
    except Exception:  # noqa: BLE001 — Home Assistant is away
        cams = dict.fromkeys(names())
    for name, cam in cams.items():
        r = rooms.setdefault(name, Room())
        try:
            if cam is None:
                raise RuntimeError("that camera can't be found")
            text = step(r, cam.name, look(cam), now)
            soon |= not r.told and 0 < max(r.up / UP_LOOKS, r.gone / GONE_LOOKS if r.in_bed else 0) < 1
        except Exception as e:  # noqa: BLE001
            text = blind(r, name, e, now)
        if text:
            tell(cam.name if cam else name, text, now)
    return AGAIN_SOON if soon else EVERY


async def loop() -> None:
    while True:
        try:
            wait = await asyncio.to_thread(once)
        except Exception as e:  # noqa: BLE001
            print(f"[Ghost Server] bedroom watch: {type(e).__name__}")
            wait = EVERY
        await asyncio.sleep(wait)


def check() -> dict:
    """The admin page's Try it: what it sees now, in words, and a test alert."""
    out = []
    for n in names():
        cam = next((c for c in cameras.all_cameras() if cameras.same(c, n)), None)
        began = time.monotonic()
        try:
            if cam is None:
                raise RuntimeError("That camera can't be found.")
            out.append({"camera": cam.name, "ok": True, "says": words(look(cam)), "seconds": round(time.monotonic() - began, 1)})
        except Exception as e:  # noqa: BLE001
            out.append({"camera": n, "ok": False, "says": cameras.redact(str(e))[:160], "seconds": 0})
    from . import security
    sent = security.notify("This is a test. Alerts about somebody being out of bed look like this.", title=out[0]["camera"] if out else "Bedroom watch",
                           data={"action": "camera_alert", "camera": out[0]["camera"]} if out else None)
    return {"rooms": out, "sent": sent, "watching": watching()}
