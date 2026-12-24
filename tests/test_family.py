import time

import httpx
import pytest

from ghost_server import access, family, store, tracking

HOME = (-33.8000, 151.2000)


def iso(t):
    import datetime as dt
    return dt.datetime.fromtimestamp(t, dt.timezone.utc).isoformat()


@pytest.fixture
def ha(tmp_path, monkeypatch):
    store.init(tmp_path / "family.db")
    now = time.time()
    states = [
        {"entity_id": "zone.home", "attributes": {"latitude": HOME[0], "longitude": HOME[1], "friendly_name": "Home", "radius": 80}},
        {"entity_id": "zone.school", "attributes": {"latitude": -33.85, "longitude": 151.21, "friendly_name": "School"}},
        {"entity_id": "zone.hidden", "attributes": {"latitude": -33.9, "longitude": 151.21, "friendly_name": "Hidden", "passive": True}},
        {"entity_id": "person.alex", "state": "not_home", "last_updated": iso(now - 20), "last_changed": iso(now - 900),
         "attributes": {"friendly_name": "Alex", "latitude": -33.84, "longitude": 151.20, "speed": 15, "source": "device_tracker.alex_phone"}},
        {"entity_id": "person.sam", "state": "home", "last_updated": iso(now - 60), "last_changed": iso(now - 7200),
         "attributes": {"friendly_name": "Sam", "latitude": HOME[0], "longitude": HOME[1], "source": "device_tracker.sam_phone",
                        "entity_picture": "/api/image/serve/abc123/512x512"}},
        {"entity_id": "person.kit", "state": "unknown", "attributes": {"friendly_name": "Kit", "entity_picture": "/api/config"}},
        {"entity_id": "sensor.alex_phone_battery_level", "state": "18"},
        {"entity_id": "sensor.sam_phone_battery_level", "state": "77.4"},
        {"entity_id": "sensor.sam_phone_battery_state", "state": "Charging"},
    ]
    calls = []

    def fake(method, path, **kw):
        calls.append((method, path))
        req = httpx.Request(method, "http://ha" + path)
        if path == "/api/states":
            return httpx.Response(200, json=states, request=req)
        if path.startswith("/api/image/"):
            return httpx.Response(200, content=b"pic", headers={"content-type": "image/jpeg"}, request=req)
        return httpx.Response(200, json=[[]], request=req)
    monkeypatch.setattr(tracking, "_ha", fake)
    monkeypatch.setattr(tracking, "place_name", lambda *a: "High Street")
    monkeypatch.setattr(tracking, "drive_minutes", lambda *a: 9)
    monkeypatch.setattr(tracking, "ping", lambda p, **k: calls.append(("ping", p["entity_id"])))
    family._states[:] = [0.0, []]
    tracking._trails.clear()
    tracking._seeded.clear()
    store.put("tracking_enabled", True)
    return calls


def test_everyone_with_battery_time_there_and_every_distance(ha):
    d = family.live(tracking.issue(family.EVERYONE))
    alex, sam, kit = d["people"]
    assert (alex["battery"], alex["charging"], sam["battery"], sam["charging"]) == (18, False, 77, True)
    assert alex["moving"] and "since" not in alex and sam["since"] and "battery" not in kit
    assert set(alex["from"]) == {"zone.home", "zone.school"} and 4 < alex["from"]["zone.home"] < 5 and sam["from"]["zone.home"] == 0
    assert [p["name"] for p in d["places"]] == ["Home", "School"] and d["days"]
    assert sam["photo"] and not kit["photo"] and "home" not in alex
    time.sleep(.05)
    assert ("ping", "person.alex") in ha and ("ping", "person.sam") not in ha      # a phone at home is left alone


def test_only_a_family_link_opens_the_family_map(ha):
    one = tracking.issue("person.alex")
    for work in (family.live, lambda t: family.route(t, "person.alex", "zone.home"), lambda t: family.day(t, "person.alex"), lambda t: family.photo(t, "person.sam")):
        assert work(one) is None and work("nonsense") is None
    child = tracking.issue(family.NOW_ONLY)
    assert family.live(child)["days"] is False and family.day(child, "person.alex") == {"items": []}
    assert tracking.live(tracking.issue(family.EVERYONE)) is None
    store.put("tracking_enabled", False)
    assert family.live(child) is None


def test_photo_is_only_a_home_assistant_picture(ha):
    tok = tracking.issue(family.EVERYONE)
    assert family.photo(tok, "person.sam") == (b"pic", "image/jpeg")
    assert family.photo(tok, "person.kit") is None and ("GET", "/api/config") not in ha
    assert family.photo(tok, "zone.home") is None


