"""Data for the Ghost Hub tablet's always-on screen.

GET  /api/v1/dashboard        weather, today's + tomorrow's calendar, home tiles, headlines
POST /api/v1/home/switch      {entity_id, action: on|off|toggle} for a tile

Slow things (weather, calendar, news) are cached; Home Assistant states are read
live each time so the tiles show the house as it is now. Tiles only switch
harmless things (lights, switches, fans, scenes…). Heaters and aircon can be pinned as
favourites and set within the unit's own limits. Locks, alarms, garage doors and covers
are shown but never operated from the tablet.
"""
from __future__ import annotations

import datetime as dt
import re
import threading
import time

from . import store
from .dashboard_cache import PanelCache, wait_briefly

_cache: dict[str, tuple[float, object]] = {}
_lock = threading.Lock()
_panels = PanelCache(_cache, _lock)

SWITCHABLE = {"light", "switch", "fan", "input_boolean", "scene", "script", "media_player"}
READ_ONLY = {"lock", "alarm_control_panel", "cover", "climate", "sensor", "binary_sensor", "weather"}


def _cached(key: str, ttl: float, fn):
    now = time.time()
    with _lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < ttl:
            return hit[1]
    try:
        val = fn()
    except Exception:  # noqa: BLE001 — a broken source just leaves that panel empty
        val = hit[1] if hit else None
    with _lock:
        _cache[key] = (now, val)
    return val


def fire_data() -> dict | None:
    from . import firewatch
    return firewatch.home_status()


# ── weather ──────────────────────────────────────────────────────────────────
def weather_data(city: str) -> dict | None:
    import httpx
    from .tools.web import _WMO
    from .weather_location import resolve_weather_location
    loc = resolve_weather_location(city)
    if loc is None:
        return None
    f = httpx.get("https://api.open-meteo.com/v1/forecast", timeout=6, params={
        "latitude": loc["latitude"], "longitude": loc["longitude"], "timezone": "auto", "forecast_days": 7,
        "current": "temperature_2m,weather_code,is_day,precipitation,rain,showers,snowfall,"
                   "apparent_temperature,relative_humidity_2m,wind_speed_10m,wind_direction_10m",
        "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max,weather_code,"
                 "uv_index_max,sunrise,sunset"}).json()
    cur, day = f.get("current", {}), f.get("daily", {})

    def at(key, i):
        vals = day.get(key) or []
        return vals[i] if i < len(vals) else None
    days = []
    for i, date in enumerate(day.get("time", [])[:7]):
        code_i, lo, hi = at("weather_code", i), at("temperature_2m_min", i), at("temperature_2m_max", i)
        if code_i is None or lo is None or hi is None:
            continue
        days.append({"date": date, "code": code_i, "desc": _WMO.get(code_i, "mixed"),
                     "min": round(lo), "max": round(hi), "rain": at("precipitation_probability_max", i)})
    details = _details(cur, day)
    code = effective_weather_code(cur)
    observed = None
    try:
        stamp = dt.datetime.fromisoformat(cur["time"])
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=dt.timezone(dt.timedelta(seconds=f.get("utc_offset_seconds", 0))))
        observed = stamp.timestamp()
    except (KeyError, ValueError, TypeError):
        pass
    snow = {71: "light snow", 73: "snow", 75: "heavy snow", 77: "snow grains", 85: "snow showers", 86: "heavy snow showers"}
    desc = "Rain" if code == 61 and cur.get("weather_code") not in (51,53,55,56,57,61,63,65,66,67,80,81,82) else snow.get(code, _WMO.get(code, "mixed"))
    return {"city": loc["name"], "temp": round(cur.get("temperature_2m", 0)), "code": code,
            "desc": desc, "is_day": bool(cur.get("is_day", 1)), "days": days,
            "observed_at": observed, "precipitation": cur.get("precipitation", 0),
            "region": loc.get("admin1", ""), "country": loc.get("country", ""),
            "latitude": loc["latitude"], "longitude": loc["longitude"], **details}


_COMPASS = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]


