"""The evening home summary: one message to the owner's phone with how the day went at home.

  "Today: Jane got home at 3:42 pm. Cameras saw Mia. A parcel was left at 11:10 am.
   Now: alarm off, both home. 1 battery low: Master Sensor 18%."

Sent once a day at daily_summary_time (default 20:30, house time); daily_summary = off turns it off.
It respects Do Not Disturb (an ordinary notification, not an alert).
"""
from __future__ import annotations

import asyncio
import re
import time

from . import store

TIME = "daily_summary_time"
ON = "daily_summary"
SENT = "daily_summary_sent"          # the date (YYYY-MM-DD) it last went out
DEFAULT = "20:30"
LATE = 3 * 3600                      # missed by more than this (server was off): skip until tomorrow


def at_time() -> tuple[int, int]:
    m = re.fullmatch(r"([01]?\d|2[0-3]):([0-5]\d)", str(store.get(TIME) or DEFAULT).strip())
    return (int(m.group(1)), int(m.group(2))) if m else (20, 30)


def due(now: float | None = None) -> bool:
    now = time.time() if now is None else now
    if str(store.get(ON) if store.get(ON) is not None else "on").lower() in ("off", "0", "false", "no"):
        return False
    t = time.localtime(now)
    h, m = at_time()
    target = time.mktime((t.tm_year, t.tm_mon, t.tm_mday, h, m, 0, 0, 0, -1))
    today = time.strftime("%Y-%m-%d", t)
    return target <= now < target + LATE and store.get(SENT) != today


def compose(states: list[dict], items: list[dict]) -> str:
    from . import alarm, battery, today
    parts = [today.summary(items)]
    a = alarm.status(states)
    now = []
    if a.get("panel"):
        now.append("alarm " + ("on" if a.get("on") else "off"))
    people = a.get("people") or []
    if people:
        home = a.get("home", 0)
        now.append("everyone home" if home == len(people) else "nobody home" if home == 0 else f"{home} of {len(people)} home")
    if now:
        parts.append("Now: " + ", ".join(now) + ".")
    low = [b for b in battery.scan(states) if b["low"]]
    if low:
        parts.append(f"{len(low)} batter{'y' if len(low) == 1 else 'ies'} low: "
                     + ", ".join(f"{b['name']} {b['words']}" for b in low[:4]) + ".")
    quiet = [eid for eid, r in (store.get(alarm.QUIET) or {}).items() if r.get("warned")]
    if quiet:
        names = {s["entity_id"]: (s.get("attributes") or {}).get("friendly_name") or s["entity_id"] for s in states}
        parts.append("Still not reporting: " + ", ".join(names.get(e, e) for e in quiet[:4]) + ".")
    return " ".join(parts)


def send(now: float | None = None) -> str:
    from . import alarm, security, today
    now = time.time() if now is None else now
    states = alarm._ha_states()
    text = compose(states, today.gather(now))
    if security.notify(text, title="Today at home", data={"urgent": False, "level": "info"}):
        store.put(SENT, time.strftime("%Y-%m-%d", time.localtime(now)))   # phone off: try again in a minute
    return text


async def loop() -> None:
    import logging
    log = logging.getLogger("ghost.daily")
    pruned = 0.0
    while True:
        try:
            if time.monotonic() - pruned > 6 * 3600 or not pruned:
                pruned = time.monotonic()
                gone = await asyncio.to_thread(store.prune_turns)
                from . import childwatch
                await asyncio.to_thread(childwatch.prune)
                from . import learn
                await asyncio.to_thread(learn.prune)
                if gone:
                    log.info("Deleted %d conversation lines older than %d days", gone, store.conversation_days())
        except Exception as e:  # noqa: BLE001
            log.warning("Old conversations not deleted: %s", type(e).__name__)
        try:
            if store.get("ha_token") and due():
                await asyncio.to_thread(send)
        except Exception as e:  # noqa: BLE001
            log.warning("Daily summary not sent: %s", e)
        await asyncio.sleep(60)
