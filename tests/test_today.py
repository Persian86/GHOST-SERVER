"""Seen today: comings and goings, faces and plates, doorbell and guard alerts, the alarm."""
import time

import pytest
from fastapi.testclient import TestClient

from ghost_server import frigate, store, today

NOW = time.mktime((2026, 12, 8, 18, 0, 0, 0, 0, -1))
T = lambda h, m: time.mktime((2026, 12, 8, h, m, 0, 0, 0, -1))   # noqa: E731
ISO = lambda t: time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(t))   # noqa: E731

STATES = [{"entity_id": "person.jane", "state": "home", "attributes": {"friendly_name": "Jane"}},
          {"entity_id": "alarm_control_panel.house_security_panel", "state": "disarmed", "attributes": {}}]
HISTORY = [[{"entity_id": "person.jane", "state": "home", "last_changed": ISO(T(0, 0))},
            {"state": "not_home", "last_changed": ISO(T(8, 30))},
            {"state": "Mia School", "last_changed": ISO(T(8, 45))},
            {"state": "not_home", "last_changed": ISO(T(8, 55))},
            {"state": "home", "last_changed": ISO(T(15, 10))}],
           [{"entity_id": "alarm_control_panel.house_security_panel", "state": "disarmed", "last_changed": ISO(T(0, 0))},
            {"state": "armed_away", "last_changed": ISO(T(9, 0))},
            {"state": "disarmed", "last_changed": ISO(T(15, 11))}]]
FRIGATE = [{"id": "1765000000.1-abc", "camera": "driveway", "label": "person", "sub_label": ["Jane", .94],
            "start_time": T(15, 9), "has_snapshot": True},
           {"id": "1765000000.2-abd", "camera": "driveway", "label": "person", "sub_label": ["Jane", .9],
            "start_time": T(15, 12)},                                   # same person, same camera: once
           {"id": "1765000000.3-abe", "camera": "driveway", "label": "car", "data": {"recognized_license_plate": "XYZ987"},
            "start_time": T(11, 0)},
           {"id": "1765000000.4-abf", "camera": "driveway", "label": "person", "start_time": T(12, 0)}]   # nobody known


@pytest.fixture
def env(tmp_path, monkeypatch):
    store.init(tmp_path / "t.db")
    store.put(frigate.ENABLED, True)
    store.put(frigate.MAP, {"driveway": "Driveway"})

    def ha(path, **kw):
        return STATES if path == "/api/states" else HISTORY
    monkeypatch.setattr(today, "_ha", ha)

    class C:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def get(self, path, params=None): return type("R", (), {"json": lambda s: FRIGATE})()
    monkeypatch.setattr(frigate, "_http", lambda: C())
    monkeypatch.setattr(time, "time", lambda: NOW)
    store.add_event("", "camera_alert", {"camera": "Door bell", "summary": "Someone at the front door: a courier.",
                                         "picture": "/files/abc", "door": "visitor"})
    return tmp_path


def test_the_day_in_order(env):
    items = today.gather(NOW)
    texts = [i["text"] for i in items]
    assert texts.index("Jane got home") < texts.index("Jane left home")          # newest first
    assert "Jane arrived at Mia School" in texts
    assert "Alarm turned on (Away)" in texts and "Alarm turned off" in texts
    assert texts.count("Jane at the Driveway") == 1 and "Car XYZ987 at the Driveway" in texts
    assert not any("person" in t.lower() for t in texts)                             # unknown people aren't listed
    assert "Someone at the front door: a courier." in texts
    s = today.summary(items)
    assert s.startswith("Today: ") and "Jane got home at 3:10 pm" in s and "Cameras saw Car XYZ987, Jane" in s and ".." not in s


def test_the_page_opens_through_its_short_link_only(env):
    from ghost_server import app as appmod
    c = TestClient(appmod.app)
    tok = today.issue()
    r = c.get(f"/cam/{tok}")
    assert r.status_code == 200 and "Seen today" in r.text and "Jane got home" in r.text
    assert c.get("/cam/today-nonsense").status_code == 410
    assert c.get(f"/cam/{tok}/pic/../../etc").status_code in (404, 410) and c.get(f"/cam/{tok}/pic/x.jpg").status_code == 404
    assert c.get(f"/cam/{tok}", headers={"Cf-Ray": "x", "Cf-Connecting-Ip": "203.0.113.9"}).status_code == 200


def test_the_voice_tool(env, monkeypatch):
    from ghost_server.tools import Ctx, TOOLS, load
    load()
    out = TOOLS["seen_today"].handler({"show": False}, Ctx())
    assert out.startswith("Today: ")


def test_tablets_get_a_fresh_link_for_the_seen_today_button(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from ghost_server import app as appmod, store, today
    store.init(tmp_path / "t2.db")
    monkeypatch.setattr(today, "gather", lambda now=None: [])
    appmod.app.dependency_overrides[appmod.device_auth] = lambda: {"id": "dev_1", "name": "Kitchen"}
    try:
        r = TestClient(appmod.app).get("/api/v1/today")
        body = r.json()
        assert r.status_code == 200 and body["path"].startswith("/cam/today-")
        assert body["summary"].startswith("Nothing to report today") and body["items"] == []
        monkeypatch.setattr(today, "gather", lambda now=None: [{"at": 5.0, "kind": "parcel", "icon": "x", "text": "Parcel left", "pic": "f-1"}] * 40)
        body = TestClient(appmod.app).get("/api/v1/today").json()
        assert len(body["items"]) == 30 and body["items"][0] == {"at": 5.0, "kind": "parcel", "text": "Parcel left"}
    finally:
        appmod.app.dependency_overrides.clear()


def test_security_page_endpoint(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from ghost_server import alarm, app as appmod, store
    store.init(tmp_path / "t3.db")
    monkeypatch.setattr(alarm, "_ha_states", lambda: [])
    appmod.app.dependency_overrides[appmod.device_auth] = lambda: {"id": "dev_1", "name": "Kitchen"}
    try:
        c = TestClient(appmod.app)
        body = c.get("/api/v1/security").json()
        assert body["checks"] == [] and body["alarm"]["panel"] == ""
        monkeypatch.setattr(alarm, "_ha_states", lambda: (_ for _ in ()).throw(ConnectionError()))
        assert c.get("/api/v1/security").status_code == 502
    finally:
        appmod.app.dependency_overrides.clear()
