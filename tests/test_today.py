"""Seen today: comings and goings, faces and plates, doorbell and guard alerts, the alarm."""
import time

import pytest
from fastapi.testclient import TestClient

from ghost_server import frigate, store, today

NOW = time.mktime((2026, 12, 8, 18, 0, 0, 0, 0, -1))
T = lambda h, m: time.mktime((2026, 12, 8, h, m, 0, 0, 0, -1))   # noqa: E731
ISO = lambda t: time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(t))   # noqa: E731

STATES = [{"entity_id": "person.hayley", "state": "home", "attributes": {"friendly_name": "Hayley"}},
          {"entity_id": "alarm_control_panel.house_security_panel", "state": "disarmed", "attributes": {}}]
HISTORY = [[{"entity_id": "person.hayley", "state": "home", "last_changed": ISO(T(0, 0))},
            {"state": "not_home", "last_changed": ISO(T(8, 30))},
            {"state": "Zoey School", "last_changed": ISO(T(8, 45))},
            {"state": "not_home", "last_changed": ISO(T(8, 55))},
            {"state": "home", "last_changed": ISO(T(15, 10))}],
           [{"entity_id": "alarm_control_panel.house_security_panel", "state": "disarmed", "last_changed": ISO(T(0, 0))},
            {"state": "armed_away", "last_changed": ISO(T(9, 0))},
            {"state": "disarmed", "last_changed": ISO(T(15, 11))}]]
FRIGATE = [{"id": "1765000000.1-abc", "camera": "driveway", "label": "person", "sub_label": ["Hayley", .94],
            "start_time": T(15, 9), "has_snapshot": True},
           {"id": "1765000000.2-abd", "camera": "driveway", "label": "person", "sub_label": ["Hayley", .9],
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
    assert texts.index("Hayley got home") < texts.index("Hayley left home")          # newest first
    assert "Hayley arrived at Zoey School" in texts
    assert "Alarm turned on (Away)" in texts and "Alarm turned off" in texts
    assert texts.count("Hayley at the Driveway") == 1 and "Car XYZ987 at the Driveway" in texts
    assert not any("person" in t.lower() for t in texts)                             # unknown people aren't listed
    assert "Someone at the front door: a courier." in texts
    s = today.summary(items)
    assert s.startswith("Today: ") and "Hayley got home at 3:10 pm" in s and "Cameras saw Car XYZ987, Hayley" in s and ".." not in s


def test_the_page_opens_through_its_short_link_only(env):
    from ghost_server import app as appmod
    c = TestClient(appmod.app)
    tok = today.issue()
    r = c.get(f"/cam/{tok}")
    assert r.status_code == 200 and "Seen today" in r.text and "Hayley got home" in r.text
    assert c.get("/cam/today-nonsense").status_code == 410
    assert c.get(f"/cam/{tok}/pic/../../etc").status_code in (404, 410) and c.get(f"/cam/{tok}/pic/x.jpg").status_code == 404
    assert c.get(f"/cam/{tok}", headers={"Cf-Ray": "x", "Cf-Connecting-Ip": "203.0.113.9"}).status_code == 200


def test_the_voice_tool(env, monkeypatch):
    from ghost_server.tools import Ctx, TOOLS, load
    load()
    out = TOOLS["seen_today"].handler({"show": False}, Ctx())
    assert out.startswith("Today: ")
