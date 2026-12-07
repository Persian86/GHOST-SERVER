"""Battery warnings: tell the household before a sensor, tag or camera goes flat.

Every LOOK_EVERY seconds Ghost reads Home Assistant and finds every battery it can see: sensors whose
device class is battery (or whose name says battery) with a percentage, "battery state" sensors that
say low/medium/high, and battery binary sensors (on = low). Phones and tablets are left out — they're
charged every day and would only be noise.

A battery at or under the threshold (admin setting battery_low_percent, default 20 %) is reported once
on the owner's phone and in the security log; again after REMIND_AFTER if it's still low; and it's
forgotten once it's back above the threshold (+10 %), i.e. the battery was changed.

Batteries Home Assistant can't see — such as sensors paired only with the alarm panel — can't be checked.
"""
from __future__ import annotations

import re
import time

from . import store

LOW = "battery_low_percent"
IGNORE = "battery_ignore"           # comma-separated names or entity ids never to warn about
SEEN = "battery_warned"             # {entity: when we last warned}
LOOK_EVERY = 30 * 60
REMIND_AFTER = 3 * 24 * 3600
_PHONEISH = re.compile(r"battery_(level|temperature|power|health|charge_type)$|_phone|mobile|iphone|tablet|"
                       r"_tab_|watch|laptop|desktop|pixel|galaxy|_sm_t|legion", re.I)


def threshold() -> int:
    try:
        return max(5, min(60, int(store.get(LOW) or 20)))
    except (TypeError, ValueError):
        return 20


def _ignored() -> set[str]:
    return {x.strip().lower() for x in str(store.get(IGNORE) or "").split(",") if x.strip()}


def _name(s: dict) -> str:
    n = str((s.get("attributes") or {}).get("friendly_name") or s["entity_id"].split(".", 1)[1].replace("_", " "))
    return re.sub(r"\s*(battery( level| state)?|batt)\s*$", "", n, flags=re.I).strip() or n


def scan(states: list[dict]) -> list[dict]:
    """[{entity, name, percent|None, low: bool, words}] for every battery Home Assistant shows."""
    out, skip = [], _ignored()
    for s in states:
        eid = str(s.get("entity_id") or "")
        a = s.get("attributes") or {}
        dc = str(a.get("device_class") or "")
        st = str(s.get("state") or "")
        if st in ("unknown", "unavailable", ""):
            continue
        if not (dc == "battery" or "battery" in eid):
            continue
        if _PHONEISH.search(eid) or a.get("unit_of_measurement") == "W":
            continue
        name = _name(s)
        if eid.lower() in skip or name.lower() in skip:
            continue
        if eid.startswith("binary_sensor."):
            out.append({"entity": eid, "name": name, "percent": None, "low": st == "on", "words": "low" if st == "on" else "OK"})
        elif eid.startswith("sensor."):
            try:
                pct = float(st)
            except ValueError:
                word = st.lower()
                if word in ("low", "medium", "middle", "high", "full", "critical", "normal"):
                    low = word in ("low", "critical")
                    out.append({"entity": eid, "name": name, "percent": None, "low": low, "words": word})
                continue
            if 0 <= pct <= 100 and a.get("unit_of_measurement", "%") == "%":
                out.append({"entity": eid, "name": name, "percent": round(pct), "low": pct <= threshold(),
                            "words": f"{round(pct)}%"})
    out.sort(key=lambda b: (not b["low"], b["percent"] if b["percent"] is not None else (0 if b["low"] else 100)))
    return out


def check(states: list[dict], now: float | None = None) -> list[dict]:
    """The batteries to warn about now (and remember that we did)."""
    now = now or time.time()
    seen = dict(store.get(SEEN) or {})
    due = []
    for b in scan(states):
        last = seen.get(b["entity"])
        if b["low"]:
            if last is None or now - last >= REMIND_AFTER:
                due.append(b)
                seen[b["entity"]] = now
        elif last is not None and (b["percent"] is None or b["percent"] > threshold() + 10):
            seen.pop(b["entity"], None)               # changed or recharged: warn again next time it's low
    store.put(SEEN, seen)
    return due


def words(batteries: list[dict]) -> str:
    return "; ".join(f"{b['name']} {b['words']}" for b in batteries)


def warn(due: list[dict]) -> None:
    if not due:
        return
    from . import security
    text = "Battery low: " + words(due) + ". Change or charge it soon."
    store.add_security_event(text, level="warn")
    security.notify(text, title="Low battery", data={"urgent": False, "level": "info"})


def report(states: list[dict]) -> str:
    """For the voice tool: what's low, then the rest."""
    bs = scan(states)
    if not bs:
        return "I can't see any batteries in Home Assistant."
    low = [b for b in bs if b["low"]]
    ok = [b for b in bs if not b["low"]]
    head = ("Low: " + words(low) + ".") if low else f"No batteries are low (under {threshold()}%)."
    return head + (" Others: " + words(ok) + "." if ok else "") + \
        " Sensors paired only with the alarm panel aren't visible to me, so check those in Smart Life."


async def loop() -> None:
    import asyncio
    await asyncio.sleep(120)                       # let Home Assistant settle after a restart
    while True:
        try:
            if store.get("ha_token"):
                from .tools.home import _req
                states = await asyncio.to_thread(lambda: _req("GET", "/api/states").json())
                warn(check(states))
        except Exception:  # noqa: BLE001
            pass
        await asyncio.sleep(LOOK_EVERY)
