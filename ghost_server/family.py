"""The family map: everyone at once, live, on one 3D map.

Opened from Ghost's screens as a link that lasts an hour (/family/<token>, made by tracking.issue like a
one-person map). It shows each person with their place, how long they've been there, speed and battery; the saved
places (Home Assistant zones); how far each person is from every saved place; the road between them; and where
they've been on a day. While it's open, the phones of people who are out are asked for fresh positions.

The map itself is MapLibre (served by Ghost) with OpenFreeMap's OpenStreetMap tiles: no key and no account.
"""
from __future__ import annotations

import datetime as dt
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx

from . import store, tracking

EVERYONE = "*"                   # what a family link is for, in place of one person's entity
NOW_ONLY = "*now"                # the same on a child's device: where everyone is, not where they've been
STAY_M, STAY_MIN = 150, 8        # this close together for this long is a stop
DAYS_BACK = 6
PHOTO = re.compile(r"^/api/image/serve/[A-Za-z0-9]+/\d+x\d+$")
_pool = ThreadPoolExecutor(4, thread_name_prefix="family")
_states_lock = threading.Lock()
_states: list = [0.0, []]


def states() -> list[dict]:
    """Home Assistant's states, shared by every open map for a couple of seconds."""
    with _states_lock:
        if time.time() - _states[0] > 2:
            got = tracking._ha("GET", "/api/states").json()
            _states[:] = [time.time(), got]
        return _states[1]


def allowed(tok: str) -> bool:
    ln = tracking.link(tok)
    return bool(ln and ln.entity in (EVERYONE, NOW_ONLY) and store.get("tracking_enabled"))


def places(all_states: list[dict]) -> list[dict]:
    out = []
    for z in all_states:
        a = z.get("attributes") or {}
        pt = tracking.position(z)
        if str(z.get("entity_id", "")).startswith("zone.") and pt and not a.get("passive"):
            out.append({"id": z["entity_id"], "name": str(a.get("friendly_name") or z["entity_id"][5:]), "lat": pt[0], "lon": pt[1],
                        "radius": min(2000, max(30, float(a.get("radius") or 100))), "home": z["entity_id"] == "zone.home"})
    return sorted(out, key=lambda p: (not p["home"], p["name"].lower()))


def battery(p: dict, by_id: dict[str, dict]) -> dict:
    """The phone's battery, from the sensors its Home Assistant app adds."""
    src = str((p.get("attributes") or {}).get("source") or "")
    if not src.startswith("device_tracker."):
        return {}
    phone = src.split(".", 1)[1]
    try:
        level = round(float(by_id[f"sensor.{phone}_battery_level"]["state"]))
    except (KeyError, TypeError, ValueError):
        return {}
    state = str((by_id.get(f"sensor.{phone}_battery_state") or {}).get("state") or "").lower()
    return {"battery": max(0, min(100, level)), "charging": state in ("charging", "full")}


def _person(p: dict, all_states: list[dict], by_id: dict[str, dict], spots: list[dict]) -> dict:
    s = tracking.snapshot(p, all_states)
    entity = p["entity_id"]
    s.pop("home", None)
    pic = str((p.get("attributes") or {}).get("entity_picture") or "")
    s["photo"] = bool(PHOTO.match(pic.split("?")[0]))
    s |= battery(p, by_id)
    if s["at_home"] or s["zone"]:
        s["since"] = tracking._when(p.get("last_changed") or "") or None
    if s["lat"] is not None:
        tracking.seed_trail(entity)
        if not s["at_home"]:
            s["trail"] = tracking.trail(entity)
        s["from"] = {z["id"]: round(tracking.distance_km((s["lat"], s["lon"]), (z["lat"], z["lon"])), 2) for z in spots}
    return s


def live(tok: str) -> dict | None:
    if not allowed(tok):
        return None
    all_states = states()
    by_id = {str(s.get("entity_id")): s for s in all_states}
    spots, people = places(all_states), tracking.people(all_states)
    found = list(_pool.map(lambda p: _person(p, all_states, by_id, spots), people))
    for p, s in zip(people, found):
        if not s["at_home"]:                               # a phone at home isn't kept awake for this
            threading.Thread(target=tracking.ping, args=(p,), daemon=True).start()
    ln = tracking.link(tok)
    return {"people": found, "places": spots, "days": bool(ln and ln.entity == EVERYONE),
            "expires_in": int(ln.until - time.time()) if ln else 0}


def _point(all_states: list[dict], entity: str) -> tuple[float, float] | None:
    s = next((s for s in all_states if s.get("entity_id") == entity), None)
    return tracking.position(s) if s and entity.startswith(("person.", "zone.")) else None


