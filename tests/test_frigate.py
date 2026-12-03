"""Guard mode with Frigate: its detections, faces and number plates; Ghost decides what's news."""
import json
import threading

import pytest
import yaml

from ghost_server import cameras, frigate, guard, store
from tests.test_guard import FakeEngine, vec

DRIVE = cameras.Cam("driveway", "Driveway", "ha", "camera.driveway")
FRONT = cameras.Cam("rtsp:front", "Front door", "rtsp", "rtsp://u:p@10.0.0.9/main")


@pytest.fixture
def env(tmp_path, monkeypatch):
    store.init(tmp_path / "f.db")
    fake = FakeEngine()
    monkeypatch.setattr(guard, "engine", fake)
    said = []
    monkeypatch.setattr(guard, "_announce", lambda text, quiet=False, extra=None: said.append((text, extra or {})))
    monkeypatch.setattr(guard, "_ha_notify", lambda title, text: None)
    monkeypatch.setattr(guard, "describe", lambda jpeg, prompt=guard.PERSON_PROMPT:
                        "a white ute" if prompt == guard.VEHICLE_PROMPT else "a person in a dark hoodie")
    monkeypatch.setattr(guard.watcher, "save_picture", lambda *a, **k: "/files/x")
    monkeypatch.setattr(guard.cameras, "issue", lambda cams: "tok")
    monkeypatch.setattr(guard.cameras, "all_cameras", lambda: [DRIVE, FRONT])
    monkeypatch.setattr(guard, "_devices", lambda: [])
    monkeypatch.setattr(frigate, "snapshot", lambda eid, crop=False: b"crop" if crop else b"frame")
    monkeypatch.setattr(frigate, "zones", lambda cam: [])
    fake.frames = {b"crop": [(vec(0.0), b"")]}
    guard._cams_cache.update(at=0.0, list=[])
    for x in (guard.tracks, guard.vehicles):
        x.clear()
    guard._family_looks.clear()
    guard._fg.clear()
    guard._status.update(on=True, auto=False, reason="manual", cameras=["Driveway", "Front door"])
    store.put(frigate.MAP, {"driveway": "Driveway", "front_door": "Front door"})
    yield fake, said
    guard._status.update(on=False)


def ev(eid, label, box, t, typ="update", **after):
    return {"type": typ, "after": {"id": eid, "camera": "driveway", "label": label, "box": box,
                                   "start_time": 1000.0, "false_positive": False, **after}}


def feed(*events):
    for e, now in events:
        guard.on_frigate(e, "Driveway", now, background=False)


# ── cars ────────────────────────────────────────────────────────────────────
def test_a_parked_car_frigate_starts_tracking_is_not_arriving(env):
    _, said = env
    guard.save_settings({"vehicles": True})
    box = [100, 300, 400, 460]
    feed((ev("1000.0-aaa", "car", box, 1000, "new"), 1000),
         (ev("1000.0-aaa", "car", [102, 301, 401, 462], 1001, stationary=True), 1001),
         (ev("1000.0-aaa", "car", box, 1030, stationary=True), 1030))
    assert said == []


def test_a_car_that_drives_in_and_parks_is_reported_with_its_plate(env):
    _, said = env
    guard.save_settings({"vehicles": True})
    feed((ev("1000.0-bbb", "car", [600, 300, 900, 460], 1000, "new"), 1000),
         (ev("1000.0-bbb", "car", [350, 300, 650, 460], 1003), 1003),
         (ev("1000.0-bbb", "car", [100, 300, 400, 460], 1006, stationary=True,
             recognized_license_plate="XYZ987"), 1006))
    assert len(said) == 1 and "pulled up at the Driveway" in said[0][0] and "XYZ987" in said[0][0]
    feed((ev("1000.0-bbb", "car", [100, 300, 400, 460], 1200, stationary=True), 1200))
    assert len(said) == 1                                  # once


def test_a_family_car_frigate_knows_by_its_plate_is_not_a_visitor(env):
    _, said = env
    guard.save_settings({"vehicles": True})
    feed((ev("1000.0-ccc", "car", [600, 300, 900, 460], 1000, "new"), 1000),
         (ev("1000.0-ccc", "car", [100, 300, 400, 460], 1006, stationary=True, sub_label=["Hayley's car", 0.95]), 1006))
    assert said == []


