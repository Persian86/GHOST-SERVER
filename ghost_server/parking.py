"""Where cars stand, on each camera. Remembered over restarts and while Guard is off, so a car that was already
there is never announced as one pulling up, however its outline wobbles in headlights or at night.

A car has *arrived* only when it was first seen away from every place a car was standing, moved in steps, and stopped.
"""
from __future__ import annotations

import threading
import time

from . import store

KEY = "parked_cars"          # {camera: [{box, since, seen}]}
KEEP = 3 * 86400             # s: a place nobody has seen a car in for this long is forgotten
MOST = 12
SAVE_EVERY = 600
_lock = threading.RLock()
_spots: dict[str, list[dict]] | None = None
_path = ""
_saved_at = 0.0


def overlap(a: list, b: list) -> float:
    """How much of the smaller box lies in the other one: half a car lit by headlights is still that car."""
    if not a or not b:
        return 0.0
    ix = max(0, min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0]))
    iy = max(0, min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1]))
    small = min(a[2] * a[3], b[2] * b[3])
    return ix * iy / small if small > 0 else 0.0


SAME = .5
VACANT = 1800         # s: a car not seen for this long may have gone without anybody noticing


def _load() -> dict[str, list[dict]]:
    global _spots, _path
    here = str(store._db_path)
    if _spots is None or _path != here:
        got = store.get(KEY)
        _spots, _path = ({k: list(v) for k, v in got.items()} if isinstance(got, dict) else {}), here
    return _spots


def _save(now: float, force: bool = False) -> None:
    global _saved_at
    if force or now - _saved_at > SAVE_EVERY or now < _saved_at:
        _saved_at = now
        store.put(KEY, _load())


def at(cam: str, box: list) -> dict | None:
    """The remembered place this box is in."""
    with _lock:
        best = max(_load().get(cam, []), key=lambda s: overlap(s["box"], box), default=None)
        return best if best and overlap(best["box"], box) >= SAME else None


def _alike(a: list, b: list) -> bool:
    """Nearly the same outline, not just overlapping: a visitor can park close behind."""
    ix = max(0, min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0]))
    iy = max(0, min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1]))
    whole = a[2] * a[3] + b[2] * b[3] - ix * iy
    return whole > 0 and ix * iy / whole >= SAME


def occupied(cam: str, box: list, now: float) -> bool:
    """A car stood just here until a moment ago and nobody saw it leave: the tracker hopped on to it from passing traffic."""
    with _lock:
        return any(now - s["seen"] < VACANT and _alike(s["box"], box) for s in _load().get(cam, []))


def another(cam: str, box: list, place: list) -> bool:
    """Is this box a car standing somewhere else than [place]? Then the tracker swapped two parked cars; neither drove."""
    with _lock:
        return any(not _alike(s["box"], place) and _alike(s["box"], box) for s in _load().get(cam, []))


def stands(cam: str, box: list, now: float | None = None) -> None:
    """A car is standing here."""
    now = now or time.time()
    with _lock:
        spots = _load().setdefault(cam, [])
        spots[:] = [s for s in spots if now - s["seen"] < KEEP]
        found = at(cam, box)
        if found:
            found["seen"] = now
        else:
            spots.append({"box": [round(v) for v in box], "since": now, "seen": now})
            spots.sort(key=lambda s: -s["seen"])
            del spots[MOST:]
        _save(now, force=not found)


def left(cam: str, box: list, now: float | None = None) -> None:
    """The car that stood here has been seen driving off."""
    with _lock:
        spot = at(cam, box)
        if spot:
            _load()[cam].remove(spot)
            _save(now or time.time(), force=True)


class Trip:
    """What one tracked car has done so far."""
    STEP = .12           # moved: this share of its own size
    STEPS = 2            # one jump is the detector changing its mind; driving is several

    def __init__(self, cam: str, box: list, now: float, taken: bool = False) -> None:
        """[taken]: another car is being watched in that place right now, so this one is only passing in front of it."""
        self.cam, self.first, self.box, self.still = cam, list(box), list(box), now
        self.steps = 0
        self.known = bool(at(cam, box)) and not taken      # it was standing here before
        self.place = list(box) if self.known else []       # where it stands
        self.since = now                                   # when the car that left had come to stand there
        self.going: tuple[list, float] | None = None       # (where it stood, when it was first seen away from there)

    def see(self, box: list, now: float) -> None:
        if not box or not self.box:
            return
        size = max(1.0, (self.box[2] + self.box[3]) / 2)
        dx = (box[0] + box[2] / 2) - (self.box[0] + self.box[2] / 2)
        dy = (box[1] + box[3] / 2) - (self.box[1] + self.box[3] / 2)
        if (dx * dx + dy * dy) ** .5 >= self.STEP * size or overlap(self.box, box) < SAME:
            self.steps += 1
            self.still = now
            self.box = list(box)
        if self.place and self.steps >= self.STEPS and overlap(self.place, self.box) < SAME:
            self.going, self.place = (self.place, now), []

    def park(self, now: float) -> None:
        """It has stood long enough to belong here: remember the place. Moving about from now on isn't arriving."""
        if not self.known or not self.place:
            self.known, self.place, self.steps = True, list(self.box), 0
        self.going = None
        stands(self.cam, self.box, now)

    def drove_off(self, now: float, wait: float, still_there: bool) -> bool:
        """True once, when it has really gone from where it stood. [still_there]: a car is being watched in that place."""
        if not self.going or now - self.going[1] < wait:
            return False
        place, self.going = self.going[0], None
        if overlap(place, self.box) >= SAME:               # back where it was: it only looked different for a moment
            self.place, self.steps = place, 0
            return False
        if still_there or another(self.cam, self.box, place):
            return False
        spot = at(self.cam, place)
        self.since = spot["since"] if spot else now
        left(self.cam, place, now)
        return True

    def standing(self, now: float, settle: float) -> bool:
        return now - self.still >= settle

    def arrived(self, now: float, settle: float) -> bool:
        return (not self.known and self.steps >= self.STEPS and self.standing(now, settle)
                and overlap(self.first, self.box) < SAME and not occupied(self.cam, self.box, now))
