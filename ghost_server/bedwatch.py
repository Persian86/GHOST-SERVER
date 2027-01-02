"""Night watch for a bedroom: tells the owner's phone when somebody is out of bed during the hours set.

Only the model on this PC (local_brain.see) ever sees these pictures. They are never kept, and never sent to Gemini or Claude,
here or when somebody asks Ghost about that camera. If the model or the camera stops answering, the phone is told that
nobody is watching, rather than another AI being asked.

The only alert is somebody being up once there has been somebody in the bed: whoever was in it, or somebody who walked in. A room
nobody has gone to bed in is quiet, and so is an empty bed. It's said once, until somebody is in bed and nobody is up.

Every few seconds a picture is compared with the one before, which takes no AI. Movement makes the model look straight away, and
then one look is enough; without any it looks now and then, and it takes two in a row, as one can be wrong.
"""
from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass

from . import cameras, local_brain, store

GLANCE = 3.0                             # seconds between pictures compared for movement
EVERY = 10.0                             # seconds between the model's looks when nothing moves
STIRRING = 15.0                          # seconds it keeps looking at every picture after something moved
UP_LOOKS, BED_LOOKS = 2, 2
SETTLED_LOOKS = 20                       # a dark room where it can't make out the bed: nobody up for this many looks means they're in it
BLIND = 600.0                            # not able to look for this long: say so
DELIVER = 1800.0                         # how long an alert waits for the phone
ASK = ("This picture is from a camera in a child's bedroom, often in the dark in black and white. Look at the bed, then at the rest of the room. "
       'Answer with JSON: {"bed": "person" if somebody is lying or sitting in the bed, even mostly under the covers, "empty" if the bed clearly has '
       'nobody in it, otherwise "unsure", "up": true only if a real person is clearly standing, walking or sitting somewhere that is not the bed, '
       'otherwise false}. Toys, dolls, posters, clothes, pillows and shadows are not people.')

SHAPE = {"type": "object", "properties": {"bed": {"type": "string", "enum": ["person", "empty", "unsure"]}, "up": {"type": "boolean"}}, "required": ["bed", "up"]}


@dataclass
class Room:
    in_bed: bool = False                 # somebody is in the bed, so getting up is news
    up: int = 0
    bed: int = 0
    gone: int = 0
    still: int = 0
    blind_since: float = 0.0
    blind_told: bool = False
    seen: str = ""
    at: float = 0.0
    error: str = ""
    told: bool = False                   # said, and somebody is still up
    small: object = None                 # the last picture, shrunk to a few grey squares
    moved: float = 0.0
    looked: float = 0.0


rooms: dict[str, Room] = {}
DIARY = "bed_diary"                      # what it saw, in words and never pictures, whenever that changed: [when, camera, words]
_waiting: list[tuple[float, str, str]] = []          # (when, camera, text) for a phone that was off


def note(at: float, name: str, text: str) -> None:
    store.put(DIARY, [*(store.get(DIARY) or []), [at, name, text]][-300:])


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


def look(cam: cameras.Cam, jpeg: bytes | None = None) -> dict:
    """{"bed": person|empty|unsure, "up": bool}, from this PC's model. Anything else it says is an error, never a guess."""
    d = json.loads(local_brain.see(jpeg or cameras.snapshot(cam, timeout=12), ASK, 60, SHAPE))
    if not isinstance(d, dict) or d.get("bed") not in ("person", "empty", "unsure") or not isinstance(d.get("up"), bool):
        raise RuntimeError("its answer made no sense")
    return d


def squares(jpeg: bytes):
    """A picture as 48 by 27 grey squares: small enough that a noisy night picture looks the same twice."""
    import io

    import numpy as np
    from PIL import Image, ImageFilter
    im = Image.open(io.BytesIO(jpeg)).convert("L")
    im.thumbnail((384, 384))
    return np.asarray(im.filter(ImageFilter.BoxBlur(3)).resize((48, 27), Image.BOX), dtype=np.float32)