def route(tok: str, frm: str, to: str) -> dict | None:
    """The drive between two people or places: the road, how far, how long."""
    if not allowed(tok):
        return None
    all_states = states()
    a, b = _point(all_states, frm), _point(all_states, to)
    if not a or not b:
        return {"ok": False}
    straight = tracking.distance_km(a, b)
    try:
        r = httpx.get(f"https://router.project-osrm.org/route/v1/driving/{a[1]},{a[0]};{b[1]},{b[0]}",
                      params={"overview": "full", "geometries": "geojson"}, headers=tracking.UA, timeout=8)
        best = r.json()["routes"][0]
        return {"ok": True, "road": True, "km": round(best["distance"] / 1000, 1), "min": max(1, round(best["duration"] / 60)),
                "line": best["geometry"]["coordinates"]}
    except Exception:  # noqa: BLE001 — the router is a free public service: say how far in a straight line instead
        return {"ok": True, "road": False, "km": round(straight, 1), "min": None, "line": [[a[1], a[0]], [b[1], b[0]]]}


def stops(rows: list[dict], until: float) -> list[dict]:
    """A day of positions as places stayed at and the trips between them."""
    pts = []
    for r in rows:
        pt, t = tracking.position(r), tracking._when(r.get("last_updated") or r.get("last_changed") or "")
        if pt and t:
            pts.append((t, pt, str(r.get("state") or "")))
    pts.sort(key=lambda x: x[0])
    out: list[dict] = []
    i = 0
    while i < len(pts):
        t0, at, state = pts[i]
        named = state not in ("not_home", "unknown", "unavailable", "")
        j = i + 1
        while j < len(pts) and ((named and pts[j][2] == state) or
                                (not named and pts[j][2] == state and tracking.distance_km(at, pts[j][1]) * 1000 <= STAY_M)):
            j += 1
        left = pts[j][0] if j < len(pts) else until
        if named or left - t0 >= STAY_MIN * 60:
            name = "Home" if state == "home" else state if named else None
            if out and out[-1]["kind"] == "stay" and out[-1]["name"] == name and name:
                out[-1]["to"] = left
            else:
                out.append({"kind": "stay", "name": name, "lat": at[0], "lon": at[1], "from": t0, "to": left})
            i = j
            continue
        if not out or out[-1]["kind"] != "trip":
            before = out[-1] if out else None
            start = (before["lat"], before["lon"]) if before else at
            out.append({"kind": "trip", "from": t0, "to": t0, "km": 0.0, "line": [[start[1], start[0]]]})
        trip = out[-1]
        last = trip["line"][-1]
        end = pts[i + 1][1] if i + 1 < len(pts) else at       # up to where they next were
        for q in ([at] if end == at else [at, end]):
            trip["km"] += tracking.distance_km((last[1], last[0]), q)
            last = [q[1], q[0]]
            trip["line"].append(last)
        trip["to"] = pts[i + 1][0] if i + 1 < len(pts) else t0
        i += 1
    for s in out:
        if "km" in s:
            s["km"] = round(s["km"], 1)
    return [s for s in out if s["kind"] == "stay" or s["km"] >= .2]


def day(tok: str, who: str, back: int = 0) -> dict | None:
    """Where someone went today, or on one of the last few days."""
    if not allowed(tok):
        return None
    ln = tracking.link(tok)
    if not ln or ln.entity != EVERYONE or not re.fullmatch(r"person\.[a-z0-9_]+", who or ""):
        return {"items": []}
    from .today import midnight
    first = midnight()
    for _ in range(max(0, min(DAYS_BACK, back))):
        first = midnight(first - 3600)                     # by the calendar, so a 23 or 25 hour day is still a day
    until = min(midnight(first + 26 * 3600), time.time())
    start, end = (dt.datetime.fromtimestamp(t, dt.timezone.utc) for t in (first, until))
    rows = tracking._ha("GET", f"/api/history/period/{start.isoformat()}", params={"filter_entity_id": who, "end_time": end.isoformat()}).json()
    items = stops(rows[0] if rows else [], end.timestamp())
    for s in items:
        if s["kind"] == "stay" and not s["name"]:
            s["name"] = tracking.place_name(s["lat"], s["lon"]) or "Stopped"
    return {"items": items}


def photo(tok: str, who: str) -> tuple[bytes, str] | None:
    """Someone's Home Assistant picture."""
    if not allowed(tok):
        return None
    p = next((s for s in states() if s.get("entity_id") == who and who.startswith("person.")), None)
    path = str(((p or {}).get("attributes") or {}).get("entity_picture") or "").split("?")[0]
    if not PHOTO.match(path):
        return None
    r = tracking._ha("GET", path)
    kind = str(r.headers.get("content-type") or "").split(";")[0]
    return (r.content, kind) if r.status_code == 200 and kind in ("image/jpeg", "image/png", "image/webp") else None


def page(tok: str) -> str:
    return (Path(__file__).parent / "static" / "family.html").read_text(encoding="utf-8").replace("__TOKEN__", tok)


CSP = ("default-src 'none'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob: "
       "https://tiles.openfreemap.org; connect-src 'self' https://tiles.openfreemap.org; worker-src blob:; base-uri 'none'; "
       "form-action 'none'; frame-ancestors 'none'")
