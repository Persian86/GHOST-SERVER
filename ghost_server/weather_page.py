"""Everything about the weather, for the apps' Weather page: now, the next 48 hours, ten days, the air and the fire
danger. The Home tile keeps its own small, quick forecast (dashboard.py); this is fetched when someone opens the page.

Weather and air quality: Open-Meteo (open-meteo.com). Anything it leaves out is left out of the page.
"""
from __future__ import annotations

import time

from . import store
from .dashboard import _COMPASS, _cached, _number, fire_data
from .weather_location import resolve_weather_location

KEEP = 600
HOURS, DAYS = 48, 10


def _round(v, digits: int = 0):
    n = _number(v)
    return None if n is None else (round(n, digits) if digits else round(n))


def _wind(v) -> str:
    n = _number(v)
    return "" if n is None else _COMPASS[int((n % 360) / 45 + .5) % 8]


def _clock(v) -> str:
    return v.split("T", 1)[1][:5] if isinstance(v, str) and "T" in v else ""


def _kept(d: dict) -> dict:
    return {k: v for k, v in d.items() if v is not None and v != ""}


def shape(f: dict, air: dict | None = None) -> dict:
    """Open-Meteo's columns as rows the page can draw."""
    from .tools.web import _WMO
    cur, hour, day = f.get("current") or {}, f.get("hourly") or {}, f.get("daily") or {}

    def col(table, key, i):
        vals = table.get(key) or []
        return vals[i] if i < len(vals) else None
    now = _kept({
        "temp": _round(cur.get("temperature_2m")), "feels": _round(cur.get("apparent_temperature")),
        "code": cur.get("weather_code"), "desc": _WMO.get(cur.get("weather_code"), "mixed"), "is_day": bool(cur.get("is_day", 1)),
        "humidity": _round(cur.get("relative_humidity_2m")), "dew_point": _round(cur.get("dew_point_2m")),
        "wind": _round(cur.get("wind_speed_10m")), "wind_dir": _wind(cur.get("wind_direction_10m")), "gusts": _round(cur.get("wind_gusts_10m")),
        "cloud": _round(cur.get("cloud_cover")), "pressure": _round(cur.get("pressure_msl")),
        "visibility_km": None if _number(cur.get("visibility")) is None else round(_number(cur.get("visibility")) / 1000),
        "rain_now": _round(cur.get("precipitation"), 1)})
    this_hour = str(cur.get("time") or "")[:13]
    hours = [_kept({"time": t, "temp": _round(col(hour, "temperature_2m", i)), "code": col(hour, "weather_code", i),
                    "is_day": bool(col(hour, "is_day", i)), "rain": _round(col(hour, "precipitation_probability", i)),
                    "mm": _round(col(hour, "precipitation", i), 1), "wind": _round(col(hour, "wind_speed_10m", i)),
                    "uv": _round(col(hour, "uv_index", i))})
             for i, t in enumerate(hour.get("time") or []) if str(t)[:13] >= this_hour][:HOURS]
    days = [_kept({"date": d, "code": col(day, "weather_code", i), "desc": _WMO.get(col(day, "weather_code", i), "mixed"),
                   "min": _round(col(day, "temperature_2m_min", i)), "max": _round(col(day, "temperature_2m_max", i)),
                   "rain": _round(col(day, "precipitation_probability_max", i)), "mm": _round(col(day, "precipitation_sum", i), 1),
                   "wind": _round(col(day, "wind_speed_10m_max", i)), "gusts": _round(col(day, "wind_gusts_10m_max", i)),
                   "uv": _round(col(day, "uv_index_max", i)), "sunrise": _clock(col(day, "sunrise", i)), "sunset": _clock(col(day, "sunset", i))})
            for i, d in enumerate(day.get("time") or [])][:DAYS]
    a = (air or {}).get("current") or {}
    return {"now": now, "hours": hours, "days": [d for d in days if "min" in d and "max" in d],
            "air": _kept({"aqi": _round(a.get("us_aqi")), "pm25": _round(a.get("pm2_5")), "pm10": _round(a.get("pm10"))})}


def _fetch(city: str) -> dict | None:
    import httpx
    loc = resolve_weather_location(city)
    if loc is None:
        return None
    where = {"latitude": loc["latitude"], "longitude": loc["longitude"], "timezone": "auto"}
    r = httpx.get("https://api.open-meteo.com/v1/forecast", timeout=8, params={**where, "forecast_days": DAYS,
        "current": "temperature_2m,apparent_temperature,weather_code,is_day,relative_humidity_2m,dew_point_2m,wind_speed_10m,"
                   "wind_direction_10m,wind_gusts_10m,cloud_cover,pressure_msl,visibility,precipitation",
        "hourly": "temperature_2m,weather_code,is_day,precipitation_probability,precipitation,wind_speed_10m,uv_index",
        "daily": "weather_code,temperature_2m_min,temperature_2m_max,precipitation_probability_max,precipitation_sum,"
                 "wind_speed_10m_max,wind_gusts_10m_max,uv_index_max,sunrise,sunset"})
    r.raise_for_status()
    air = None
    try:
        air = httpx.get("https://air-quality-api.open-meteo.com/v1/air-quality", timeout=5,
                        params={**where, "current": "us_aqi,pm2_5,pm10"}).json()
    except Exception:  # noqa: BLE001 — the page just leaves the air out
        pass
    return {"city": loc["name"], "at": time.time(), **shape(r.json(), air)}


def page() -> dict:
    city = str(store.get("city") or "Melbourne")
    w = _cached(f"weather-page:{city}", KEEP, lambda: _fetch(city))
    return {"ok": bool(w), **(w or {}), "fire": _cached("fire", KEEP, fire_data)}