def _details(cur: dict, day: dict) -> dict:
    """Extra figures for the tablet's weather panel. Each is left out when Open-Meteo doesn't send it."""
    out: dict = {}
    def num(v):
        try:
            return float(v)
        except (TypeError, ValueError):
            return None
    feels, humid, wind, wdir = (num(cur.get(k)) for k in
                                ("apparent_temperature", "relative_humidity_2m", "wind_speed_10m", "wind_direction_10m"))
    if feels is not None:
        out["feels"] = round(feels)
    if humid is not None:
        out["humidity"] = round(humid)
    if wind is not None:
        out["wind_kmh"] = round(wind)
        if wdir is not None:
            out["wind_dir"] = _COMPASS[int((wdir % 360) / 45 + .5) % 8]
    uv = num((day.get("uv_index_max") or [None])[0])
    if uv is not None:
        out["uv_max"] = round(uv)
    for key in ("sunrise", "sunset"):
        raw = (day.get(key) or [None])[0]
        if isinstance(raw, str) and "T" in raw:
            out[key] = raw.split("T", 1)[1][:5]          # local "HH:MM"
    return out


def effective_weather_code(current):
    code = current.get("weather_code")
    def positive(name):
        try:
            return float(current.get(name) or 0) > 0
        except (TypeError, ValueError):
            return False
    if code in range(95, 100):
        return code
    if code in (*range(71,78),85,86) or positive("snowfall"):
        return code if code in (*range(71,78),85,86) else 73
    if code in (*range(51,68),80,81,82):
        return code
    if any(positive(k) for k in ("rain", "showers", "precipitation")):
        return 61
    return code



# ── calendar ─────────────────────────────────────────────────────────────────
def calendar_data() -> dict:
    import httpx
    from .tools.web import events_on, today
    urls = [u for u in re.split(r"[;\s]+", str(store.get("calendars") or "")) if u.strip()]
    d0 = today()
    out = {"connected": bool(urls), "today": [], "tomorrow": []}
    texts = []
    for u in urls:
        try:
            texts.append(httpx.get(u.replace("webcal://", "https://"), timeout=8, follow_redirects=True).text)
        except Exception:  # noqa: BLE001
            continue
    for key, day in (("today", d0), ("tomorrow", d0 + dt.timedelta(days=1))):
        ev = []
        for t in texts:
            ev += events_on(t, day)
        ev.sort(key=lambda e: ("00:00" if e[0] == "all day" else e[0]))
        out[key] = [{"time": t, "title": s} for t, s in ev[:10]]
    return out


# ── home ─────────────────────────────────────────────────────────────────────
def _tile(s: dict) -> dict:
    from .tools.home import _describe
    eid = s["entity_id"]
    domain = eid.split(".")[0]
    a = s.get("attributes", {})
    bri = a.get("brightness")
    return {"entity_id": eid, "domain": domain, "name": a.get("friendly_name") or eid,
            "state": s.get("state"), "detail": _describe(s).split(": ", 1)[-1],
            "switchable": domain in SWITCHABLE,
            **({"climate": _climate(a)} if domain == "climate" else {}),
            **({"brightness": round(int(bri) * 100 / 255)} if domain == "light" and bri is not None else {}),
            **({"dimmable": True} if domain == "light" and (bri is not None or "brightness" in
                                                            str(a.get("supported_color_modes", ""))) else {})}


def _number(v, fallback=None):
    try:
        return float(v)
    except (TypeError, ValueError):
        return fallback


def _climate(a: dict) -> dict:
    """What a heater or aircon can do. No target when the unit has none to set (off, or a high/low pair)."""
    return {"current": _number(a.get("current_temperature")), "target": _number(a.get("temperature")),
            "min": _number(a.get("min_temp"), 7.0), "max": _number(a.get("max_temp"), 35.0),
            "step": max(_number(a.get("target_temp_step"), 1.0), 0.5),
            "modes": [str(m) for m in a.get("hvac_modes") or []]}


def home_tiles() -> dict:
    if not store.get("ha_token"):
        return {"connected": False, "tiles": []}
    from .tools.home import _req
    states = _req("GET", "/api/states").json()
    wanted = [e.strip() for e in re.split(r"[,\s]+", str(store.get("tablet_entities") or "")) if e.strip()]
    if wanted:
        by_id = {s["entity_id"]: s for s in states}
        chosen = [by_id[e] for e in wanted if e in by_id]
    else:
        # Nothing picked on the admin page yet: lights and switches people actually use, then climate and locks.
        def ok(s):
            eid, st = s["entity_id"], s.get("state")
            return st not in ("unavailable", "unknown") and not eid.endswith(("_led", "_indicator"))
        chosen = [s for s in states if s["entity_id"].split(".")[0] in ("light", "switch", "fan") and ok(s)][:10]
        chosen += [s for s in states if s["entity_id"].split(".")[0] in ("climate", "lock") and ok(s)][:4]
    return {"connected": True, "tiles": [_tile(s) for s in chosen[:16]]}


