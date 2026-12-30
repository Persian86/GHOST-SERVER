"""A family car driving off while Guard is off: did one of the family leave with it?

Phones say who's home, a little late. So a car leaving waits a few minutes: when somebody's phone has left as well it was
them, and nothing is said. When everybody is still home, or nobody was, the household is told straight away and urgently.
A visitor's car leaving is no news: only cars that belong here count (a known plate, one that came when one of the family
came home, or one that stood here for hours).
"""
from __future__ import annotations

import threading
import time

from . import store

WAIT = 5 * 60            # s for a phone to say it has left
BEFORE = 5 * 60          # s: or somebody already "left" a little before their car did
LONG = 8 * 3600          # s: a car standing here this long isn't a visitor's
CAME_WITH = 10 * 60      # s between somebody coming home and the car standing still
MOVES = "home_moves"     # [[when, person, came home?]]
_lock = threading.Lock()
_home: dict[str, bool] = {}


def note(people: list[dict], now: float) -> None:
    """Remember who comes and goes."""
    with _lock:
        fresh = []
        for p in people:
            state, who = str(p.get("state") or ""), str(p.get("entity_id"))
            if state in ("", "unknown", "unavailable"):
                continue
            home = state == "home"
            if who in _home and _home[who] != home:
                fresh.append([now, who, home])
            _home[who] = home
        if fresh:
            store.put(MOVES, [m for m in (store.get(MOVES) or []) if now - m[0] < 7 * 86400][-60:] + fresh)


def belongs(whose: str, since: float, left: float) -> bool:
    return bool(whose) or left - since >= LONG or any(home and abs(since - at) <= CAME_WITH for at, _, home in store.get(MOVES) or [])


def decide(people: list[dict], left: float, ours: bool, now: float) -> str:
    """"fine" | "wait" | "alert" """
    known = [p for p in people if p.get("state") not in (None, "", "unknown", "unavailable")]
    if not ours:
        return "fine"
    if any(not home and at >= left - BEFORE for at, _, home in store.get(MOVES) or []):
        return "fine"
    if known and not any(p["state"] == "home" for p in known):
        return "alert"                                   # nobody was home to drive it
    if now - left < WAIT:
        return "wait"
    return "alert" if known else "fine"                  # nobody's place is known: can't tell


def _people() -> list[dict]:
    from . import tracking
    try:
        got = tracking.people()
    except Exception:  # noqa: BLE001 — Home Assistant is away
        return []
    note(got, time.time())
    return got


def on() -> bool:
    from . import guard
    s = guard.settings()
    return bool(s["vehicles"] and s["leaving"])


def tick() -> None:
    if on():
        _people()


def text(camera: str, kind: str, whose: str, plate: str, left: float, nobody_home: bool) -> str:
    when = time.strftime("%I:%M %p", time.localtime(left)).lstrip("0")
    return (f"{whose or 'A parked ' + kind} left the {camera} camera at {when}, "
            + ("and nobody's home." if nobody_home else "but everyone's phone is still home.")
            + (f" Number plate {plate}." if plate else "") + " If that isn't one of you, check now.")


def follow(cam, frame: bytes, kind: str, whose: str, plate: str, since: float, left: float, pause: float = 20) -> str:
    """Runs in its own thread: waits to see who left, then says it, or doesn't."""
    from . import guard
    ours = belongs(whose, since, left)
    while True:
        people = _people()
        said = decide(people, left, ours, time.time())
        if said == "alert":
            nobody = not any(p.get("state") == "home" for p in people)
            guard._alert(cam, frame, text(cam.name, kind, whose, plate, left, nobody), "guard_vehicle",
                         {"kind": kind, "left": True}, urgent=True)
        if said != "wait":
            return said
        time.sleep(pause)
