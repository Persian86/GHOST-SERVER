"""Taps that turn themselves off: the garden hose and sprinklers (Home Assistant valves).

The irrigation timer has no countdown of its own in Home Assistant, so a tap that's turned on
(by Ghost, the Rooms card or the Tuya app) is closed again after a while: the minutes asked for
("water the garden for 20 minutes"), else DEFAULT_MINUTES. The close times are kept in the store, so a server restart doesn't leave a
tap running.
"""
from __future__ import annotations

import asyncio
import logging
import time

from . import store

log = logging.getLogger("ghost.watering")

DEFAULT_MINUTES = 15
MAX_MINUTES = 180
KEY = "valve_close_at"


def minutes(asked) -> int:
    """How long to leave it on: what was asked (capped), else the default."""
    try:
        m = int(float(asked))
    except (TypeError, ValueError):
        return DEFAULT_MINUTES
    return DEFAULT_MINUTES if m <= 0 else min(m, MAX_MINUTES)


def opened(entity_id: str, mins: int, now: float | None = None) -> None:
    due = dict(store.get(KEY) or {})
    due[entity_id] = (now or time.time()) + mins * 60
    store.put(KEY, due)


def closed(entity_id: str) -> None:
    due = dict(store.get(KEY) or {})
    if due.pop(entity_id, None) is not None:
        store.put(KEY, due)


def due_now(now: float | None = None) -> list[str]:
    now = now or time.time()
    return [e for e, at in (store.get(KEY) or {}).items() if float(at) <= now]


def close_due(now: float | None = None) -> list[str]:
    """Close every tap whose time is up. A failed close is tried again next time round."""
    from .tools.home import _send
    done = []
    for eid in due_now(now):
        try:
            _send("valve", "close_valve", {"entity_id": eid})
            closed(eid)
            done.append(eid)
            log.info("Turned off %s (time up)", eid)
        except Exception as e:  # noqa: BLE001
            log.warning("Couldn't turn off %s yet: %s", eid, e)
    return done


def request(entity_id: str, mins=None, add: bool = False, now: float | None = None) -> dict:
    """The Rooms card's water buttons (through the Ghost integration's ghost.water service):
    on for N minutes, N more minutes (add), or off (minutes 0)."""
    from .tools.home import _send
    eid = str(entity_id or "")
    if not eid.startswith("valve."):
        raise ValueError("not a tap")
    now = now or time.time()
    try:
        m = int(float(mins)) if mins is not None else DEFAULT_MINUTES
    except (TypeError, ValueError):
        m = DEFAULT_MINUTES
    if m <= 0:
        _send("valve", "close_valve", {"entity_id": eid})
        closed(eid)
    else:
        due = dict(store.get(KEY) or {})
        start = max(float(due.get(eid) or 0), now) if add else now
        left = min((start - now) / 60 + m, MAX_MINUTES)
        if not add or eid not in due:
            _send("valve", "open_valve", {"entity_id": eid})
        opened(eid, left, now)
    publish(force=True)
    return {"close_at": (store.get(KEY) or {}).get(eid)}


_published: dict = {"sig": None, "at": 0.0}


def publish(force: bool = False) -> None:
    """Show the turn-off times in Home Assistant (sensor.ghost_watering) so the Rooms card can count down.
    Sent when they change, and every 10 minutes in case Home Assistant restarted."""
    from .tools.home import _req
    due = {e: round(float(t)) for e, t in (store.get(KEY) or {}).items()}
    sig = repr(sorted(due.items()))
    if not force and sig == _published["sig"] and time.time() - _published["at"] < 600:
        return
    _req("POST", "/api/states/sensor.ghost_watering", json={
        "state": str(len(due)),
        "attributes": {"friendly_name": "Ghost watering", "icon": "mdi:sprinkler-variant",
                       "close_at": due, "default_minutes": DEFAULT_MINUTES}})
    _published.update(sig=sig, at=time.time())


def notice(states: list[dict], now: float | None = None) -> None:
    """A tap turned on anywhere else (the Rooms card, the Tuya app) gets the same turn-off time;
    one turned off by hand is forgotten."""
    now = now or time.time()
    due = dict(store.get(KEY) or {})
    changed = False
    for s in states:
        eid = str(s.get("entity_id") or "")
        if not eid.startswith("valve.") or (s.get("attributes") or {}).get("device_class") not in ("water", None):
            continue
        on = s.get("state") in ("open", "opening")
        if on and eid not in due:
            due[eid] = now + DEFAULT_MINUTES * 60
            changed = True
            log.info("%s turned on: turning it off in %d minutes", eid, DEFAULT_MINUTES)
        elif s.get("state") == "closed" and eid in due:
            due.pop(eid)
            changed = True
    if changed:
        store.put(KEY, due)


# ── watering schedule, skipped when it's rained or rain is coming ────────────
SCHEDULE = "watering_schedule"      # [{"id", "tap", "time": "06:00", "minutes": 15, "days": [0..6]}]
RAIN_MM = 3.0                       # rain yesterday + today (fallen and forecast) that waters for us
RAIN_CHANCE = 70                    # % chance today that's worth waiting for
DAY_NAMES = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