# ── people ──────────────────────────────────────────────────────────────────
def test_a_stranger_is_reported_after_face_recognition_had_its_chance(env):
    _, said = env
    feed((ev("1000.0-p1", "person", [500, 200, 560, 330], 1000, "new"), 1000),
         (ev("1000.0-p1", "person", [430, 210, 495, 350], 1001), 1001))
    assert said == []                                      # still within the face wait
    guard.frigate_tick(1003.5, background=False)
    assert len(said) == 1 and "don't recognise" in said[0][0] and said[0][1]["camera"] == "Driveway"


def test_someone_frigate_recognises_by_face_is_family(env):
    fake, said = env
    feed((ev("1000.0-p2", "person", [500, 200, 560, 330], 1000, "new"), 1000),
         (ev("1000.0-p2", "person", [430, 210, 495, 350], 1001, sub_label=["Adam", 0.93]), 1001))
    guard.frigate_tick(1010, background=False)
    assert said == [] and guard._family_looks                # and today's clothes are remembered
    feed((ev("1000.0-p3", "person", [500, 200, 560, 330], 2000, "new"), 2000),   # later, facing away
         (ev("1000.0-p3", "person", [430, 210, 495, 350], 2001), 2001))
    guard.frigate_tick(2005, background=False)
    assert said == []


def test_something_person_shaped_that_never_moves_is_not_reported(env):
    _, said = env
    feed(*[(ev("1000.0-p4", "person", [500, 200, 560, 330], t), t) for t in (1000, 1005, 1030, 1100)])
    assert said == []


def test_with_zones_drawn_only_things_inside_them_count(env, monkeypatch):
    _, said = env
    monkeypatch.setattr(frigate, "zones", lambda cam: ["driveway"])
    feed((ev("1000.0-p5", "person", [500, 200, 560, 330], 1000, "new"), 1000),
         (ev("1000.0-p5", "person", [430, 210, 495, 350], 1001), 1001))
    guard.frigate_tick(1005, background=False)
    assert said == []                                      # walking past on the footpath
    feed((ev("1000.0-p5", "person", [400, 220, 470, 380], 1006, entered_zones=["driveway"]), 1006))
    assert len(said) == 1


def test_false_positives_and_cameras_guard_isnt_watching_are_ignored(env):
    _, said = env
    guard.on_frigate(ev("1000.0-x", "person", [1, 1, 50, 100], 1000, false_positive=True), "Driveway", 1000, False)
    guard.on_frigate(ev("1000.0-y", "person", [1, 1, 50, 100], 1000), "Garage", 1000, False)
    assert guard._fg == {}


# ── Frigate's camera setup ──────────────────────────────────────────────────
def test_camera_setup_keeps_adams_zones_and_uses_the_direct_streams(env, monkeypatch):
    store.put("camera_direct_streams", "Driveway = rtsp://u:p@10.0.0.5/sub")
    store.put("camera_main_streams", "Driveway = rtsp://u:p@10.0.0.5/main")
    frigate.save_plates("Adam's car = abc 123")
    old = yaml.safe_dump({"cameras": {"driveway": {"zones": {"drive": {"coordinates": "0,0,1,1"}}},
                                      "old_one": {"ffmpeg": {}}},
                          "auth": {"enabled": True}})
    store.put(frigate.MAP, {"old_one": "Old camera"})
    text, names = frigate.build(old, [DRIVE, FRONT, cameras.Cam("camera.x", "Doorbell", "ha")])
    cfg = yaml.safe_load(text)
    assert names == {"driveway": "Driveway", "front_door": "Front door"}           # the Doorbell has no stream
    assert cfg["cameras"]["driveway"]["ffmpeg"]["inputs"][0]["path"] == "rtsp://u:p@10.0.0.5/main"
    assert cfg["cameras"]["driveway"]["zones"] == {"drive": {"coordinates": "0,0,1,1"}}  # kept
    assert "old_one" not in cfg["cameras"] and cfg["auth"] == {"enabled": True}
    assert cfg["lpr"]["known_plates"] == {"Adam's car": ["ABC123"]}
    assert cfg["face_recognition"]["enabled"] and cfg["detectors"]["onnx"]["type"] == "onnx"


