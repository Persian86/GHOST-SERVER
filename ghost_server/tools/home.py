"""Home Assistant — ported from Ghost Desktop's plugin, settings from the server store."""
from __future__ import annotations

import re
import time

from . import Ctx, tool
from .. import store, action_feedback, levels


def _done(what, **facts):
    return f"Done ({what}). " + "; ".join(f"{k}: {v}" for k, v in facts.items())


def _failed(what, why):
    return f"Couldn't {what}: {why}"


_SENSITIVE = {("lock", "unlock"), ("lock", "open"), ("alarm_control_panel", "alarm_disarm"),
              ("cover", "open_cover")}
# Free text sent to Home Assistant's own assistant ("ask", or a device Ghost couldn't match) gets the
# same spoken-confirmation gate as the locks and alarm Ghost controls itself.
_SECURITY_WORDS = re.compile(r"\b(unlock|disarm|unarm|deactivate|open\s+(the\s+)?(garage|gate|front|back|side|door|roller)|"
                             r"(alarm|security|siren)\s+off|turn\s+off\s+(the\s+)?(alarm|security))", re.I)


def _needs_confirm(text: str, parameters: dict) -> str:
    if _SECURITY_WORDS.search(text or "") and not parameters.get("confirmed"):
        return ("CONFIRMATION NEEDED: that's a security action (a lock, the alarm or a door). "
                "Ask the user to confirm out loud, then call again with confirmed=true.")
    return ""


_COLORS = {"warm white": {"color_temp_kelvin": 2700}, "cool white": {"color_temp_kelvin": 5500},
           "white": {"color_temp_kelvin": 4000}}


# ─────────────────────────────────────────────────────────────────────────────
def _cfg(cfg: dict | None = None) -> dict:
    if cfg is not None:
        return cfg
    return {"url": store.get("ha_url"), "token": store.get("ha_token")}


def _req(method: str, path: str, cfg: dict | None = None, **kw):
    from ..home_transport import transport
    c = _cfg(cfg)
    url = str(c.get("url") or "").rstrip("/")
    token = str(c.get("token") or "").strip()
    if not url or not token:
        raise RuntimeError("Home Assistant isn't set up — add the address and token on the Ghost Server admin page")
    return transport.request(method, url, token, path, **kw)


def _norm(s: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9 ]", " ", str(s or "").lower().replace("_", " ")).split())


# Words that mark a device's own settings (not the device). Not "lock" or "LED" — a door lock and
# an LED strip are real things you control.
_SETTING_WORDS = {"backlight", "indicator", "behavior", "behaviour", "sensitivity", "calibration",
                  "firmware", "identify", "restart", "delay", "duration"}


