"""The house alarm on the phone: "everyone's left — turn the alarm on?" and a home-screen card.

Ghost watches who's home (Home Assistant's people) and the alarm panel. When everyone has been away
for EVERYONE_GONE_FOR seconds and the alarm isn't on (Away), each Ghost phone gets an `alarm_prompt`:
the phone shows it full screen, over the lock screen, with a "Turn alarm on" button. Someone coming
home clears it (`alarm_prompt_clear`). Every change of the alarm or of who's home goes to the phones
as `alarm_status`, which the phone also hands to the Nebula launcher's security card.

The button calls POST /api/v1/alarm/arm. Ghost arms the panel, waits for it to report "armed", and
tells the phone how it went (`alarm_result`).

Turning it OFF (POST /api/v1/alarm/disarm) works only from a phone ticked on the admin page ("Phones that
may turn the alarm off"; none to begin with), never from a tablet, a child's or guest's device, the
assistant or an automation. The phone asks for a fingerprint, face or PIN first. Every time is logged and
told to all the phones, and too many failures lock it for a while. If the panel wants its own code the
phone asks for it each time; Ghost passes it on and never keeps it.

The Ghost tablets (kitchen, bedroom hub) get `alarm_status` and `alarm_result` too, and have a
Security page with the same "turn on" buttons (GET /api/v1/security → summary()). Nobody's home to see
an "everyone has left" prompt on a wall tablet, so prompts go to phones only.

Admin page → Guard card → "Alarm panel": the alarm_control_panel entity (empty = the first one whose
name says security, then the first one that isn't a call button).
"""
from __future__ import annotations

import re
import threading
import time

from . import store

PANEL = "alarm_panel"
OFF_PHONES = "alarm_off_phones"     # ids of the phones that may turn it off
MAX_FAILS, FAILS_IN = 5, 600
_fails: dict[str, list[float]] = {}
PHONE_APP = "com.adam.ghostagent"
TABLET_APP = "com.adam.ghosttablet"        # kitchen tablet and bedroom hub
EVERYONE_GONE_FOR = 120         # s away before asking (a GPS blip isn't "everyone left")
CHECK_EVERY = 10                # s between looks at Home Assistant
OFF_WAITS = (0.5, 1, 1.5, 2, 3, 4)     # s between looks after turning it off
ARM_WAIT = 90                   # s for the panel to say it's armed (exit delay included)
ON = {"armed_away", "arming", "pending", "triggered"}   # already on (or on its way): don't ask
MODES = {"away": "alarm_arm_away", "home": "alarm_arm_home"}

_state = {"away_since": None, "asked": False, "sig": None, "last": {}}
_lock = threading.Lock()


# ── reading Home Assistant ──────────────────────────────────────────────────
def _ha_states() -> list[dict]:
    from .tools.home import _req
    return _req("GET", "/api/states").json()


def panel_entity(states: list[dict]) -> str:
    want = str(store.get(PANEL) or "").strip()
    panels = [s["entity_id"] for s in states if str(s.get("entity_id", "")).startswith("alarm_control_panel.")]
    if want:
        return want if want in panels else ""
    try:
        from . import callers
        buttons = {r["entity"] for r in callers.rules()}
    except Exception:  # noqa: BLE001
        buttons = set()
    usable = [p for p in panels if p not in buttons]
    return next((p for p in usable if "security" in p), usable[0] if usable else "")


def status(states: list[dict] | None = None) -> dict:
    """{panel, name, state, on, people: [{name, home}], everyone_away, asking}."""
    states = states if states is not None else _ha_states()
    ent = panel_entity(states)
    st = next((s for s in states if s.get("entity_id") == ent), None)
    people = [{"name": (p.get("attributes") or {}).get("friendly_name") or p["entity_id"].split(".", 1)[1].title(),
               "home": p.get("state") == "home"}
              for p in states if str(p.get("entity_id", "")).startswith("person.")
              and p.get("state") not in ("unknown", "unavailable", None)]
    state = (st or {}).get("state") or "unknown"
    return {"panel": ent, "name": ((st or {}).get("attributes") or {}).get("friendly_name") or "Alarm",
            "state": state, "on": state.startswith("armed") or state in ON,
            "people": people, "home": sum(1 for p in people if p["home"]),
            "everyone_away": bool(people) and not any(p["home"] for p in people),
            "needs_code": bool(((st or {}).get("attributes") or {}).get("code_format")),
            "asking": _state["asked"]}