def entities() -> dict:
    """Everything that can be pinned as a favourite: lights, switches, fans, scenes, scripts, media, heaters and aircon
    (never locks, alarms or doors — those stay voice-and-confirm only)."""
    if not store.get("ha_token"):
        return {"connected": False, "entities": []}
    from .tools.home import _req
    out = []
    for s in _req("GET", "/api/states").json():
        eid = s["entity_id"]
        if eid.split(".")[0] in SWITCHABLE | {"climate"} and s.get("state") not in ("unavailable",) \
                and not eid.endswith(("_led", "_indicator")):
            out.append(_tile(s))
    out.sort(key=lambda t: (t["domain"], t["name"].lower()))
    return {"connected": True, "entities": out}


def tiles_for(ids: list[str]) -> dict:
    """Tiles for these entities, in this order (a phone's own favourites)."""
    if not store.get("ha_token"):
        return {"connected": False, "tiles": []}
    from .tools.home import _req
    by_id = {s["entity_id"]: s for s in _req("GET", "/api/states").json()}
    return {"connected": True, "tiles": [_tile(by_id[i]) for i in ids if i in by_id][:40]}


def all_lights_off() -> dict:
    """"Everything off" when leaving or going to bed: every light (not switches — a switch can be the fridge)."""
    from .tools.home import _call, _req
    on = [s["entity_id"] for s in _req("GET", "/api/states").json()
          if s["entity_id"].startswith("light.") and s.get("state") == "on"]
    if on:
        code = _call("light", "turn_off", {"entity_id": on})
        if code >= 300:
            return {"ok": False, "error": f"Home Assistant said HTTP {code}"}
    return {"ok": True, "turned_off": len(on)}


def _set_climate(entity_id: str, action: str) -> dict:
    """on, off, toggle, mode:heat or temp:21.5. Modes and temperatures the unit doesn't have are refused."""
    from .tools.home import _call, _req
    now = _req("GET", f"/api/states/{entity_id}").json()
    can = _climate(now.get("attributes", {}))
    running = now.get("state") not in ("off", "unavailable", "unknown", None)
    if m := re.fullmatch(r"temp:(\d{1,2}(?:\.\d)?)", action):
        want = float(m.group(1))
        if not can["min"] <= want <= can["max"]:
            return {"ok": False, "error": f"It only goes from {can['min']:g}° to {can['max']:g}°"}
        service, data = "set_temperature", {"temperature": want}
    elif m := re.fullmatch(r"mode:([a-z_]+)", action):
        if m.group(1) not in can["modes"]:
            return {"ok": False, "error": "It doesn't have that mode"}
        service, data = "set_hvac_mode", {"hvac_mode": m.group(1)}
    elif action == "off" or (action != "on" and running):
        service, data = ("set_hvac_mode", {"hvac_mode": "off"}) if "off" in can["modes"] else ("turn_off", {})
    else:
        # One way to run it: use that. Otherwise the unit picks (its last mode, or automatic).
        ways = [x for x in can["modes"] if x != "off"]
        service, data = ("set_hvac_mode", {"hvac_mode": ways[0]}) if len(ways) == 1 else ("turn_on", {})
    code = _call("climate", service, {"entity_id": entity_id, **data})
    if code >= 300:
        return {"ok": False, "error": f"Home Assistant said HTTP {code}"}
    time.sleep(0.4)
    return {"ok": True, "tile": _tile(_req("GET", f"/api/states/{entity_id}").json())}