def test_the_road_or_a_straight_line(ha, monkeypatch):
    tok = tracking.issue(family.EVERYONE)
    good = {"routes": [{"distance": 6100, "duration": 720, "geometry": {"coordinates": [[151.2, -33.84], [151.2, -33.8]]}}]}
    monkeypatch.setattr(httpx, "get", lambda url, **k: httpx.Response(200, json=good, request=httpx.Request("GET", url)))
    r = family.route(tok, "person.alex", "zone.home")
    assert (r["road"], r["km"], r["min"]) == (True, 6.1, 12)
    monkeypatch.setattr(httpx, "get", lambda *a, **k: (_ for _ in ()).throw(httpx.ConnectError("down")))
    r = family.route(tok, "person.alex", "zone.home")
    assert r["ok"] and not r["road"] and r["min"] is None and len(r["line"]) == 2
    assert family.route(tok, "person.kit", "zone.home") == {"ok": False}
    assert family.route(tok, "sensor.alex_phone_battery_level", "zone.home") == {"ok": False}


def test_a_day_becomes_places_and_trips():
    t = 1_800_000_000
    def at(m, state, lat, lon=151.2):
        return {"state": state, "last_updated": iso(t + m * 60), "attributes": {"latitude": lat, "longitude": lon}}
    rows = [at(0, "home", -33.80), at(30, "home", -33.80), at(60, "not_home", -33.81), at(63, "not_home", -33.83), at(66, "School", -33.85),
            at(90, "School", -33.85), at(100, "not_home", -33.84), at(104, "not_home", -33.82), at(130, "not_home", -33.8201), at(140, "home", -33.80)]
    got = family.stops(rows, t + 200 * 60)
    assert [(s["kind"], s.get("name")) for s in got] == [("stay", "Home"), ("trip", None), ("stay", "School"), ("trip", None), ("stay", None), ("stay", "Home")] or \
           [(s["kind"], s.get("name")) for s in got] == [("stay", "Home"), ("trip", None), ("stay", "School"), ("trip", None), ("stay", None), ("trip", None), ("stay", "Home")]
    assert (got[0]["to"] - got[0]["from"]) / 60 == 60 and 5 < got[1]["km"] < 6 and got[-1]["to"] == t + 200 * 60
    assert family.stops([], t) == []


def test_guests_cannot_open_it_and_the_page_carries_no_names(ha):
    assert ("POST", "/api/v1/people/map") in access.PUBLIC_ROUTES           # the handler itself refuses guests
    html = family.page("abc")
    from fastapi.testclient import TestClient
    from ghost_server.app import app
    c, tok = TestClient(app), tracking.issue(family.EVERYONE)
    page = c.get("/family/" + tok)
    assert page.status_code == 200 and page.headers["content-security-policy"] == family.CSP and tok in page.text
    assert c.get(f"/family/{tok}/live").json()["people"][0]["name"] == "Alex" and c.get("/family/nope/live").status_code == 410
    assert "maplibre" in c.get("/family/assets/maplibre-gl.js").text[:400].lower() and c.get("/family/assets/app.py").status_code == 404
    assert c.post("/api/v1/people/map").status_code in (401, 403)
    assert "/family/abc" in html and "innerHTML" not in html and "'unsafe-eval'" not in family.CSP


def test_over_the_web(ha):
    from fastapi.testclient import TestClient
    from ghost_server import security
    from ghost_server.app import app
    security.reset_all()
    store.put("approve_new_devices", False)
    did, key = store.redeem_pair_code(store.new_pair_code(), "Phone", "phone")
    c = TestClient(app)
    assert c.post("/api/v1/people/map").status_code in (401, 403)
    path = c.post("/api/v1/people/map", headers={"Authorization": "Bearer " + key}).json()["path"]
    page = c.get(path)
    assert page.status_code == 200 and "frame-ancestors 'none'" in page.headers["content-security-policy"]
    assert len(c.get(path + "/live").json()["people"]) == 3
    assert c.get(path + "/day?who=person.alex&back=2").json() == {"items": []}
    assert c.get(path + "/photo?who=person.sam").content == b"pic" and c.get(path + "/photo?who=person.kit").status_code == 404
    assert c.get("/family/assets/maplibre-gl.js").status_code == 200 and c.get("/family/assets/app.py").status_code == 404
    assert c.get("/family/nope").status_code == 410 and c.get("/family/nope/live").status_code == 410