def test_plates_must_be_name_equals_plate(env):
    with pytest.raises(ValueError):
        frigate.save_plates("just a plate")
    frigate.save_plates("Hayley's car = XYZ-987\n")
    assert frigate.plates() == {"Hayley's car": ["XYZ-987"]}


def test_only_a_plain_local_address_is_used(env):
    store.put(frigate.URL, "http://user:pw@10.0.0.2:5000")
    assert frigate.base_url() == frigate.DEFAULT_URL
    store.put(frigate.URL, "http://127.0.0.1:5000/")
    assert frigate.base_url() == "http://127.0.0.1:5000"


# ── standing down and taking over ───────────────────────────────────────────
def test_guard_stands_down_while_frigate_is_healthy_and_takes_over_when_it_stops(env, monkeypatch):
    store.put(frigate.ENABLED, True)
    frigate._state.update(connected=True, last=__import__("time").time())
    assert frigate.covers(DRIVE) and not frigate.covers(cameras.Cam("x", "Garage", "ha"))
    frigate._state.update(last=0)                          # silent for too long
    assert not frigate.covers(DRIVE)
    frigate._state.update(connected=False)


def test_websocket_messages_reach_guard(env, monkeypatch):
    got = []
    monkeypatch.setattr(frigate, "_handlers", [lambda e, cam: got.append((e["after"]["id"], cam))])
    frigate.handle({"topic": "stats", "payload": "{}"})
    frigate.handle({"topic": "events", "payload": json.dumps(ev("1.0-a", "person", [0, 0, 1, 1], 0))})
    frigate.handle({"topic": "events", "payload": json.dumps({**ev("1.0-b", "person", [0, 0, 1, 1], 0),
                                                              "after": {"id": "1.0-b", "camera": "unknown"}})})
    assert got == [("1.0-a", "Driveway")]


def test_frigate_gets_the_camera_password_plain_and_only_the_gpu_detector(env):
    store.put("camera_direct_streams", "Driveway = rtsp://admin:pa%21ss%40w0rd@10.0.0.5/sub")
    old = yaml.safe_dump({"detectors": {"ov": {"type": "openvino"}}, "model": {"path": "/x"}})
    cfg = yaml.safe_load(frigate.build(old, [DRIVE])[0])
    assert cfg["cameras"]["driveway"]["ffmpeg"]["inputs"][0]["path"] == "rtsp://admin:pa!ss@w0rd@10.0.0.5/sub"
    assert cfg["detectors"] == {"onnx": {"type": "onnx"}} and cfg["model"]["path"] == frigate.MODEL_PATH
    assert frigate.for_frigate("rtsp://10.0.0.5/live") == "rtsp://10.0.0.5/live"


def test_a_camera_left_out_never_reaches_frigate_and_guard_keeps_watching_it(env):
    store.put("camera_direct_streams", "Driveway = rtsp://u:p@10.0.0.5/sub\nZoey Camera = rtsp://u:p@10.0.0.6/sub")
    zoey = cameras.Cam("camera.zoey", "Zoey Camera", "ha")
    store.put(frigate.MAP, {"driveway": "Driveway", "zoey_camera": "Zoey Camera"})
    old = yaml.safe_dump({"cameras": {"zoey_camera": {"ffmpeg": {}}, "driveway": {}}})
    frigate.save_excluded("zoey camera")
    text, names = frigate.build(old, [DRIVE, zoey])
    assert "zoey_camera" not in yaml.safe_load(text)["cameras"] and names == {"driveway": "Driveway"}
    store.put(frigate.MAP, names)
    store.put(frigate.ENABLED, True)
    frigate._state.update(connected=True, last=__import__("time").time())
    assert frigate.covers(DRIVE) and not frigate.covers(zoey)
    frigate._state.update(connected=False, last=0)
