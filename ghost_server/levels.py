""""A bit brighter", "blinds halfway", "fan on low": turning those into exact Home Assistant levels.

Everything is worked out as an absolute level from the device's present state, so the result can be
checked afterwards and a repeated request can't creep. Nothing here talks to Home Assistant.
"""
from __future__ import annotations

import math
import re

STEP = {"light": 20, "cover": 25, "fan": 0}           # "a bit"; a fan moves one speed
BIG = {"light": 40, "cover": 50, "fan": 0}            # "a lot"
_WORDS = {"off": 0, "closed": 0, "shut": 0, "none": 0, "min": 1, "minimum": 1, "lowest": 1, "low": 33, "quarter": 25,
          "third": 33, "half": 50, "halfway": 50, "medium": 50, "middle": 50, "mid": 50, "high": 100, "full": 100,
          "fully": 100, "max": 100, "maximum": 100, "highest": 100, "open": 100}
_UP = {"up", "more", "brighter", "faster", "open", "higher", "raise", "increase"}
_DOWN = {"down", "less", "dimmer", "darker", "slower", "close", "closed", "lower", "decrease"}

SET_POSITION, SET_SPEED = 4, 1                        # Home Assistant feature bits (cover, fan)
_BLIND_CLASSES = {"blind", "curtain", "shade"}
_ENTRY_WORDS = re.compile(r"garage|gate|door|window|roller|shutter|awning|entry|security", re.I)


def number(v) -> float | None:
    """50, "50%", "halfway" → 0–100. None when it isn't a level."""
    if v is None or isinstance(v, bool):
        return None
    s = str(v).strip().lower().rstrip("%").strip()
    if s in _WORDS:
        return float(_WORDS[s])
    try:
        n = float(s)
    except ValueError:
        return None
    return min(100.0, max(0.0, n)) if math.isfinite(n) else None


def direction(v) -> int:
    s = str(v or "").strip().lower()
    return 1 if s in _UP else -1 if s in _DOWN else 0


def everyday_blind(s: dict) -> bool:
    """An indoor blind or curtain, because Home Assistant says so. Anything that could be a way into the
    house (or that isn't labelled) is not, and keeps its confirmation."""
    a = s.get("attributes", {})
    return (s["entity_id"].startswith("cover.") and a.get("device_class") in _BLIND_CLASSES
            and not _ENTRY_WORDS.search(f"{s['entity_id']} {a.get('friendly_name') or ''}"))


def _features(a: dict) -> int:
    try:
        return int(a.get("supported_features") or 0)
    except (TypeError, ValueError):
        return 0


def can(s: dict) -> bool:
    """Whether this device has levels at all (a plain on/off light or plug hasn't)."""
    dom, a = s["entity_id"].split(".")[0], s.get("attributes", {})
    if s.get("state") in ("unavailable", "unknown"):
        return False
    if dom == "light":
        modes = a.get("supported_color_modes")
        return not modes or any(m not in ("onoff", "unknown") for m in modes)
    if dom == "fan":
        return bool(_features(a) & SET_SPEED) or a.get("percentage") is not None
    if dom == "cover":
        return bool(_features(a) & SET_POSITION) or a.get("current_position") is not None
    return False


def now(s: dict) -> float | None:
    """Its present level, 0–100."""
    dom, a = s["entity_id"].split(".")[0], s.get("attributes", {})
    try:
        if dom == "light":
            return 0.0 if s.get("state") != "on" else 100.0 if a.get("brightness") is None else float(a["brightness"]) / 2.55
        if dom == "fan":
            return 0.0 if s.get("state") != "on" else None if a.get("percentage") is None else float(a["percentage"])
        if dom == "cover":
            if a.get("current_position") is not None:
                return float(a["current_position"])
            return {"open": 100.0, "closed": 0.0}.get(s.get("state"))
    except (TypeError, ValueError):
        pass
    return None


def _speeds(a: dict) -> int:
    try:
        step = float(a.get("percentage_step") or 0)
    except (TypeError, ValueError):
        step = 0
    return max(1, round(100 / step)) if step > 0 else 100


def _fan(a: dict, want, turn: int, current: float | None) -> float:
    """The percentage of a real speed. "medium" on a 3-speed fan is speed 2."""
    n = _speeds(a)
    if n > 20:                                         # smooth fans: percentages are fine
        return min(100.0, max(1.0, (current or 0) + 20 * turn)) if turn else want
    if turn:
        i = math.ceil(round((current or 0) * n / 100, 3)) + turn
        i = max(1, min(n, i))
    else:
        i = max(1, min(n, round(want * n / 100) if want not in (1, 33) else 1)) if want else 0
    return float(math.floor(i * 100 / n))


def service(s: dict, level: float | None = None, turn: int = 0, amount=None) -> tuple[str, dict] | str:
    """→ (Home Assistant service, data), or "" when it's already there, or a sentence saying why not."""
    dom, a = s["entity_id"].split(".")[0], s.get("attributes", {})
    name = a.get("friendly_name") or s["entity_id"]
    data = {"entity_id": s["entity_id"]}
    cur = now(s)
    if not can(s):
        if dom == "cover" and level in (0.0, 100.0):    # open/close only, and that's all that was asked
            return ("open_cover" if level else "close_cover"), data
        return f"{name} can only be fully open or closed" if dom == "cover" else f"{name} only turns on and off"
    if turn:
        if cur is None:
            return f"{name} isn't saying what it's set to"
        by = number(amount)
        by = by if by else BIG[dom] if str(amount or "").strip().lower() in ("a lot", "lot", "much", "way") else STEP[dom]
        if dom == "fan":
            level = _fan(a, None, turn, cur)
        elif dom == "light":
            level = max(1.0, min(100.0, cur + by * turn))   # dimmer never means off
        else:
            level = max(0.0, min(100.0, cur + by * turn))
        if abs(level - cur) < 1.5:
            return ""
    elif dom == "fan" and level:
        level = _fan(a, level, 0, cur)
    level = int(round(level or 0))
    if dom == "light":
        return "turn_on", {**data, "brightness_pct": level}
    if dom == "fan":
        return ("set_percentage", {**data, "percentage": level}) if level else ("turn_off", data)
    return "set_cover_position", {**data, "position": level}