# ── talking to the phones ───────────────────────────────────────────────────
def _devices(package: str) -> list[str]:
    from . import app_updates
    from .hub import hub
    seen = store.get(app_updates.SEEN) or {}
    return [d for d, v in seen.items() if v.get("package") == package and d in hub.conns]


def phones() -> list[str]:
    return _devices(PHONE_APP)


def tablets() -> list[str]:
    return _devices(TABLET_APP)


def _send(message: dict, tablets_too: bool = False) -> int:
    try:
        from .hub import hub
        to = phones() + (tablets() if tablets_too else [])
        return sum(1 for d in to if hub.send_sync(d, message))
    except Exception:  # noqa: BLE001
        return 0


def _words(s: dict) -> str:
    st = s["state"].replace("_", " ")
    return f"The {s['name']} is {st}." if s["panel"] else "No alarm panel found in Home Assistant."


# ── the rule ─────────────────────────────────────────────────────────────────
def tick(states: list[dict] | None = None, now: float | None = None) -> str:
    """One look: returns 'ask', 'clear', 'status' or '' (what was sent)."""
    now = now or time.time()
    s = status(states)
    sent = ""
    with _lock:
        if s["everyone_away"]:
            if _state["away_since"] is None:
                _state["away_since"] = now
            if (not _state["asked"] and s["panel"] and s["state"] not in ON
                    and now - _state["away_since"] >= EVERYONE_GONE_FOR):
                _state["asked"] = True
                s["asking"] = True
                sent = "ask"
        else:
            _state["away_since"] = None
            if _state["asked"]:
                _state["asked"] = False
                s["asking"] = False
                sent = "clear"
        if _state["asked"] and s["state"] in ON:       # turned on some other way: stop asking
            _state["asked"] = False
            s["asking"] = False
            sent = sent or "clear"
        sig = (s["state"], s["home"], len(s["people"]), s["asking"])
        changed = sig != _state["sig"]
        _state["sig"], _state["last"] = sig, s
    if sent == "ask":
        _send({"type": "alarm_prompt", "title": "Everyone has left home",
               "text": _words(s) + " Turn it on?", "status": s})
    elif sent == "clear":
        _send({"type": "alarm_prompt_clear", "status": s})
    if changed:
        _send({"type": "alarm_status", "status": s}, tablets_too=True)
        sent = sent or "status"
    return sent


def arm(mode: str = "away", by: str = "") -> dict:
    """Arm the panel and, in the background, tell the phones once it has armed (or hasn't)."""
    service = MODES.get(mode)
    if not service:
        raise ValueError("mode must be away or home")
    states = _ha_states()
    ent = panel_entity(states)
    if not ent:
        raise ValueError("There's no alarm panel in Home Assistant to turn on.")
    from .tools.home import _req
    r = _req("POST", f"/api/services/alarm_control_panel/{service}", json={"entity_id": ent})
    if r.status_code >= 400:
        raise ValueError(f"Home Assistant didn't arm it ({r.status_code}).")
    with _lock:
        _state["asked"] = False
    _send({"type": "alarm_prompt_clear", "status": status(states)})
    store.add_security_event(f"Alarm turned on ({mode}) from {by or 'a phone'}", level="ok")
    threading.Thread(target=_confirm, args=(ent, mode), daemon=True, name="alarm-confirm").start()
    return {"ok": True, "panel": ent, "mode": mode}


# ── turning it off: allowed phones only ─────────────────────────────────────
def _package(did: str) -> str:
    from . import app_updates
    return str(((store.get(app_updates.SEEN) or {}).get(did) or {}).get("package") or "")


def off_phones() -> list[dict]:
    """For the admin page: every Ghost phone, and whether it may turn the alarm off."""
    from . import access
    chosen = set(store.get(OFF_PHONES) or [])
    out = []
    for d in store.devices():
        if d.get("revoked") or _package(d["id"]) != PHONE_APP:
            continue
        if not access.limited(d["id"]):
            out.append({"id": d["id"], "name": d["name"], "allowed": d["id"] in chosen})
    return out


def set_off_phone(did: str, allowed: bool) -> None:
    if did not in {p["id"] for p in off_phones()}:
        raise ValueError("That isn't a phone that can be allowed.")
    chosen = set(store.get(OFF_PHONES) or [])
    (chosen.add if allowed else chosen.discard)(did)
    store.put(OFF_PHONES, sorted(chosen))
    name = store.device(did)["name"]
    store.add_security_event(f"{name} {'may now' if allowed else 'may no longer'} turn the alarm off", device_id=did,
                             level="warn" if allowed else "ok")


