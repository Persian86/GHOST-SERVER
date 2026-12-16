"""Home Assistant automations made by asking Ghost: "when I get home after dark, turn on the porch light".

Ghost turns the request into a small, plain automation — one trigger, optional conditions, a few
on/off/scene actions — and saves it in Home Assistant, where it shows (and can be edited) like any other,
named "Ghost: …". Ghost reads the plan back and only saves it once you say yes.

Kept deliberately narrow: lights, switches, fans, scenes, media players, climate and helpers. Locks,
the alarm, doors and garage covers, scripts, buttons and other automations are never actions — those
stay with Home Assistant and the alarm's own app. Child and guest devices can't make automations, and
other adults need the owner's yes for anything that names a lock, gate or garage (access.authorize_action).
"""
from __future__ import annotations

import re
import secrets

PREFIX = "ghost_"
ACTION_DOMAINS = {"light", "switch", "fan", "scene", "media_player", "climate", "input_boolean", "humidifier"}
TRIGGER_DOMAINS = {"binary_sensor", "light", "switch", "fan", "media_player", "input_boolean", "sensor"}
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_HHMM = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")


class Problem(ValueError):
    """Something in the request Ghost can't turn into an automation (said back to the user)."""


def _hhmm(t: str) -> str:
    m = _HHMM.match(str(t or "").strip())
    if not m:
        raise Problem("Give times as HH:MM, like 18:30.")
    return f"{int(m.group(1)):02d}:{m.group(2)}:00"


def _one(states, name: str, domains: set, what: str) -> dict:
    from .tools.home import match_entities
    hits = match_entities(states, str(name or ""), tuple(sorted(domains)))
    if not hits:
        raise Problem(f"I couldn't find {what} called '{name}'.")
    return hits[0]


def _label(s: dict) -> str:
    return (s.get("attributes") or {}).get("friendly_name") or s["entity_id"]


