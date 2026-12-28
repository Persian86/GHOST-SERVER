"""Parcels left at the door, and sounds that matter (a smoke alarm going off, glass breaking).

Parcels: Frigate's model has no "parcel", so when someone leaves the front door (a person event on a
door camera ends), Ghost looks at the camera a little later and asks the vision model whether a parcel
was left on the ground. Yes → a picture on the owner's phone ("📦 A parcel was left at the Door Bell")
and a line in Seen today. At most one parcel message per camera every PARCEL_GAP.

Sounds: Frigate listens on the cameras' microphones (audio detection, set up by frigate.managed()) and
Ghost reads its sound events. A smoke or fire alarm sound goes to every family phone as a safety alert
(through Do Not Disturb, like a smoke sensor); glass breaking or screaming goes to the owner's phone.
Each camera and sound is reported at most once per SOUND_GAP.

Settings: parcel_cameras ("" = every camera with "door" in its name), parcel_watch (on), sound_watch (on).
"""
from __future__ import annotations

import base64
import threading
import time

from . import store

PARCEL_GAP = 30 * 60
PARCEL_WAIT = 25                 # s after the person leaves: the parcel is on the ground, the door's shut
SOUND_GAP = 10 * 60
SOUND_POLL = 20
SAFETY_SOUNDS = {"smoke_detector": "a smoke alarm", "fire_alarm": "a fire alarm"}
ALERT_SOUNDS = {"glass": "glass breaking", "shatter": "something shattering", "scream": "screaming"}
LISTEN = sorted(SAFETY_SOUNDS) + sorted(ALERT_SOUNDS)
PARCEL_PROMPT = ("This is a front-door security camera. Is there a delivered parcel, package, box or delivery bag "
                 "left on the ground, doorstep or porch? Ignore anything a person is still holding. "
                 "Reply with only YES or NO.")

_lock = threading.Lock()
_state: dict = {"parcel_at": {}, "parcel_there": set(), "sound_at": {}, "sound_after": 0.0, "checking": set()}


def _recent(seen: dict, key: str, now: float, gap: float) -> bool:
    return key in seen and now - seen[key] < gap


def _on(key: str) -> bool:
    return str(store.get(key) if store.get(key) is not None else "on").lower() not in ("off", "0", "false", "no")


def parcel_cameras() -> list[str]:
    from . import cameras, frigate
    names = list(frigate.camera_names().values())
    picked = [n.strip() for n in str(store.get("parcel_cameras") or "").split(",") if n.strip()]
    if picked:                                         # a name it had before counts too
        cams = {c.name: c for c in frigate._now["cams"]}
        return [n for n in names if any(p.lower() == n.lower() or (n in cams and cameras.same(cams[n], p)) for p in picked)]
    return [n for n in names if "door" in n.lower()]


# ── who hears about it ──────────────────────────────────────────────────────
def _send(msg: dict, everyone: bool = False) -> int:
    """To the owner's phone (or the owner's devices if no phone is on); everyone = every family phone."""
    from . import quiet
    from .hub import hub
    if everyone:
        targets = [c for c in hub.online() if c.kind == "phone"]
    else:
        mine = [c for c in hub.online() if quiet.is_mine(c.kind, c.name)]
        targets = [c for c in mine if c.kind == "phone"] or mine
    sent = 0
    for c in targets:
        try:
            if hub.send_sync(c.device_id, msg):
                sent += 1
        except Exception:  # noqa: BLE001
            pass
    return sent


# ── parcels ─────────────────────────────────────────────────────────────────
def on_frigate(ev: dict, cam: str) -> None:
    """A person event ending on a door camera → look for a parcel a little later."""
    a = ev.get("after") or {}
    if ev.get("type") != "end" or a.get("label") != "person" or a.get("false_positive") or not _on("parcel_watch"):
        return
    if cam not in parcel_cameras():
        return
    with _lock:
        if cam in _state["checking"] or _recent(_state["parcel_at"], cam, time.time(), PARCEL_GAP):
            return
        _state["checking"].add(cam)
    fcam = str(a.get("camera") or "")
    threading.Thread(target=_later, args=(cam, fcam), daemon=True, name="parcel-check").start()


def _later(cam: str, fcam: str) -> None:
    try:
        time.sleep(PARCEL_WAIT)
        check_parcel(cam, fcam)
    finally:
        with _lock:
            _state["checking"].discard(cam)


def _frame(fcam: str) -> bytes:
    from . import frigate
    if not fcam.replace("_", "").isalnum():
        return b""
    try:
        with frigate._http() as c:
            r = c.get(f"/api/{fcam}/latest.jpg", params={"h": 720})
            return r.content if r.status_code == 200 and r.content[:2] == b"\xff\xd8" else b""
    except Exception:  # noqa: BLE001
        return b""