def may_turn_off(did: str) -> bool:
    from . import access, childsafe
    row = store.device(did)
    return (row is not None and not row["revoked"] and did in (store.get(OFF_PHONES) or [])
            and _package(did) == PHONE_APP and not access.limited(did) and not childsafe._childs_own(did))


def disarm(did: str, by: str, code: str = "") -> dict:
    """Turn the panel off for an allowed phone, and tell every phone who did it."""
    if not may_turn_off(did):
        raise PermissionError("This phone isn't allowed to turn the alarm off. Tick it on the Ghost admin page, under Security Guard mode.")
    now = time.time()
    with _lock:
        recent = _fails[did] = [t for t in _fails.get(did, []) if now - t < FAILS_IN]
        if len(recent) >= MAX_FAILS:
            raise PermissionError("Too many tries. Use the alarm panel, or try again in ten minutes.")
    states = _ha_states()
    s = status(states)
    ent = s["panel"]
    if not ent:
        raise ValueError("There's no alarm panel in Home Assistant.")
    if s["state"] == "disarmed":
        return {"ok": True, "status": s}
    if s["state"] in _GONE:
        raise ValueError("The alarm panel isn't answering, so Ghost can't turn it off. Use the panel itself.")
    code = str(code or "").strip()
    if s["needs_code"] and not re.fullmatch(r"[0-9A-Za-z]{1,16}", code):
        raise ValueError("The alarm panel wants its code.")
    from .tools.home import _req
    r = _req("POST", "/api/services/alarm_control_panel/alarm_disarm",
             json={"entity_id": ent, **({"code": code} if s["needs_code"] else {})})
    if r.status_code < 400:
        for wait in OFF_WAITS:
            time.sleep(wait)
            s = status()
            if s["state"] == "disarmed":
                with _lock:
                    _fails.pop(did, None)
                store.add_security_event(f"Alarm turned off from {by}", device_id=did, level="ok")
                _send({"type": "alarm_result", "ok": True, "title": "Alarm is off",
                       "text": f"Turned off from {by} at {time.strftime('%-I:%M %p')}.", "status": s}, tablets_too=True)
                return {"ok": True, "status": s}
    with _lock:
        _fails.setdefault(did, []).append(now)
    store.add_security_event(f"Alarm NOT turned off: a try from {by} didn't work", device_id=did, level="warn")
    raise ValueError("The alarm is still on." + (" Check the code and try again." if s["needs_code"] else " Use the alarm panel."))


def _confirm(ent: str, mode: str, wait: float = ARM_WAIT, every: float = 3.0) -> None:
    want = "armed_away" if mode == "away" else "armed_home"
    end, st = time.time() + wait, ""
    while time.time() < end:
        try:
            s = status()
            st = s["state"]
            if st == want:
                _send({"type": "alarm_result", "ok": True, "title": "Alarm is on",
                       "text": f"{s['name']} armed ({mode.title()}) at {time.strftime('%-I:%M %p')}.", "status": s},
                      tablets_too=True)
                tick()
                return
        except Exception:  # noqa: BLE001
            pass
        time.sleep(every)
    _send({"type": "alarm_result", "ok": False, "title": "The alarm didn't turn on",
           "text": f"It's {st.replace('_', ' ') or 'not answering'}. Check it in Home Assistant."}, tablets_too=True)


# ── the Security page on the tablets ────────────────────────────────────────
_DOORS = {"door", "garage_door", "opening", "window"}
_GONE = {"unavailable", "unknown"}


def _name(s: dict) -> str:
    return (s.get("attributes") or {}).get("friendly_name") or s["entity_id"].split(".", 1)[1].replace("_", " ").title()