def movement(before, now) -> bool:
    """Has anything the size of a person moved? The whole picture getting lighter or darker doesn't count."""
    import numpy as np
    d = now - before
    d = np.abs(d - np.median(d))
    return int((d > 12).sum()) >= 16


def words(v: dict) -> str:
    if v["up"]:
        return "Somebody is up, and somebody is in bed." if v["bed"] == "person" else "Somebody is out of bed."
    return {"person": "Somebody is in bed.", "empty": "The bed is empty."}.get(v["bed"], "It can't tell.")


def step(r: Room, name: str, v: dict, now: float, moving: bool = False) -> str:
    """Take in one look → what to tell the phone, or ''. [moving]: something had just moved, so one look is enough."""
    if r.seen != words(v):
        note(now, name, words(v))
    r.seen, r.at, r.error, r.blind_since, r.blind_told = words(v), now, "", 0.0, False
    if v["up"]:
        r.up, r.still = r.up + 1, 0
        r.bed = 0
        r.gone = r.gone + 1 if v["bed"] == "empty" else 0
        if r.told and r.in_bed and r.gone >= UP_LOOKS:            # somebody was with them, and now the bed is empty as well
            r.in_bed = False
            return f"Somebody has got out of bed in {name}."
        if r.told or not r.in_bed or (r.up < UP_LOOKS and not moving):
            return ""
        r.told = True
        r.in_bed = v["bed"] == "person"
        return (f"Somebody is up in {name}, and there's still somebody in bed." if r.in_bed else f"Somebody has got out of bed in {name}.")
    r.up = 0
    r.bed = r.bed + 1 if v["bed"] == "person" else 0
    r.still = r.still + 1 if v["bed"] == "unsure" else 0
    if r.bed >= BED_LOOKS or r.still >= SETTLED_LOOKS:
        r.in_bed, r.told = True, False
    return ""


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


def once() -> bool:
    """One glance round every watched bedroom → whether the model was asked to look."""
    now = time.time()
    if _waiting:
        deliver(now)
    if not watching(now):
        rooms.clear()                    # tomorrow night starts afresh
        return False
    asked = False
    try:
        cams = {n: next((c for c in cameras.all_cameras() if cameras.same(c, n)), None) for n in names()}
    except Exception:  # noqa: BLE001 — Home Assistant is away
        cams = dict.fromkeys(names())
    for name, cam in cams.items():
        r, text = rooms.setdefault(name, Room()), ""
        try:
            if cam is None:
                raise RuntimeError("that camera can't be found")
            jpeg = cameras.snapshot(cam, timeout=12)
            small, before = squares(jpeg), r.small
            r.small = small
            if before is not None and movement(before, small):
                if now - r.moved > STIRRING:
                    note(now, cam.name, "Something moved.")
                r.moved = now
            moving = now - r.moved < STIRRING
            if moving or (r.in_bed and 0 < r.up < UP_LOOKS) or now - r.looked >= EVERY:
                r.looked, asked = now, True
                text = step(r, cam.name, look(cam, jpeg), now, moving)
        except Exception as e:  # noqa: BLE001
            text = blind(r, name, e, now)
        if text:
            sent = tell(cam.name if cam else name, text, now)
            note(now, cam.name if cam else name, ("Told your phone: " if sent else "Your phone wasn't connected to be told: ") + text)
    return asked


async def loop() -> None:
    while True:
        began = time.monotonic()
        try:
            if await asyncio.to_thread(once) and not any(time.time() - r.moved < STIRRING for r in rooms.values()):
                await asyncio.to_thread(local_brain.again)
        except Exception as e:  # noqa: BLE001
            print(f"[Ghost Server] bedroom watch: {type(e).__name__}")
        await asyncio.sleep(max(1.0, GLANCE - (time.monotonic() - began)) if rooms else 15)


def lately() -> list[str]:
    """What it saw, newest first."""
    from .quiet import _local
    return [f"{_local(at).strftime('%a %H:%M:%S')}  {text}" + (f" ({name})" if len(names()) > 1 else "") for at, name, text in reversed(store.get(DIARY) or [])]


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
    return {"rooms": out, "sent": sent, "watching": watching(), "lately": lately()}