def switch(entity_id: str, action: str) -> dict:
    from .tools.home import _call, _req
    domain = entity_id.split(".")[0]
    if domain == "climate":
        return _set_climate(entity_id, action or "")
    if domain not in SWITCHABLE:
        return {"ok": False, "error": f"{domain} can't be switched from the tablet"}
    m = re.fullmatch(r"dim:(\d{1,3})", action or "")
    if m and domain == "light":                                  # brightness from the phone's slider
        pct = max(0, min(100, int(m.group(1))))
        code = _call("light", "turn_on" if pct else "turn_off",
                     {"entity_id": entity_id, **({"brightness_pct": pct} if pct else {})})
        if code >= 300:
            return {"ok": False, "error": f"Home Assistant said HTTP {code}"}
        time.sleep(0.4)
        return {"ok": True, "tile": _tile(_req("GET", f"/api/states/{entity_id}").json())}
    action = action if action in ("on", "off", "toggle") else "toggle"
    if domain in ("scene", "script"):
        service = "turn_on"
    elif domain == "media_player":
        service = "media_play_pause"
    else:
        service = {"on": "turn_on", "off": "turn_off", "toggle": "toggle"}[action]
    code = _call(domain, service, {"entity_id": entity_id})
    if code >= 300:
        return {"ok": False, "error": f"Home Assistant said HTTP {code}"}
    time.sleep(0.4)
    s = _req("GET", f"/api/states/{entity_id}").json()
    return {"ok": True, "tile": _tile(s)}


# ── headlines ────────────────────────────────────────────────────────────────
def headlines() -> list[dict]:
    from .news_feed import top_headlines
    rows = top_headlines()
    if rows:
        return rows
    from .tools.web import ddg_news
    country, city = store.get("news_country") or "Australia", store.get("city") or "Melbourne"
    rows = ddg_news(f"{country} news today", 4) + ddg_news(f"{city} news today", 3)
    seen, out = set(), []
    for r in rows:
        t = (r.get("title") or "").strip()
        if t and t.lower() not in seen:
            seen.add(t.lower())
            out.append({"title": t, "source": r.get("source", ""), "url": r.get("url", ""),
                        "summary": r.get("body", ""), "published": "", "provider": "News"})
    return out[:6]


def build(partial: bool = False) -> dict:
    city = str(store.get("city") or "Melbourne")
    if not partial:
        # Older phone/desktop clients keep their complete-response contract.
        return {
            "time": time.time(), "household": store.get("owner_name") or "", "assistant": store.get("assistant_name") or "Ghost",
            "weather": _cached(f"weather:{city}", 600, lambda: weather_data(city)),
            "calendar": _cached("calendar", 600, calendar_data) or {"connected": False, "today": [], "tomorrow": []},
            "home": _cached("home", 5, home_tiles) or {"connected": False, "tiles": []},
            "headlines": _cached("headlines", 1800, headlines) or [],
            "features": {"faces": bool(store.get("faces_enabled")), "photo_frame_after": _int(store.get("photo_frame_after"), 5)},
            "theme": _theme(),
        }
    loaders = {
        "weather": (f"weather:{city}", 180, lambda: weather_data(city)),
        "calendar": ("calendar", 600, calendar_data),
        "home": ("home", 5, home_tiles),
        "headlines": ("headlines", 1800, headlines),
        "fire": ("fire", 600, fire_data),
    }
    jobs = [_panels.start(key, ttl, load) for key, ttl, load in loaders.values()]
    wait_briefly(jobs)
    snapshots = {name: _panels.snapshot(key) for name, (key, _, _) in loaders.items()}
    return {
        "time": time.time(),
        "household": store.get("owner_name") or "",
        "assistant": store.get("assistant_name") or "Ghost",
        "weather": snapshots["weather"][0],
        "weather_updated_at": snapshots["weather"][2],
        "calendar": snapshots["calendar"][0] or {"connected": False, "today": [], "tomorrow": []},
        "home": snapshots["home"][0] or {"connected": False, "tiles": []},
        "headlines": snapshots["headlines"][0] or [],
        "fire": snapshots["fire"][0],
        "health": _health(),
        "panel_status": {name: value[1] for name, value in snapshots.items()},
        "features": {"faces": bool(store.get("faces_enabled")), "photo_frame_after": _int(store.get("photo_frame_after"), 5)},
        "theme": _theme(),
    }


def _health() -> dict:
    from . import health
    return health.headline()


def _theme() -> dict:
    try:
        from . import theme
        return theme.current()
    except Exception:  # noqa: BLE001
        return {"type": "theme", "id": ""}


def _int(v, default: int) -> int:
    try:
        return max(0, int(float(v)))
    except (TypeError, ValueError):
        return default
