"""Somewhere on the map: "show me Luna Park on a map", "where's the nearest petrol station?".

The place is looked up in OpenStreetMap (Nominatim), close to home first and then anywhere, and shown on the same kind
of map as the family's (/family/<token>, see app.py), with a pin, the drive from home and a Directions button. The link
only knows the places that were found: it can't read where anybody is.

What's sent out is the name asked for and a rough box around home (about 10 km coarse), at most one lookup a second.
"""
from __future__ import annotations

import re
import time
from pathlib import Path

import httpx

from . import tracking

KIND = "@places"                # what a link like this is for (tracking.Link.entity), never a person's
NEAR = (.2, .6)                 # degrees round home to look in: about 20 km, then 60
KEEP = 6 * 3600
# what people say → OpenStreetMap's word for the kind of place
KINDS = {"petrol station": "fuel", "petrol": "fuel", "servo": "fuel", "service station": "fuel", "gas station": "fuel", "chemist": "pharmacy", "pharmacy": "pharmacy",
         "hospital": "hospital", "supermarket": "supermarket", "cafe": "cafe", "coffee shop": "cafe", "restaurant": "restaurant", "takeaway": "fast_food",
         "park": "park", "playground": "playground", "toilet": "toilets", "public toilet": "toilets", "atm": "atm", "bank": "bank", "post office": "post_office",
         "police station": "police", "library": "library", "school": "school", "vet": "veterinary", "doctor": "doctors", "dentist": "dentist", "cinema": "cinema",
         "car park": "parking", "parking": "parking", "ev charger": "charging_station", "charging station": "charging_station", "beach": "beach", "swimming pool": "swimming_pool"}
_found: dict[str, tuple[float, dict]] = {}
_cache: dict[tuple, tuple[float, list]] = {}


def tidy(text: str) -> str:
    text = re.sub(r"\s+", " ", re.sub(r"[\x00-\x1f\[\]]", " ", str(text or ""))).strip(" .,?!")[:120]
    text = re.sub(r"\s+(on|in) (a |the |my )?map$", "", text, flags=re.I)
    return re.sub(r"^((the|a|an|my) )?((nearest|closest) )?", "", text, flags=re.I).strip()


def _ask(q: str, box: tuple | None) -> list[dict]:
    key = (q.lower(), box)
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < KEEP:
        return hit[1]
    with tracking._geo_lock:                              # one lookup a second, shared with street names
        wait = 1.05 - (time.time() - tracking._geo_last[0])
        if wait > 0:
            time.sleep(wait)
        tracking._geo_last[0] = time.time()
    params = {"format": "jsonv2", "q": q, "limit": 40, "addressdetails": 1, "accept-language": "en"}
    if box:
        params |= {"viewbox": ",".join(map(str, box)), "bounded": 1}
    r = httpx.get("https://nominatim.openstreetmap.org/search", params=params, headers=tracking.UA, timeout=8)
    r.raise_for_status()
    rows = r.json()
    rows = rows if isinstance(rows, list) else []
    if len(_cache) > 200:
        _cache.clear()
    _cache[key] = (time.time(), rows)
    return rows


def _place(row: dict) -> dict | None:
    try:
        lat, lon = float(row["lat"]), float(row["lon"])
    except (KeyError, TypeError, ValueError):
        return None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    a = row.get("address") or {}
    road = " ".join(str(x) for x in (a.get("house_number"), a.get("road")) if x)
    area = a.get("suburb") or a.get("town") or a.get("village") or a.get("city_district") or a.get("city") or a.get("county") or ""
    parts = str(row.get("display_name") or "").split(", ")
    name = str(row.get("name") or "").strip() or road or parts[0] or "This place"
    where = ", ".join(x for x in (road if road != name else "", str(area) if area != name else "", str(a.get("state") or a.get("country") or "")) if x)
    return {"name": name[:90], "where": (where or ", ".join(parts[1:4]))[:140], "lat": lat, "lon": lon}


def search(text: str, home: tuple[float, float] | None) -> list[dict]:
    """Up to five places, nearest first when they're near home. [] when there's no such place."""
    want = tidy(text)
    if len(want) < 2:
        return []
    low = want.lower()
    kind = KINDS.get(low) or KINDS.get(low.removesuffix("s"))
    rows, close = [], False
    if home:
        la, lo = round(home[0], 1), round(home[1], 1)
        for reach in NEAR:
            box = tuple(round(x, 1) for x in (lo - reach, la + reach, lo + reach, la - reach))
            rows = _ask(f"[{kind}]" if kind else want, box)
            if rows:
                close = True
                break
    if not rows:
        rows = _ask(want, None)
    out: list[dict] = []
    for p in filter(None, map(_place, rows)):
        if home:
            p["km"] = round(tracking.distance_km(home, (p["lat"], p["lon"])), 1)
        if not any(o["name"] == p["name"] and tracking.distance_km((o["lat"], o["lon"]), (p["lat"], p["lon"])) < .3 for o in out):
            out.append(p)
    if close:
        out.sort(key=lambda p: p["km"])
    return out[:5]


def find(text: str) -> list[dict]:
    """One of the family's own saved places by name, or somewhere from the map."""
    states = tracking._ha("GET", "/api/states").json()
    home, want = tracking.home_point(states), tracking._norm(tidy(text))
    for z in tracking._zones(states):
        pt, name = tracking.position(z), str((z.get("attributes") or {}).get("friendly_name") or "")
        if pt and want and tracking._norm(name) == want:
            km = {"km": round(tracking.distance_km(home, pt), 1)} if home else {}
            return [{"name": name, "where": "Saved place", "lat": pt[0], "lon": pt[1], **km}]
    return search(text, home)


def issue(places: list[dict], asked_by: str = "") -> str:
    """A link to a map of these places, for an hour."""
    now = time.time()
    tok = tracking.issue(KIND, asked_by)
    for k in [k for k, v in _found.items() if v[0] < now]:
        _found.pop(k, None)
    _found[tok] = (now + tracking.LINK_TTL, {"places": places})
    return tok


def _open(tok: str) -> dict | None:
    ln, hit = tracking.link(tok), _found.get(tok)
    return hit[1] if ln and ln.entity == KIND and hit and hit[0] > time.time() else None


def allowed(tok: str) -> bool:
    return _open(tok) is not None


def data(tok: str) -> dict | None:
    return _open(tok)


def drive(tok: str, n: int) -> dict | None:
    """The drive from home to one of them."""
    got = _open(tok)
    if got is None:
        return None
    if not 0 <= n < len(got["places"]):
        return {"ok": False}
    p = got["places"][n]
    home = tracking.home_point(tracking._ha("GET", "/api/states").json())
    if not home or tracking.distance_km(home, (p["lat"], p["lon"])) > 1500:
        return {"ok": False}
    try:
        r = httpx.get(f"https://router.project-osrm.org/route/v1/driving/{home[1]},{home[0]};{p['lon']},{p['lat']}",
                      params={"overview": "full", "geometries": "geojson"}, headers=tracking.UA, timeout=8)
        best = r.json()["routes"][0]
        return {"ok": True, "km": round(best["distance"] / 1000, 1), "min": max(1, round(best["duration"] / 60)), "line": best["geometry"]["coordinates"]}
    except Exception:  # noqa: BLE001 — a free public service: the map is still useful without the road
        return {"ok": False}


def page(tok: str) -> str:
    return (Path(__file__).parent / "static" / "places.html").read_text(encoding="utf-8").replace("__TOKEN__", tok)