def build(states: list[dict], when: dict, actions: list[dict], only_if: list[str] | None = None,
          days: list[str] | None = None, between: str = "", off_after_minutes: int = 0) -> tuple[dict, str, list[str]]:
    """→ (Home Assistant automation config without id/alias, plain-English plan, entity ids it names)."""
    kind = str((when or {}).get("type") or "").lower()
    names: list[str] = []
    said = ""
    if kind == "time":
        at = _hhmm(when.get("at"))
        trig = {"trigger": "time", "at": at}
        said = f"at {at[:5]}"
    elif kind in ("sunset", "sunrise"):
        off = int(when.get("offset_minutes") or 0)
        if abs(off) > 240:
            raise Problem("Keep the offset within 4 hours of sunset or sunrise.")
        trig = {"trigger": "sun", "event": kind}
        if off:
            trig["offset"] = f"{'-' if off < 0 else ''}{abs(off) // 60:02d}:{abs(off) % 60:02d}:00"
        said = (f"{abs(off)} minutes {'before' if off < 0 else 'after'} {kind}" if off else f"at {kind}")
    elif kind in ("arrive", "leave"):
        p = _one(states, when.get("person"), {"person"}, "a person")
        names.append(p["entity_id"])
        trig = ({"trigger": "state", "entity_id": p["entity_id"], "to": "home"} if kind == "arrive"
                else {"trigger": "state", "entity_id": p["entity_id"], "from": "home"})
        said = f"when {_label(p)} {'gets home' if kind == 'arrive' else 'leaves home'}"
    elif kind == "everyone_leaves":
        trig = {"trigger": "state", "entity_id": "zone.home", "to": "0"}
        said = "when everyone has left"
    elif kind == "first_home":
        trig = {"trigger": "numeric_state", "entity_id": "zone.home", "above": 0}
        said = "when the first person gets home"
    elif kind in ("device_on", "device_off"):
        d = _one(states, when.get("device"), TRIGGER_DOMAINS, "a device or sensor")
        names.append(d["entity_id"])
        trig = {"trigger": "state", "entity_id": d["entity_id"], "to": "on" if kind == "device_on" else "off"}
        said = f"when {_label(d)} turns {'on' if kind == 'device_on' else 'off'}"
    else:
        raise Problem("Say when it should happen: a time, sunset or sunrise, someone arriving or leaving, "
                      "everyone leaving, the first person home, or a device or sensor turning on or off.")

    conds, said_if = [], []
    for c in only_if or []:
        c = str(c).lower()
        if c == "after_dark":
            conds.append({"condition": "state", "entity_id": "sun.sun", "state": "below_horizon"})
            said_if.append("it's dark")
        elif c == "someone_home":
            conds.append({"condition": "numeric_state", "entity_id": "zone.home", "above": 0})
            said_if.append("someone's home")
        elif c == "nobody_home":
            conds.append({"condition": "state", "entity_id": "zone.home", "state": "0"})
            said_if.append("nobody's home")
        elif c:
            raise Problem("Conditions can be: after dark, someone home or nobody home.")
    if between:
        a, _, b = str(between).partition("-")
        conds.append({"condition": "time", "after": _hhmm(a), "before": _hhmm(b)})
        said_if.append(f"between {a.strip()} and {b.strip()}")
    if days:
        wd = [d[:3].lower() for d in days if d[:3].lower() in DAYS]
        if not wd:
            raise Problem("Days are mon, tue, wed, thu, fri, sat, sun.")
        conds.append({"condition": "time", "weekday": wd})
        said_if.append("on " + ", ".join(d.title() for d in wd))

    acts, said_do, targets = [], [], []
    if not actions:
        raise Problem("Say what it should do: turn something on or off, or set a scene.")
    for a in actions[:6]:
        verb = str(a.get("action") or "").lower()
        if verb not in ("turn_on", "turn_off", "toggle", "scene"):
            raise Problem("Each step turns something on or off, toggles it, or sets a scene.")
        doms = {"scene"} if verb == "scene" else ACTION_DOMAINS - {"scene"}
        d = _one(states, a.get("device"), doms, "a scene" if verb == "scene" else "a light, switch or device")
        eid = d["entity_id"]
        dom = eid.split(".")[0]
        if dom not in ACTION_DOMAINS:                                   # match_entities is filtered, but be sure
            raise Problem(f"I can't put {_label(d)} in an automation.")
        names.append(eid)
        targets.append(eid)
        if verb == "scene":
            acts.append({"action": "scene.turn_on", "target": {"entity_id": eid}})
            said_do.append(f"set the {_label(d)} scene")
            continue
        step = {"action": f"{'light' if dom == 'light' else 'homeassistant'}.{verb}", "target": {"entity_id": eid}}
        bright = a.get("brightness")
        if dom == "light" and verb == "turn_on" and bright not in (None, ""):
            step["data"] = {"brightness_pct": max(1, min(100, int(bright)))}
        acts.append(step)
        said_do.append(f"{verb.replace('_', ' ')} {_label(d)}" + (f" at {step['data']['brightness_pct']}%" if "data" in step else ""))
    off_after = int(off_after_minutes or 0)
    if off_after:
        if not 1 <= off_after <= 720:
            raise Problem("Turn-off delays can be 1 minute to 12 hours.")
        ons = [t for t, a in zip(targets, actions) if str(a.get("action")).lower() == "turn_on"]
        if ons:
            acts.append({"delay": {"minutes": off_after}})
            acts.append({"action": "homeassistant.turn_off", "target": {"entity_id": ons}})
            said_do.append(f"then turn {'it' if len(ons) == 1 else 'them'} off after {off_after} minutes")

    plan = f"{said[0].upper() + said[1:]}{(', if ' + ' and '.join(said_if)) if said_if else ''}: {', '.join(said_do)}."
    cfg = {"triggers": [trig], "conditions": conds, "actions": acts, "mode": "restart" if off_after else "single"}
    return cfg, plan, names


def new_id(alias: str) -> str:
    return PREFIX + (re.sub(r"[^a-z0-9]+", "_", alias.lower()).strip("_")[:40] or "automation") + "_" + secrets.token_hex(3)


def save(alias: str, cfg: dict, request: str) -> str:
    from .tools.home import _req
    aid = new_id(alias)
    body = {"id": aid, "alias": f"Ghost: {alias.strip()[:80]}",
            "description": ("Made by Ghost from: " + request.strip())[:400], **cfg}
    r = _req("POST", f"/api/config/automation/config/{aid}", json=body)
    if not 200 <= r.status_code < 300:
        raise RuntimeError(f"Home Assistant didn't save it ({r.status_code}).")
    return aid


def mine(states: list[dict]) -> list[dict]:
    out = []
    for s in states:
        a = s.get("attributes") or {}
        if s["entity_id"].startswith("automation.") and str(a.get("id") or "").startswith(PREFIX):
            out.append({"id": a["id"], "name": str(a.get("friendly_name") or "").removeprefix("Ghost: "),
                        "on": s.get("state") == "on", "entity": s["entity_id"]})
    return out


def remove(aid: str) -> None:
    from .tools.home import _req
    if not re.fullmatch(PREFIX + r"[a-z0-9_]+", aid or ""):
        raise Problem("I can only remove automations Ghost made.")
    r = _req("DELETE", f"/api/config/automation/config/{aid}")
    if not 200 <= r.status_code < 300:
        raise RuntimeError(f"Home Assistant didn't remove it ({r.status_code}).")