def schedule() -> list[dict]:
    return [w for w in (store.get(SCHEDULE) or []) if isinstance(w, dict) and w.get("tap")]


def parse_days(text) -> list[int]:
    """'every day', 'weekdays', 'mon wed fri', [0, 2, 4] → weekday numbers (Monday 0)."""
    if isinstance(text, list):
        return sorted({int(d) for d in text if str(d).isdigit() and 0 <= int(d) <= 6}) or list(range(7))
    t = str(text or "").lower()
    if "other" in t or "alternate" in t:
        return [0, 2, 4, 6]
    if not t or "every" in t or "daily" in t:
        return list(range(7))
    if "weekend" in t:
        return [5, 6]
    if "weekday" in t:
        return [0, 1, 2, 3, 4]
    days = [i for i, n in enumerate(DAY_NAMES) if n in t]
    return days or list(range(7))


def due_runs(now, last: dict) -> list[dict]:
    """Schedule entries whose time has come today and haven't run today (within an hour)."""
    out = []
    today = now.date().isoformat()
    for w in schedule():
        if now.weekday() not in (w.get("days") or list(range(7))) or last.get(w["id"]) == today:
            continue
        hh, _, mm = str(w.get("time") or "06:00").partition(":")
        try:
            at = now.replace(hour=int(hh), minute=int(mm or 0), second=0, microsecond=0)
        except ValueError:
            continue
        if at <= now < at.replace(hour=min(23, at.hour + 1)):
            out.append(w)
    return out


def rain_reason(forecast: dict) -> str:
    """Why to skip, from an Open-Meteo daily forecast with past_days=1; '' = go ahead."""
    d = forecast.get("daily") or {}
    rain = [float(x or 0) for x in (d.get("precipitation_sum") or [])[:2]]
    chance = (d.get("precipitation_probability_max") or [None, None])
    today_chance = chance[1] if len(chance) > 1 else None
    total = sum(rain)
    if total >= RAIN_MM:
        return f"{total:.0f} mm of rain yesterday and today"
    if today_chance is not None and today_chance >= RAIN_CHANCE:
        return f"a {today_chance:.0f}% chance of rain today"
    return ""


def rain_check() -> str:
    """Skip reason for home today, or '' (also '' when the forecast can't be had: water anyway)."""
    import httpx
    from .weather_location import _home_point, resolve_weather_location
    point = _home_point()
    if not point:
        loc = resolve_weather_location(str(store.get("city") or "Melbourne"))
        point = (loc["latitude"], loc["longitude"]) if loc else None
    if not point:
        return ""
    try:
        f = httpx.get("https://api.open-meteo.com/v1/forecast", timeout=8, params={
            "latitude": point[0], "longitude": point[1], "timezone": "auto", "past_days": 1, "forecast_days": 1,
            "daily": "precipitation_sum,precipitation_probability_max"}).json()
    except Exception:  # noqa: BLE001
        return ""
    return rain_reason(f)


def tap_entity(name: str, states: list[dict]) -> str:
    """'sprinklers' / 'hose' → the valve's entity id."""
    want = str(name or "").lower().replace("the ", "").strip()
    valves = [s for s in states if s["entity_id"].startswith("valve.")]
    for s in valves:
        label = str((s.get("attributes") or {}).get("friendly_name") or "").lower()
        if want and (want in label or want.rstrip("s") in label or want in s["entity_id"]):
            return s["entity_id"]
    return ""


def run_schedule(now) -> list[str]:
    """Water what's due, unless it's rained. Returns what was said (for the log and tests)."""
    from .tools.home import _send, _states
    last = dict(store.get("watering_last") or {})
    due = due_runs(now, last)
    if not due:
        return []
    for w in due:
        last[w["id"]] = now.date().isoformat()
    store.put("watering_last", last)
    said = []
    skip = "" if store.get("watering_rain_skip") is False else rain_check()
    if skip:
        said.append(f"Skipped watering the {', '.join(w['tap'] for w in due)}: {skip}.")
    else:
        states = _states()
        for w in due:
            eid = tap_entity(w["tap"], states)
            if not eid:
                said.append(f"Couldn't find the {w['tap']} tap in Home Assistant.")
                continue
            _send("valve", "open_valve", {"entity_id": eid})
            opened(eid, minutes(w.get("minutes")))
            log.info("Watering: %s on for %s min", eid, minutes(w.get("minutes")))
    if said:
        from .security import notify
        notify(" ".join(said), title="Garden watering", data={"level": "info", "urgent": False})
    return said


def check() -> None:
    from .tools.home import _states
    if not store.get("ha_token"):
        return
    try:
        from .morning import _now
        run_schedule(_now())
    except Exception as e:  # noqa: BLE001
        log.warning("watering schedule: %s", e)
    notice(_states())
    close_due()
    try:
        publish()
    except Exception as e:  # noqa: BLE001 — the countdown is a nicety
        log.debug("couldn't publish watering times: %s", e)


async def valve_loop() -> None:
    while True:
        await asyncio.sleep(20)
        try:
            await asyncio.to_thread(check)
        except Exception:  # noqa: BLE001 — Home Assistant away: try again next time
            log.debug("watering check skipped", exc_info=True)
