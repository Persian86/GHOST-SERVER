"""Battery warnings: tell the household before something goes flat.

Two groups, each checked at set times (admin settings, "HH:MM" lists):
  · the house — sensors, buttons, smoke alarms, battery cameras: once a day (battery_house_times, 09:00);
  · phones and tablets: morning, afternoon and night (battery_phone_times, 08:00, 13:00, 20:00).

Ghost finds every battery Home Assistant can see: sensors whose device class is battery (or whose name
says battery) with a percentage, "battery state" sensors that say low/medium/high, and battery binary
sensors (on = low). At each check, everything in that group at or under the threshold
(battery_low_percent, default 20 %) goes in one message on the owner's phone and in the security log.

Batteries Home Assistant can't see — such as sensors paired only with the alarm panel — can't be checked.
"""
from __future__ import annotations

import re
import time

from . import store

LOW = "battery_low_percent"
IGNORE = "battery_ignore"           # comma-separated names or entity ids never to warn about
HOUSE_TIMES = "battery_house_times"
PHONE_TIMES = "battery_phone_times"
LAST = "battery_last_checks"        # {group: when it last ran}
DEFAULT_TIMES = {"house": "09:00", "phone": "08:00, 13:00, 20:00"}
_PHONEISH = re.compile(r"battery_(level|temperature|power|health|charge_type)$|_phone|mobile|iphone|tablet|"
                       r"_tab_|watch|laptop|desktop|pixel|galaxy|_sm_t|legion", re.I)
_NOT_A_LEVEL = re.compile(r"battery_(temperature|power|health|charge_type)$", re.I)


def threshold() -> int:
    try:
        return max(5, min(60, int(store.get(LOW) or 20)))
    except (TypeError, ValueError):
        return 20


def _ignored() -> set[str]:
    return {re.sub(r"\s+(battery( level| state)?|level)$", "", x.strip().lower()) for x in str(store.get(IGNORE) or "").split(",") if x.strip()}


def _name(s: dict) -> str:
    n = str((s.get("attributes") or {}).get("friendly_name") or s["entity_id"].split(".", 1)[1].replace("_", " "))
    return re.sub(r"\s*(battery( level| state)?|batt)\s*$", "", n, flags=re.I).strip() or n


def ignored(s: dict) -> bool:
    """True for a device nobody wants battery warnings about (one that's put away, or not used any more)."""
    skip = _ignored()
    return bool(skip) and (str(s.get("entity_id") or "").lower() in skip or _name(s).lower() in skip)


def scan(states: list[dict]) -> list[dict]:
    """[{entity, name, percent|None, low: bool, words}] for every battery Home Assistant shows."""
    out = []
    for s in states:
        eid = str(s.get("entity_id") or "")
        a = s.get("attributes") or {}
        dc = str(a.get("device_class") or "")
        st = str(s.get("state") or "")
        if st in ("unknown", "unavailable", ""):
            continue
        if not (dc == "battery" or "battery" in eid):
            continue
        if _NOT_A_LEVEL.search(eid) or a.get("unit_of_measurement") in ("W", "°C", "°F"):
            continue
        group = "phone" if _PHONEISH.search(eid) or _PHONEISH.search(str(a.get("friendly_name") or "")) else "house"
        name = _name(s)
        if ignored(s):
            continue
        if eid.startswith("binary_sensor."):
            out.append({"entity": eid, "name": name, "group": group, "percent": None, "low": st == "on",
                        "words": "low" if st == "on" else "OK"})
        elif eid.startswith("sensor."):
            try:
                pct = float(st)
            except ValueError:
                word = st.lower()
                if word in ("low", "medium", "middle", "high", "full", "critical", "normal"):
                    low = word in ("low", "critical")
                    out.append({"entity": eid, "name": name, "group": group, "percent": None, "low": low, "words": word})
                continue
            if 0 <= pct <= 100 and a.get("unit_of_measurement", "%") == "%":
                out.append({"entity": eid, "name": name, "group": group, "percent": round(pct),
                            "low": pct <= threshold(), "words": f"{round(pct)}%"})
    out.sort(key=lambda b: (not b["low"], b["percent"] if b["percent"] is not None else (0 if b["low"] else 100)))
    return out


def times(group: str) -> list[tuple[int, int]]:
    raw = str(store.get(HOUSE_TIMES if group == "house" else PHONE_TIMES) or DEFAULT_TIMES[group])
    out = []
    for part in re.split(r"[,\s]+", raw):
        m = re.fullmatch(r"(\d{1,2}):(\d{2})", part.strip())
        if m and int(m.group(1)) < 24 and int(m.group(2)) < 60:
            out.append((int(m.group(1)), int(m.group(2))))
    return sorted(out) or [tuple(map(int, DEFAULT_TIMES[group].split(",")[0].split(":")))]


def _last_slot(group: str, now: float) -> float:
    """When the latest scheduled check time for this group was (today or yesterday)."""
    lt = time.localtime(now)
    best = 0.0
    for day in (0, -1):
        for h, m in times(group):
            t = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday + day, h, m, 0, 0, 0, -1))
            if t <= now:
                best = max(best, t)
    return best


def due_groups(now: float | None = None) -> list[str]:
    """Groups whose check time has come since they last ran (and marks them as run)."""
    now = now or time.time()
    last = dict(store.get(LAST) or {})
    due = []
    for g in ("house", "phone"):
        slot = _last_slot(g, now)
        if slot and last.get(g, 0) < slot and now - slot < 3 * 3600:   # missed by hours (PC off): skip it
            due.append(g)
        if slot and last.get(g, 0) < slot:
            last[g] = now
    store.put(LAST, last)
    return due


def check(states: list[dict], groups: list[str]) -> dict[str, list[dict]]:
    """{group: [low batteries]} for the groups being checked now."""
    found = {g: [] for g in groups}
    for b in scan(states):
        if b["low"] and b["group"] in found:
            found[b["group"]].append(b)
    return {g: v for g, v in found.items() if v}


def words(batteries: list[dict]) -> str:
    return "; ".join(f"{b['name']} {b['words']}" for b in batteries)


def warn(low: dict[str, list[dict]]) -> None:
    if not low:
        return
    from . import security
    for g, bs in low.items():
        if g == "phone":
            text = "Phone battery low: " + words(bs) + ". Put it on charge."
            title = "Charge your phone"
        else:
            text = "Battery low: " + words(bs) + ". Change or charge it soon."
            title = "Low battery"
        store.add_security_event(text, level="warn")
        security.notify(text, title=title, data={"urgent": False, "level": "info"})


def report(states: list[dict]) -> str:
    """For the voice tool: what's low, then the rest."""
    bs = scan(states)
    if not bs:
        return "I can't see any batteries in Home Assistant."
    low = [b for b in bs if b["low"]]
    ok = [b for b in bs if not b["low"]]
    head = ("Low: " + words(low) + ".") if low else f"No batteries are low (at or under {threshold()}%)."
    return head + (" Others: " + words(ok) + "." if ok else "") + \
        " Sensors paired only with the alarm panel aren't visible to me, so check those in Smart Life."


async def loop() -> None:
    import asyncio
    await asyncio.sleep(120)                       # let Home Assistant settle after a restart
    while True:
        try:
            groups = due_groups()
            if groups and store.get("ha_token"):
                from .tools.home import _req
                states = await asyncio.to_thread(lambda: _req("GET", "/api/states").json())
                warn(check(states, groups))
        except Exception:  # noqa: BLE001
            pass
        await asyncio.sleep(60)