def checks(states: list[dict]) -> list[dict]:
    """Smoke alarms, SOS buttons, door/window sensors: [{kind, name, ok, words}], problems first."""
    out = []
    for s in states:
        eid = str(s.get("entity_id") or "")
        if not eid.startswith("binary_sensor."):
            continue
        dc = str((s.get("attributes") or {}).get("device_class") or "")
        st = str(s.get("state") or "")
        low = eid.lower()
        if dc == "smoke" or "smoke" in low:
            kind, alarm = "smoke", "Smoke!"
        elif "sos" in low.split(".", 1)[1].split("_"):
            kind, alarm = "sos", "Pressed"
        elif dc in _DOORS:
            kind, alarm = "door", "Open"
        else:
            continue
        if st in _GONE:
            ok, words = False, "Not reporting"
        elif st == "on":
            ok, words = kind == "door", alarm          # an open door isn't a fault, just worth seeing
        else:
            ok, words = True, {"smoke": "OK", "sos": "Ready", "door": "Closed"}[kind]
        out.append({"kind": kind, "name": _name(s), "ok": ok, "words": words, "entity": eid})
    order = {"smoke": 0, "sos": 1, "door": 2}
    out.sort(key=lambda c: (c["ok"], order[c["kind"]], c["name"]))
    return out[:24]


def summary(states: list[dict] | None = None) -> dict:
    """GET /api/v1/security: the alarm, the checks and any low batteries, for a tablet's Security page."""
    states = states if states is not None else _ha_states()
    from . import battery
    low = [{"name": b["name"], "words": b["words"]} for b in battery.scan(states) if b["low"]]
    cs = checks(states)
    return {"alarm": status(states), "checks": cs, "low_batteries": low,
            "problems": sum(1 for c in cs if not c["ok"]) + len(low)}


# ── sensors that go quiet ───────────────────────────────────────────────────
QUIET = "alarm_quiet"               # {entity: {"since": t, "warned": bool}}
QUIET_FOR = 3 * 3600                # s "not reporting" before telling anyone (a Zigbee blip isn't a fault)


def quiet_check(states: list[dict], now: float | None = None) -> list[str]:
    """Warn once when the alarm panel, a smoke alarm, an SOS button or a door sensor has been
    "not reporting" for QUIET_FOR, and once more when it's back. Returns the messages sent."""
    now = time.time() if now is None else now
    by_id = {s.get("entity_id"): s for s in states}
    watch = {c["entity"]: c["name"] for c in checks(states)}
    ent = panel_entity(states)
    if ent:
        watch[ent] = _name(by_id[ent]) if ent in by_id else ent
    seen = dict(store.get(QUIET) or {})
    gone_long, back = [], []
    for eid, name in watch.items():
        st = str((by_id.get(eid) or {}).get("state") or "unavailable")
        rec = seen.get(eid)
        if st in _GONE:
            rec = rec or {"since": now, "warned": False}
            if not rec["warned"] and now - rec["since"] >= QUIET_FOR:
                rec["warned"] = True
                gone_long.append(name)
            seen[eid] = rec
        elif rec:
            if rec.get("warned"):
                back.append(name)
            seen.pop(eid, None)
    for eid in [e for e in seen if e not in watch]:        # removed from Home Assistant: forget it
        seen.pop(eid, None)
    store.put(QUIET, seen)
    sent = []
    from . import security
    if gone_long:
        hours = QUIET_FOR // 3600
        text = (f"{', '.join(gone_long)} {'has' if len(gone_long) == 1 else 'have'} not reported for over {hours} hours. "
                "Check the battery or that it's still paired.")
        store.add_security_event(text, level="warn")
        security.notify(text, title="A sensor has gone quiet", data={"urgent": False, "level": "info"})  # not a 3 am wake-up
        sent.append(text)
    if back:
        text = f"{', '.join(back)} {'is' if len(back) == 1 else 'are'} reporting again."
        store.add_security_event(text, level="ok")
        security.notify(text, title="Sensor back", data={"urgent": False, "level": "info"})
        sent.append(text)
    return sent


def save_panel(entity: str) -> None:
    entity = str(entity or "").strip()
    if entity and not re.fullmatch(r"alarm_control_panel\.[a-z0-9_]+", entity):
        raise ValueError("Write it as alarm_control_panel.something, or leave it empty.")
    store.put(PANEL, entity)


def last() -> dict:
    return dict(_state["last"])


async def loop() -> None:
    import asyncio
    while True:
        try:
            if store.get("ha_token"):
                states = await asyncio.to_thread(_ha_states)
                await asyncio.to_thread(tick, states)
                if time.time() - _state.get("quiet_at", 0) >= 300:      # every 5 minutes is plenty
                    _state["quiet_at"] = time.time()
                    await asyncio.to_thread(quiet_check, states)
        except Exception:  # noqa: BLE001
            pass
        await asyncio.sleep(CHECK_EVERY)