def _looks_like_parcel(jpeg: bytes) -> bool:
    from .tools.brain import claude
    img = base64.b64encode(jpeg).decode()
    text, _ = claude(fast=True).complete([{"role": "user", "content": [
        {"type": "text", "text": PARCEL_PROMPT},
        {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{img}"}}]}], max_tokens=5)
    return str(text or "").strip().upper().startswith("YES")


def check_parcel(cam: str, fcam: str, now: float | None = None) -> bool:
    jpeg = _frame(fcam)
    if not jpeg:
        return False
    try:
        there = _looks_like_parcel(jpeg)
    except Exception:  # noqa: BLE001 — no vision model right now: say nothing rather than guess
        return False
    now = time.time() if now is None else now
    with _lock:
        if not there:
            _state["parcel_there"].discard(cam)       # gone (collected): the next one is news
            return False
        # The same parcel still sitting there when someone else walks past isn't a new parcel.
        if cam in _state["parcel_there"] or _recent(_state["parcel_at"], cam, now, PARCEL_GAP):
            return False
        _state["parcel_at"][cam] = now
        _state["parcel_there"].add(cam)
    from .watcher import save_picture
    pic = save_picture(cam, jpeg, prefix="parcel")
    text = f"A parcel was left at the {cam} at {time.strftime('%-I:%M %p', time.localtime(now)).lower()}."
    store.add_event("", "parcel", {"text": text, "camera": cam, "picture": pic})
    _send({"type": "say", "from": f"{cam} camera", "text": text, "camera": cam, "picture": pic, "urgent": False,
           "at": now})
    return True


# ── sounds ──────────────────────────────────────────────────────────────────
def sound_events(evs: list[dict], names: dict, now: float) -> list[tuple[str, str, str]]:
    """New Frigate sound events → [(label, camera, words)], once per camera and sound per SOUND_GAP."""
    out = []
    for e in sorted(evs or [], key=lambda e: e.get("start_time") or 0):
        label, cam = str(e.get("label") or ""), names.get(str(e.get("camera") or ""))
        if not cam or label not in LISTEN or e.get("false_positive"):
            continue
        at = float(e.get("start_time") or now)
        _state["sound_after"] = max(_state["sound_after"], at)
        key = f"{cam}|{label}"
        if _recent(_state["sound_at"], key, at, SOUND_GAP):
            continue
        _state["sound_at"][key] = at
        out.append((label, cam, SAFETY_SOUNDS.get(label) or ALERT_SOUNDS[label]))
    return out


def report_sound(label: str, cam: str, words: str) -> None:
    where = f"the {cam} camera"
    if label in SAFETY_SOUNDS:
        text = f"The {cam} camera heard {words}. Check the house now."
        store.add_security_event(f"Heard {words} at the {cam}", level="warn")
        store.add_event("", "sound_alert", {"text": f"Heard {words} at the {cam}", "camera": cam})
        _send({"type": "say", "safety": True, "from": "Ghost", "text": text, "at": time.time()}, everyone=True)
    else:
        text = f"{words[0].upper() + words[1:]} heard by {where}."
        store.add_security_event(f"Heard {words} at the {cam}", level="warn")
        store.add_event("", "sound_alert", {"text": f"Heard {words} at the {cam}", "camera": cam})
        _send({"type": "say", "from": f"{cam} camera", "text": text, "camera": cam, "urgent": True, "at": time.time()})


def sound_tick(now: float | None = None) -> int:
    from . import frigate
    if not frigate.enabled() or not _on("sound_watch"):
        return 0
    now = time.time() if now is None else now
    if not _state["sound_after"]:
        _state["sound_after"] = now - 60            # starting up: don't replay old sounds
    with frigate._http() as c:
        evs = c.get("/api/events", params={"labels": ",".join(LISTEN), "after": int(_state["sound_after"]),
                                           "limit": 50, "include_thumbnails": 0}).json()
    found = sound_events(evs if isinstance(evs, list) else [], frigate.camera_names(), now)
    for label, cam, words in found:
        report_sound(label, cam, words)
    return len(found)


def _sound_loop() -> None:
    import logging
    log = logging.getLogger("ghost.homewatch")
    while True:
        try:
            sound_tick()
        except Exception as e:  # noqa: BLE001
            log.debug("sound check: %s", e)
        time.sleep(SOUND_POLL)


def boot() -> None:
    from . import frigate
    frigate.on_event(on_frigate)
    threading.Thread(target=_sound_loop, daemon=True, name="sound-watch").start()
