"""Would somebody at the door be announced, and to whom?"""
from types import SimpleNamespace

import pytest

from ghost_server import cameras, door, health, quiet, store, watcher
from ghost_server.hub import hub


@pytest.fixture
def house(tmp_path, monkeypatch):
    store.init(tmp_path / "d.db")
    for i, (name, kind) in enumerate((("Alex Mobile", "phone"), ("Wall", "tablet"), ("Study PC", "desktop"), ("Mia phone", "phone"))):
        store.x("INSERT INTO devices (id, name, kind, key_hash, created_at, last_seen) VALUES (?,?,?,?,1,1)", (f"d{i}", name, kind, f"k{i}"))
    conns = [SimpleNamespace(device_id=f"d{i}", name=n, kind=k, info={}, capabilities=[]) for i, (n, k) in
             enumerate((("Alex Mobile", "phone"), ("Wall", "tablet"), ("Study PC", "desktop")))] + [
             SimpleNamespace(device_id="ha", name="Home Assistant", kind="homeassistant", info={"rooms": ["Kitchen"]}, capabilities=[])]
    monkeypatch.setattr(hub, "online", lambda: conns)
    cam = cameras.Cam("camera.porch", "Porch", "ha")
    monkeypatch.setattr(door, "door_cameras", lambda: [cam]); monkeypatch.setattr(cameras, "snapshot", lambda c, timeout=12: b"x" * 900)
    monkeypatch.setattr(door, "_bell_state", {"binary_sensor.bell": "off"}); store.put("door_bell_entities", "binary_sensor.bell"); store.put("door_watch", True)
    monkeypatch.setattr(watcher, "WATCHES", {"door:camera.porch": SimpleNamespace(door=True, error="", looks=3, alerts=1, cam=cam)})
    return lambda: {s["name"]: s for s in door.check()["steps"]}


def test_all_ready(house):
    got = house(); assert all(s["ok"] for n, s in got.items() if "face" not in n), got
    assert got["Who is told"]["detail"] == "Alex Mobile, Wall, Study PC"


def test_forgotten_house_quiet_mode_is_pointed_out(house):
    quiet.set_quiet("house", True); assert not house()["Do Not Disturb"]["ok"] and health.check_quiet()
    quiet.set_quiet("house", True, minutes=30); assert not health.check_quiet()
    quiet.set_quiet("house", False); assert house()["Do Not Disturb"]["ok"] and not health.check_quiet()


def test_a_list_naming_no_device_doesnt_cut_everybody_off(house):
    store.put("quiet_me_devices", "0400000000"); assert "Alex Mobile" in house()["Who is told"]["detail"]
    store.put("quiet_me_devices", "Alex Mobile"); assert house()["Who is told"]["detail"] == "Alex Mobile, Wall"


def test_what_is_missing_is_said(house, monkeypatch):
    monkeypatch.setattr(door, "_bell_state", {}); monkeypatch.setattr(watcher, "WATCHES", {})
    monkeypatch.setattr(cameras, "snapshot", lambda c, timeout=12: (_ for _ in ()).throw(OSError("rtsp://u:p@x")))
    got = house(); assert not any(got[n]["ok"] for n in ("Camera", "Doorbell button", "Watching for visitors")) and "rtsp" not in str(got)


def picture():
    import io

    from PIL import Image
    out = io.BytesIO(); Image.new("RGB", (640, 480), (90, 90, 90)).save(out, "JPEG"); return out.getvalue()


def test_somebody_close_is_announced_when_claude_cannot_look(house, monkeypatch):
    from ghost_server import guard
    cam = cameras.Cam("camera.porch", "Porch", "ha"); seen = []
    monkeypatch.setattr(guard.engine, "people", lambda jpeg: seen)
    assert not door.without_claude(cam, picture())["alert"]
    seen.append({"box": [10, 10, 40, 90]}); assert not door.without_claude(cam, picture())["alert"]      # passing on the street
    seen.append({"box": [200, 100, 150, 300]}); got = door.without_claude(cam, picture())
    assert got["alert"] and not got["urgent"] and got["summary"] == "Someone's at the Porch."


def test_the_door_watch_carries_on_without_claude(house, monkeypatch):
    import threading
    from ghost_server import guard
    said = []
    w = watcher.Watch("door:x", cameras.Cam("camera.porch", "Porch", "ha"), 9e12, "", [], "door", door=True, background=[0.0, 200.0, 0.0] * 2304)
    monkeypatch.setattr(cameras, "snapshot", lambda c, timeout=12: picture())
    monkeypatch.setattr(watcher, "changed_fraction", lambda a, b: 1.0)
    monkeypatch.setattr(watcher, "judge", lambda w, j: (_ for _ in ()).throw(RuntimeError("credit balance is too low")))
    monkeypatch.setattr(guard.engine, "people", lambda j: [{"box": [0, 0, 100, 400]}])
    monkeypatch.setattr(watcher, "alert", lambda w, text, jpeg, urgent=False: (said.append(text), w.stop.set()))
    t = threading.Thread(target=watcher._run, args=(w, .01), daemon=True); t.start(); t.join(5)
    w.stop.set(); assert said == ["Someone's at the Porch."]