def _dedupe(name: str) -> str:
    """'master bedroom master bedroom light' → 'master bedroom light' (integrations often repeat the device name)."""
    w = name.split()
    changed = True
    while changed:
        changed = False
        for n in range(len(w) // 2, 0, -1):
            for i in range(len(w) - 2 * n + 1):
                if w[i:i + n] == w[i + n:i + 2 * n]:
                    del w[i + n:i + 2 * n]
                    changed = True
                    break
            if changed:
                break
    return " ".join(w)


# What people call a kind of device → the kind. "bedroom lights" must never fall through to a fan.
_KIND_WORDS = {"light": "light", "lights": "light", "lamp": "light", "lamps": "light",
               "fan": "fan", "fans": "fan",
               "blind": "blind", "blinds": "blind", "curtain": "blind", "curtains": "blind",
               "shutter": "blind", "shutters": "blind"}
_KIND_DOMAINS = {"light": {"light", "switch", "input_boolean", "scene", "script"},
                 "fan": {"fan", "switch", "input_boolean", "scene", "script"},
                 "blind": {"cover", "scene", "script"}}
_ENTRY_COVERS = {"garage", "door", "gate", "window"}      # never part of "the blinds"
_NOT_ROOM_LIGHTS = {"led", "infrared", "ir", "status", "indicator", "nightvision"}
_CLIMATE_SAID = re.compile(r"\b(air ?con(ditioner|ditioning)?|ac|heater|heating|cooling|thermostat)\b")
_ALL = {"all", "every", "whole", "house", "home", "everywhere"}
_PLACES_TTL = 120
_places_cache: dict = {"at": 0.0, "url": "", "places": {}}


def places() -> dict[str, tuple[str, str]]:
    """entity → (room, floor) as set up in Home Assistant. Empty when it can't say, so names still work."""
    url = str(store.get("ha_url") or "")
    c = _places_cache
    if c["url"] == url and c["at"] and time.monotonic() - c["at"] < _PLACES_TTL:
        return c["places"]
    doms = "['light','switch','fan','cover','climate','input_boolean','media_player']"
    tpl = ("{% for s in states if s.domain in " + doms + " and area_id(s.entity_id) %}"
           "{{ s.entity_id }}|{{ area_name(s.entity_id) or '' }}|{{ floor_name(s.entity_id) or '' }}\n{% endfor %}")
    out: dict[str, tuple[str, str]] = {}
    try:
        r = _req("POST", "/api/template", json={"template": tpl})
        if 200 <= r.status_code < 300:
            for line in r.text.splitlines():
                bits = [b.strip() for b in line.split("|")]
                if len(bits) == 3 and "." in bits[0] and bits[1]:
                    out[bits[0]] = (bits[1], bits[2])
    except Exception:  # noqa: BLE001 — rooms are a help, never a reason to fail
        out = {}
    _places_cache.update(at=time.monotonic(), url=url, places=out)
    return out


def _place_key(name: str) -> str:
    """'Lounge Room', 'loungeroom' and 'lounge' are one place."""
    k = _norm(name).replace(" ", "")
    return k[:-4] if k.endswith("room") and len(k) > 4 and k not in ("bedroom", "bathroom") else k


_SAME_PLACE = {"living": "lounge", "lounge": "living"}


def _in_place(where: dict, said: str) -> set[str]:
    """Entities in the room or on the floor someone named. Empty when it isn't a place Home Assistant knows."""
    key = _place_key(said)
    if not key:
        return set()
    for want in (key, _SAME_PLACE.get(key, "")):
        if want:
            hit = {e for e, spots in where.items() if want in (_place_key(x) for x in spots if x)}
            if hit:
                return hit
    return set()


def _ask_for(target: str) -> tuple[str, str, bool, bool]:
    """'the lights in the lounge' → (kind 'light', place 'lounge', plural, whole house)."""
    q = re.sub(r"\b(the|my|our|please)\b", " ", _norm(target))
    m = re.fullmatch(r"\s*(?:(all)\s+)?(\w+)\s+(?:in|on|at|of)\s+(.+?)\s*", " ".join(q.split()))
    words = ((["all"] if m[1] else []) + m[3].split() + [m[2]]) if m and m[2] in _KIND_WORDS else q.split()
    if not words or words[-1] not in _KIND_WORDS:
        return "", " ".join(words), False, False
    said, rest = words[-1], words[:-1]
    return (_KIND_WORDS[said], " ".join(w for w in rest if w not in _ALL), said.endswith("s"),
            any(w in _ALL for w in rest))


def _is_kind(s: dict, kind: str) -> bool:
    """Really that kind of device, for 'all of them' requests (a switch counts as a light only if it's called one)."""
    dom = s["entity_id"].split(".")[0]
    a = s.get("attributes", {})
    words = set(_norm(a.get("friendly_name") or "").split()) | set(_norm(s["entity_id"].split(".", 1)[1]).split())
    if s.get("state") == "unavailable" or words & _SETTING_WORDS:
        return False
    if kind == "light":
        if words & _NOT_ROOM_LIGHTS and not words & {"strip", "strips"}:
            return False
        return dom == "light" or (dom == "switch" and bool(words & {"light", "lights", "lamp", "lamps"}))
    if kind == "blind":
        return dom == "cover" and a.get("device_class") not in _ENTRY_COVERS and not words & {"garage", "gate", "door"}
    return dom == kind


def _no_groups(hits: list[dict]) -> list[dict]:
    """Drop a Home Assistant group when its members are here too, so 'toggle' doesn't flip them twice."""
    ids = {s["entity_id"] for s in hits}

    def covered(s):
        members = s.get("attributes", {}).get("entity_id")
        return isinstance(members, (list, tuple)) and bool(members) and set(members) <= ids - {s["entity_id"]}
    return [s for s in hits if not covered(s)]


def match_entities(states: list[dict], target: str, domains: tuple = (), where: dict | None = None,
                   room: str = "") -> list[dict]:
    """Best entities for a spoken name. An exact name wins; then the room or floor
    Home Assistant puts devices in (`where`, from places()); otherwise every
    entity whose name contains all the words (so 'lounge lights' can mean the
    two lamps in the lounge). `room` is where the person is, for a plain 'the lights'.
    Device settings that happen to share the name — a switch's backlight or
    indicator LED — never stand in for the device, nor does another kind of device."""
    q = _norm(target)
    q = re.sub(r"\b(telly|television)\b", "tv", q)
    q = re.sub(r"\b(the|my|please)\b", " ", q).split()
    where = where or {}
    kind, place, plural, whole = _ask_for(target)
    plural_light = any(w in ("lights", "lamps") for w in q)
    words = [w.rstrip("s") if w in ("lights", "lamps", "fans", "plugs", "blinds") else w for w in q]
    asked_setting = any(w in _SETTING_WORDS for w in words)
    cands = [s for s in states if not domains or s["entity_id"].split(".")[0] in domains]

    def name(s):
        return _dedupe(_norm(s.get("attributes", {}).get("friendly_name") or s["entity_id"].split(".", 1)[1]))

    if not asked_setting:
        cands = [s for s in cands if not set(name(s).split()) & _SETTING_WORDS]
    # "lounge lights" isn't exactly "Lounge Light": a plural means all of them
    said_names = (" ".join(q),) if plural else (" ".join(q), " ".join(words))
    exact = [s for s in cands if name(s) in said_names or s["entity_id"] == target.strip()]
    if exact:
        return exact[:1]
    if kind:
        real = [s for s in cands if _is_kind(s, kind)]
        spot = place or ("" if whole else room if plural else "")
        if plural and not spot:
            return _no_groups(real)                         # "all the lights"
        here = _in_place(where, spot)
        if here:
            got = [s for s in real if s["entity_id"] in here]
            # devices nobody has put in a room yet still count by name
            got += [s for s in real if s["entity_id"] not in where and set(_norm(spot).split()) <= set(name(s).split())]
            named = [] if plural else [s for s in got if set(words) <= set(name(s).split())]
            if got:
                return named[:1] or _no_groups(got)
        cands = [s for s in cands if s["entity_id"].split(".")[0] in _KIND_DOMAINS[kind]
                 and (kind != "blind" or s["entity_id"].split(".")[0] != "cover" or _is_kind(s, kind))]
    elif where:
        here = _in_place(where, " ".join(q))                # just "the lounge": its lights
        lit = [s for s in cands if s["entity_id"] in here and _is_kind(s, "light")]
        if lit:
            return _no_groups(lit)
    generic = {"light", "lamp", "fan", "plug", "switch", "blind"}
    key = [w for w in words if w not in generic] or words
    hits = [s for s in cands if all(w in name(s) or w in s["entity_id"] for w in key)]
    if not hits and _CLIMATE_SAID.search(" ".join(q)):
        spot = " ".join(_CLIMATE_SAID.sub(" ", " ".join(q)).split()) or room
        climate = [s for s in cands if s["entity_id"].startswith("climate.") and s.get("state") != "unavailable"]
        here = _in_place(where, spot)
        local = [s for s in climate if s["entity_id"] in here]
        if len(local) == 1 or (len(climate) == 1 and (not here or not _norm(spot) or spot == room)):
            return local or climate                         # never guess between two units
    if plural_light:
        hits = [s for s in hits if s["entity_id"].startswith("light.")] or hits
    said = [w for w in words if w in generic]

    def rank(s):
        whole = set(name(s).split())
        return (-sum(w in whole for w in said),            # "light" said and in the name as a word
                s["entity_id"].split(".")[0] not in ("light", "switch", "fan", "climate", "cover", "lock", "media_player"),
                not _is_kind(s, "light"),                  # a bare room name means its light, not its TV
                len(name(s)))
    hits.sort(key=rank)
    return _no_groups(hits) if plural_light or plural else hits[:1]


def _describe(s: dict) -> str:
    a = s.get("attributes", {})
    name = a.get("friendly_name") or s["entity_id"]
    st = s.get("state")
    unit = a.get("unit_of_measurement") or ""
    extra = []
    if s["entity_id"].startswith("light.") and st == "on" and a.get("brightness") is not None:
        extra.append(f"{round(a['brightness'] / 2.55)}%")
    if s["entity_id"].startswith("fan.") and st == "on" and a.get("percentage") is not None:
        extra.append(f"{round(a['percentage'])}% speed")
    if s["entity_id"].startswith("cover.") and a.get("current_position") is not None and 0 < a["current_position"] < 100:
        extra.append(f"{round(a['current_position'])}% open")
    if s["entity_id"].startswith("climate."):
        if a.get("current_temperature") is not None:
            extra.append(f"room {a['current_temperature']}°")
        if a.get("temperature") is not None:
            extra.append(f"set to {a['temperature']}°")
    return f"{name}: {st}{unit and ' ' + unit}" + (f" ({', '.join(extra)})" if extra else "")


def summary(states: list[dict]) -> str:
    from .. import battery
    on = [s for s in states if s["entity_id"].split(".")[0] in ("light", "fan", "switch")
          and s["state"] == "on" and not s["entity_id"].endswith(("_led", "_indicator", "_lock"))]
    open_ = [s for s in states if (s["entity_id"].startswith("binary_sensor.") and s["state"] == "on"
                                   and s.get("attributes", {}).get("device_class") in ("door", "window", "garage_door", "opening"))
             or (s["entity_id"].startswith("lock.") and s["state"] == "unlocked")
             or (s["entity_id"].startswith("cover.") and s["state"] == "open")]
    clim = [s for s in states if s["entity_id"].startswith("climate.") and s["state"] not in ("off", "unavailable")]
    low = [s for s in states if s.get("attributes", {}).get("device_class") == "battery"
           and str(s["state"]).replace(".", "", 1).isdigit() and float(s["state"]) < 15 and not battery.ignored(s)]
    parts = []
    parts.append(f"{len(on)} on: " + ", ".join(s["attributes"].get("friendly_name", s["entity_id"]) for s in on[:8])
                 if on else "everything is off")
    if open_:
        parts.append("open/unlocked: " + ", ".join(s["attributes"].get("friendly_name", s["entity_id"]) for s in open_))
    if clim:
        parts.append("climate: " + "; ".join(_describe(s) for s in clim[:3]))
    if low:
        parts.append("low batteries: " + ", ".join(s["attributes"].get("friendly_name", s["entity_id"]) for s in low[:5]))
    return ". ".join(parts)


def _call(domain: str, service: str, data: dict) -> int:
    return _req("POST", f"/api/services/{domain}/{service}", json=data).status_code


class HomeCallRejected(RuntimeError):
    def __init__(self, code):
        self.code = code
        super().__init__(f"Home Assistant returned HTTP {code}")


def _send(domain, service, data):
    code = _call(domain, service, data)
    if not 200 <= code < 300:
        raise HomeCallRejected(code)
    return code


READBACK_WAITS = (0, 0.4, 0.6, 1.0, 1.5, 2.5)   # seconds between state checks after an action (~6 s in all)


def _states():
    response = _req("GET", "/api/states")
    if not 200 <= getattr(response, "status_code", 200) < 300:
        raise RuntimeError("Home Assistant state could not be read")
    rows = response.json()
    if not isinstance(rows, list) or any(not isinstance(s, dict) or not isinstance(s.get("entity_id"), str) for s in rows):
        raise RuntimeError("Invalid Home Assistant state response")
    return rows


def _ask(text: str) -> str:
    r = _req("POST", "/api/conversation/process", json={"text": text, "language": "en"})
    if r.status_code != 200:
        raise HomeCallRejected(r.status_code)
    speech = (((r.json().get("response") or {}).get("speech") or {}).get("plain") or {}).get("speech")
    return speech or "Home Assistant accepted the request without reporting a device state. Don't claim physical completion."


# Doorbells and cameras expose sound-makers (chime, siren, ringtone, "button sound", quick reply). "Show the
# doorbell" must never ring it, so these only run when the request names the sound itself.
_NOISE_WORDS = ("siren", "chime", "ringtone", "ring", "sound", "alarm", "quick reply", "quick_reply", "buzzer", "bell sound")


def _noisy(entity_id: str) -> bool:
    e = entity_id.lower()
    return e.startswith("siren.") or any(w in e for w in ("siren", "chime", "ringtone", "button_sound", "quick_reply", "alarm_ringtone"))


def _names_noise(target: str) -> bool:
    t = " " + target.lower().replace("_", " ") + " "
    return any((" " + w + " ") in t or (" " + w) in t for w in _NOISE_WORDS)


def _wanted_level(p: dict, act: str) -> tuple[float | None, int, str]:
    """What level was asked for → (0–100, or a direction, or a problem)."""
    if act == "adjust":
        turn = levels.direction(p.get("direction"))
        return None, turn, "" if turn else "say whether that's up or down"
    if act != "set":
        return None, 0, ""
    given = [p[k] for k in ("position", "speed", "brightness") if p.get(k) not in (None, "")]
    if not given:
        return None, 0, ""
    got = levels.number(given[0])
    return got, 0, "" if got is not None else "the level should be 0 to 100, or low, medium, high or halfway"


def _run(parameters: dict, ctx: Ctx) -> str:
    act = str(parameters.get("action") or "").lower().strip()
    target = str(parameters.get("target") or "").strip()
    sent = False
    accepted = 0
    mutating = act not in ("status", "list")
    here = str((getattr(ctx, "extra", None) or {}).get("room") or "")       # the room they're speaking from
    def feedback(phase, detail):
        if mutating: action_feedback.record(ctx, phase, "Home action", detail)
    feedback("unconfirmed", "The outcome has not been confirmed.")
    def denial_result(denial):
        feedback("blocked", "Household approval or permission is required. Open the approval centre; retry does not grant approval.")
        return denial
    try:
        from .. import access
        if act == "ask":
            # Bind approval to the exact request, including confirmed; a model boolean is not approval.
            denial = access.authorize_action(ctx.device_id,"home_assistant",parameters)
            if denial: return denial_result(denial)
        if act == "ask":
            gate = _needs_confirm(str(parameters.get("text") or target), parameters)
            if gate:
                feedback("blocked", "This security action still needs confirmation.")
                return gate
            sent = True
            answer = _ask(str(parameters.get("text") or target))
            feedback("accepted", "Home Assistant replied. Individual device changes have not been verified.")
            return f"Home Assistant replied: {answer} Device changes have not been verified; don't claim physical completion."
        states = _states()

        if act == "status":
            if not target or target.lower() in ("summary", "home", "house", "everything"):
                return _done("home summary", summary=summary(states))
            hits = match_entities(states, target, where=places())
            if not hits:
                if access.enabled():
                    return _failed("status", "no matching entity; use an explicit Home Assistant request with owner approval")
                return _ask(f"what is the status of {target}")
            return _done("check device", status="; ".join(_describe(s) for s in hits))

        if act == "list":
            dom = str(parameters.get("domain") or target or "light").lower().rstrip("s")
            rows = [_describe(s) for s in states if s["entity_id"].startswith(dom + ".")]
            return _done(f"list {dom}", devices="; ".join(rows[:40]) or "none")

        if act in ("scene", "script"):
            hits = match_entities(states, target, (act,))
            if not hits:
                feedback("failed", "No matching scene or script was found. No action was sent.")
                return _failed(f"run {act}", f"no {act} called '{target}'")
            denial = access.authorize_action(ctx.device_id,"home_service",{"domain":act,"service":"turn_on","data":{"entity_id":hits[0]["entity_id"]}})
            if denial: return denial_result(denial)
            sent = True
            _send(act, "turn_on", {"entity_id": hits[0]["entity_id"]})
            feedback("accepted", "Home Assistant accepted the request. The scene or script's effects have not been verified.")
            return f"Home Assistant accepted {act} {target}. Its effects have not been verified; don't claim all devices changed."

        if act in ("on", "off", "toggle", "set", "open", "close", "lock", "unlock", "adjust", "stop"):
            level, turn, problem = _wanted_level(parameters, act)
            if problem:
                feedback("failed", "The level wasn't clear. No action was sent.")
                return _failed("set the level", problem)
            if act == "adjust" and not here and _norm(target) in ("", "light", "lights", "the lights"):
                feedback("failed", "No room was given. No action was sent.")
                return "Which room's lights? Nothing was changed."
            hits = match_entities(states, target or ("lights" if act == "adjust" else ""), where=places(), room=here)
            if act == "stop":
                hits = [h for h in hits if h["entity_id"].startswith("cover.")]
                if not hits:
                    feedback("failed", "Only blinds and other covers can be stopped part-way. No action was sent.")
                    return _failed("stop it", "that isn't a blind or cover")
            if act == "adjust" or level is not None:
                if len(hits) > 1:
                    hits = [h for h in hits if levels.can(h)] or hits         # a room's plain on/off lights are left alone
                if act == "adjust" and any(h["entity_id"].startswith("light.") and h["state"] == "on" for h in hits):
                    hits = [h for h in hits if h["state"] == "on"]            # "brighter" doesn't switch other lamps on
                elif act == "adjust" and turn < 0 and hits and all(h["entity_id"].split(".")[0] in ("light", "fan")
                                                                   and h["state"] == "off" for h in hits):
                    feedback("failed", "Already off. No action was sent.")
                    return _done("nothing to change", status="; ".join(_describe(h) for h in hits[:6]))
            elif len(hits) > 1 and act == "set" and parameters.get("color"):
                hits = [h for h in hits if h["entity_id"].startswith("light.")] or hits    # dim what can be dimmed
            noisy = [h for h in hits if _noisy(h["entity_id"]) and not _names_noise(target)]
            if noisy and act != "off":
                feedback("blocked", "That would sound the doorbell, chime or siren. Nothing was sent.")
                return ("Nothing was sent: '" + target + "' matched " + noisy[0]["entity_id"] + ", which makes a sound "
                        "(chime, siren or ringtone). To SEE a camera such as the doorbell, use show_camera. Only sound it if "
                        "the user explicitly asks for the chime/siren/ringtone by that word.")
            if not hits:
                if access.enabled():
                    feedback("failed", "No matching device was found. No action was sent.")
                    return _failed("home_assistant", "no matching entity; use an explicit Home Assistant request with owner approval")
                said = f"{'turn ' + act if act in ('on', 'off') else act} {target}"
                gate = _needs_confirm(said, parameters)
                if gate:
                    feedback("blocked", "This security action still needs confirmation.")
                    return gate
                sent = True
                answer = _ask(said)
                feedback("accepted", "Home Assistant replied. Individual device changes have not been verified.")
                return f"Home Assistant replied: {answer} Device changes have not been verified; don't claim physical completion."
            plan = []
            for s in list(hits):
                eid = s["entity_id"]
                dom = eid.split(".")[0]
                data = {"entity_id": eid}
                if (act == "adjust" or level is not None) and dom in ("light", "fan", "cover"):
                    if parameters.get("color") and dom != "light":
                        feedback("failed", "That property is not supported for the selected device. No action was sent.")
                        return _failed("set device", "use temperature for climate devices, or brightness/colour for lights")
                    got = levels.service(s, level, turn, parameters.get("amount"))
                    if got == "":                                   # already as bright, open or fast as it goes
                        hits.remove(s)
                        continue
                    if isinstance(got, str):
                        feedback("failed", "That property is not supported for the selected device. No action was sent.")
                        return _failed("change the level", got)
                    service, data = got
                    col = str(parameters.get("color") or "").lower().strip()
                    if col:
                        data.update(_COLORS.get(col, {"color_name": col.replace(" ", "")}))
                elif act == "adjust":
                    feedback("failed", "That property is not supported for the selected device. No action was sent.")
                    return _failed("change the level", f"{s['attributes'].get('friendly_name', eid)} only turns on and off")
                elif act == "stop":
                    service = "stop_cover"
                elif act == "set":
                    if ((parameters.get("temperature") is not None and dom != "climate") or
                            ((level is not None or parameters.get("color")) and dom != "light")):
                        feedback("failed", "That property is not supported for the selected device. No action was sent.")
                        return _failed("set device", "use temperature for climate devices, or brightness/colour for lights")
                    if dom == "climate" and parameters.get("temperature") is not None:
                        service = "set_temperature"; data["temperature"] = float(parameters["temperature"])
                    else:
                        service = "turn_on"
                        col = str(parameters.get("color") or "").lower().strip()
                        if col:
                            data.update(_COLORS.get(col, {"color_name": col.replace(" ", "")}))
                elif dom == "lock":
                    service = "unlock" if act in ("off", "unlock", "open") else "lock"
                elif dom == "cover":
                    service = "open_cover" if act in ("on", "open") else "close_cover" if act in ("off", "close") else "toggle"
                elif dom == "valve":            # garden hose, sprinklers
                    service = ("open_valve" if act in ("on", "open") else "close_valve" if act in ("off", "close")
                               else "close_valve" if s.get("state") == "open" else "open_valve")
                elif dom in ("scene", "script"):
                    service = "turn_on"
                else:
                    service = {"on": "turn_on", "off": "turn_off", "toggle": "toggle",
                               "open": "turn_on", "close": "turn_off"}.get(act, "turn_on")
                    if dom in ("sensor", "binary_sensor"):
                        feedback("failed", "This entity is read-only. No action was sent.")
                        return _done("check device", status=_describe(s))
                    if dom not in ("light", "switch", "fan", "climate", "media_player", "input_boolean",
                                   "humidifier", "vacuum", "automation"):
                        dom = "homeassistant"
                name = s["attributes"].get("friendly_name", eid)
                # Moving a cover to a position is as good as opening it. Only what Home Assistant itself calls
                # a blind, curtain or shade skips the question; a garage, gate, door or unlabelled cover never does.
                opens = eid.startswith("cover.") and service in ("open_cover", "toggle", "set_cover_position") and not (
                    service == "set_cover_position" and data["position"] == 0)
                if ((eid.split(".")[0], service) in _SENSITIVE or opens) and not levels.everyday_blind(s):
                    if not parameters.get("confirmed"):
                        feedback("blocked", "This security action still needs confirmation and any required household approval.")
                        return (f"CONFIRMATION NEEDED: {service.replace('_', ' ')} {name} is a security action. "
                                "Ask the user to confirm out loud, then call again with confirmed=true.")
                plan.append({"domain":dom,"service":service,"data":data})
            if not plan:
                feedback("failed", "Already at that level. No action was sent.")
                return "Nothing to change: it's already as far as it goes that way."
            # Review the entire resolved batch before any write. Per-entity approvals
            # could otherwise toggle an early entity again on a later retry.
            covers = [s for s in hits if s["entity_id"].startswith("cover.")]
            blinds = {"everyday_blinds": True} if covers and all(levels.everyday_blind(s) for s in covers) else {}
            denial = access.authorize_action(ctx.device_id,"home_service",{"services":plan}, **blinds)
            if denial: return denial_result(denial)
            from .. import watering
            for item in plan:
                sent = True
                _send(item["domain"],item["service"],item["data"])
                accepted += 1
                if item["service"] == "open_valve":
                    watering.opened(item["data"]["entity_id"], watering.minutes(parameters.get("minutes")))
                elif item["service"] == "close_valve":
                    watering.closed(item["data"]["entity_id"])
            # A 2xx service response is acceptance, not proof of the device's new state.
            # Lights and plugs take a moment to report back (Zigbee, Wi-Fi, cloud), so read
            # the state again for a few seconds before calling it unconfirmed.
            before = {s["entity_id"]: s for s in hits}
            after, verified = {}, False
            for wait in READBACK_WAITS:
                if wait:
                    time.sleep(wait)
                after = {s["entity_id"]: s for s in _states()}
                verified = all(action_feedback.home_matches(item, before[item["data"]["entity_id"]], after.get(item["data"]["entity_id"])) for item in plan)
                if verified:
                    break
            seen = "; ".join(_describe(after[s["entity_id"]]) for s in hits if s["entity_id"] in after)
            off_in = ""
            if any(item["service"] == "open_valve" for item in plan):
                off_in = f" It turns itself off in {watering.minutes(parameters.get('minutes'))} minutes."
            if verified and plan:
                feedback("confirmed", "Home Assistant's reported state matches the requested change.")
                return f"Confirmed by Home Assistant state: {seen}.{off_in}"
            moving = [s for s in covers if after.get(s["entity_id"], {}).get("state") in ("opening", "closing")]
            if moving and len(covers) == len(hits):          # blinds take longer than we wait
                feedback("accepted", "Moving now. The final position has not been confirmed.")
                return f"Moving now: {seen}. Say it's on its way, not that it's finished."
            feedback("unconfirmed", "Request accepted; the requested change is not yet confirmed. Check device status before trying again.")
            return f"Request accepted, but the requested change is not confirmed. Observed: {seen or 'no current state'}.{off_in} Don't retry automatically; check status first."
        feedback("failed", "Unknown action. No request was sent.")
        return _failed("home_assistant", f"unknown action '{act}'")
    except HomeCallRejected as e:
        uncertain = accepted > 0 or e.code >= 500 or e.code == 408
        feedback("unconfirmed" if uncertain else "failed", "Some changes may have run. Check device status before trying again." if uncertain else "Home Assistant rejected this request. No automatic retry was made.")
        return f"Home Assistant returned HTTP {e.code}. " + ("Some changes may have run. Don't retry automatically; check status first." if uncertain else "The request was rejected; no automatic retry was made.")
    except Exception as e:
        if sent:
            feedback("unconfirmed", "The connection failed after sending. The action may have run; check device status before trying again.")
            return "The Home Assistant outcome is uncertain after sending the request. It may have run. Don't retry automatically; check device status first."
        feedback("failed", "Home Assistant couldn't be reached before the action was sent.")
        return _failed("home_assistant", str(e) if isinstance(e, RuntimeError) else "couldn't reach Home Assistant before sending the action")


@tool("home_assistant", """Control and check the smart home via Home Assistant: 'on', 'off', 'toggle'
(target = a device, or a kind of device with its room or floor: 'lounge lights', 'downstairs lights',
'all the lights', 'bedroom blinds' act on every one there), 'set' (brightness, temperature, colour, a blind's
position, a fan's speed), 'adjust' for anything relative ('a bit brighter', 'dim the lounge', 'fan up one',
'open the blinds a bit more': direction up or down, never work out a number yourself; no target = the lights in
this room), 'stop' (blinds that are moving), 'open' / 'close', 'status'
(a device, or 'summary' for what's on/open), 'scene' / 'script' by name, 'list' a domain, or 'ask' to
pass any sentence to Home Assistant's own assistant. To SEE a camera ('show me the doorbell', 'pull up the
driveway') use show_camera, never this tool. The garden hose and sprinklers are taps: 'on'/'off' (target 'hose'
or 'sprinklers'), with minutes for how long ('water the garden for 20 minutes'); they turn themselves off after
15 minutes when no time is given. Unlocking/opening security devices needs the
user's spoken confirmation first. Say a change is confirmed only when state read-back confirms it.
Accepted or uncertain results are not completion; never repeat a write automatically after uncertainty.""", {
        "type": "OBJECT",
        "properties": {
            "action": {"type": "STRING", "description": "on | off | open | close | toggle | set | adjust | stop | status | scene | script | list | ask"},
            "target": {"type": "STRING", "description": "Device, room, scene or script name"},
            "brightness": {"type": "INTEGER", "description": "Lights, 0-100 for set"},
            "position": {"type": "INTEGER", "description": "Blinds, for set: how far open. 0 closed, 50 halfway, 100 open"},
            "speed": {"type": "STRING", "description": "Fans, for set: low | medium | high, or 0-100"},
            "direction": {"type": "STRING", "description": "For adjust: up (brighter, faster, more open) | down"},
            "amount": {"type": "STRING", "description": "For adjust, only if they said: 'a lot', or a number of percent"},
            "temperature": {"type": "NUMBER", "description": "Target temperature for set"},
            "color": {"type": "STRING", "description": "Colour name for set"},
            "text": {"type": "STRING", "description": "Full sentence for 'ask'"},
            "domain": {"type": "STRING", "description": "For list: light, switch, climate, cover, lock, sensor"},
            "confirmed": {"type": "BOOLEAN", "description": "Only true after the user said yes to a security action"},
            "minutes": {"type": "INTEGER", "description": "For the hose or sprinklers: how long to run before turning off (default 15, max 180)"},
        },
        "required": ["action"],
    })
def home_assistant(args: dict, ctx: Ctx) -> str:
    return _run(args, ctx)



@tool("watering_schedule", """The garden watering schedule (the irrigation timer's hose and sprinklers). Watering
      is skipped automatically when it has rained or rain is likely today. Actions: show ('when do the
      sprinklers come on?'), add ('water the garden every morning at 6 for 20 minutes', 'sprinklers Monday,
      Wednesday and Friday at 7pm'), remove ('stop the morning watering', 'clear the watering schedule'),
      rain ('will it skip watering today?'), skip_rain on/off.""",
      {"type": "OBJECT", "properties": {
          "action": {"type": "STRING", "description": "show (default) | add | remove | rain | skip_rain"},
          "tap": {"type": "STRING", "description": "sprinklers (default) or hose"},
          "time": {"type": "STRING", "description": "24-hour HH:MM, e.g. 06:00 or 19:00"},
          "minutes": {"type": "INTEGER", "description": "How long to water (default 15, max 180)"},
          "days": {"type": "STRING", "description": "'every day' (default), 'weekdays', 'weekends', 'mon wed fri', 'every other day'"},
          "on": {"type": "BOOLEAN", "description": "For skip_rain"}}})
def watering_schedule(args: dict, ctx: Ctx) -> str:
    import re
    import uuid
    from .. import watering
    action = str(args.get("action") or "show").strip().lower()
    items = watering.schedule()

    def describe(w):
        days = w.get("days") or list(range(7))
        when = ("every day" if len(days) == 7 else "weekdays" if days == [0, 1, 2, 3, 4] else
                "weekends" if days == [5, 6] else ", ".join(watering.DAY_NAMES[d].title() for d in days))
        return f"the {w['tap']} at {w['time']} for {watering.minutes(w.get('minutes'))} minutes, {when}"
    if action == "add":
        t = str(args.get("time") or "").strip()
        m = re.fullmatch(r"(\d{1,2})(?::(\d{2}))?", t)
        if not m or int(m.group(1)) > 23 or int(m.group(2) or 0) > 59:
            return "What time should it water? Say it like 6:00 or 19:30."
        entry = {"id": uuid.uuid4().hex[:8], "tap": str(args.get("tap") or "sprinklers").strip().lower(),
                 "time": f"{int(m.group(1)):02d}:{int(m.group(2) or 0):02d}",
                 "minutes": watering.minutes(args.get("minutes")), "days": watering.parse_days(args.get("days"))}
        store.put(watering.SCHEDULE, items + [entry])
        return f"Done: {describe(entry)}. I'll skip it if it's rained or rain is likely."
    if action == "remove":
        tap, t = str(args.get("tap") or "").lower(), str(args.get("time") or "").strip()
        keep = [w for w in items if not ((not tap or tap in w["tap"]) and (not t or w["time"].lstrip("0") == t.lstrip("0")))]
        store.put(watering.SCHEDULE, keep)
        gone = len(items) - len(keep)
        return f"Removed {gone} watering time{'s' if gone != 1 else ''}." if gone else "Nothing on the schedule matched."
    if action == "rain":
        why = watering.rain_check()
        return f"Today's watering would be skipped: {why}." if why else "No rain to speak of, so watering goes ahead."
    if action == "skip_rain":
        on = args.get("on") is not False
        store.put("watering_rain_skip", on)
        return "Watering will be skipped when it rains." if on else "Watering will run even when it rains."
    if not items:
        return "There's no watering schedule yet."
    return "Watering: " + "; ".join(describe(w) for w in items) + "." + (
        "" if store.get("watering_rain_skip") is not False else " Rain skip is off.")


@tool("battery_status", """Which batteries are low around the house — sensors, buttons, smoke alarms and battery
cameras Home Assistant can see ("any batteries low?", "how's the backyard camera battery?"). Phones aren't included.""")
def battery_status(args: dict, ctx: Ctx) -> str:
    from .. import battery
    return battery.report(_req("GET", "/api/states").json())
