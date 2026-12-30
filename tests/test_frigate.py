"""Guard mode with Frigate: its detections, faces and number plates; Ghost decides what's news."""
import json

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
         (ev("1000.0-ccc", "car", [100, 300, 400, 460], 1006, stationary=True, sub_label=["Jane's car", 0.95]), 1006))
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
         (ev("1000.0-p2", "person", [430, 210, 495, 350], 1001, sub_label=["Alex", 0.93]), 1001))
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
def test_camera_setup_keeps_the_owners_zones_and_uses_the_direct_streams(env, monkeypatch):
    store.put("camera_direct_streams", "Driveway = rtsp://u:p@10.0.0.5/sub")
    store.put("camera_main_streams", "Driveway = rtsp://u:p@10.0.0.5/main")
    frigate.save_plates("Alex's car = abc 123")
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
    assert cfg["lpr"]["known_plates"] == {"Alex's car": ["ABC123"]}
    assert cfg["face_recognition"]["enabled"] and cfg["detectors"]["onnx"]["type"] == "onnx"


def test_plates_must_be_name_equals_plate(env):
    with pytest.raises(ValueError):
        frigate.save_plates("just a plate")
    frigate.save_plates("Jane's car = XYZ-987\n")
    assert frigate.plates() == {"Jane's car": ["XYZ-987"]}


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
    store.put("camera_direct_streams", "Driveway = rtsp://u:p@10.0.0.5/sub\nMia Camera = rtsp://u:p@10.0.0.6/sub")
    mia = cameras.Cam("camera.mia", "Mia Camera", "ha")
    store.put(frigate.MAP, {"driveway": "Driveway", "mia_camera": "Mia Camera"})
    old = yaml.safe_dump({"cameras": {"mia_camera": {"ffmpeg": {}}, "driveway": {}}})
    frigate.save_excluded("mia camera")
    text, names = frigate.build(old, [DRIVE, mia])
    assert "mia_camera" not in yaml.safe_load(text)["cameras"] and names == {"driveway": "Driveway"}
    store.put(frigate.MAP, names)
    store.put(frigate.ENABLED, True)
    frigate._state.update(connected=True, last=__import__("time").time())
    assert frigate.covers(DRIVE) and not frigate.covers(mia)
    frigate._state.update(connected=False, last=0)


# ── cars that were already there ────────────────────────────────────────────
MINE, OURS = [100, 300, 400, 460], [420, 300, 720, 460]


def drive(eid, boxes, start, **last):
    return [(ev(eid, "car", b, start + i, "new" if not i else "update", **(last if i == len(boxes) - 1 else {})), start + i) for i, b in enumerate(boxes)]


def settle(eid, box, start):
    feed((ev(eid, "car", box, start, "new"), start)); guard.frigate_tick(start + 40, background=False)


def test_parked_cars_are_never_arriving_however_their_outline_wobbles(env):
    from ghost_server import parking
    _, said = env; guard.save_settings({"vehicles": True})
    settle("1000.0-m1", MINE, 1000); settle("1000.0-o1", OURS, 1000)
    # headlights: half a car, both as one, then itself again; and the tracker swapping the two
    feed(*drive("1000.0-m1", [[100, 300, 180, 460], [100, 300, 720, 460], [330, 300, 400, 460], MINE], 1100, stationary=True))
    guard.frigate_tick(1200, background=False)
    feed(*drive("1000.0-m2", [MINE, [250, 300, 560, 460], OURS], 1300, stationary=True)); guard.frigate_tick(1400, background=False)
    assert said == [] and parking.at("Driveway", [400, 0, 1, 1]) is None


def test_passing_traffic_and_a_tracker_hopping_on_to_a_parked_car_are_not_arrivals(env):
    _, said = env; guard.save_settings({"vehicles": True}); settle("1000.0-m1", MINE, 1000)
    feed(*drive("1000.0-t1", [[900, 50, 1100, 150], [700, 50, 900, 150], [450, 50, 650, 150], [200, 50, 400, 150]], 1100))
    feed((ev("1000.0-t1", "car", [10, 50, 200, 150], 1105, "end"), 1105)); guard.frigate_tick(1150, background=False)
    feed(*drive("1000.0-t2", [[900, 50, 1100, 150], [600, 100, 800, 220], MINE], 1160, stationary=True)); guard.frigate_tick(1200, background=False)
    assert said == []


def test_a_visitor_is_still_announced_beside_a_parked_car_and_in_a_place_that_was_left(env):
    _, said = env; guard.save_settings({"vehicles": True}); settle("1000.0-m1", MINE, 1000)
    feed(*drive("1000.0-v1", [[1000, 300, 1300, 460], [700, 300, 1000, 460], OURS], 1100, stationary=True)); assert len(said) == 1
    feed(*drive("1000.0-m1", [[100, 380, 420, 560], [150, 520, 500, 720], [500, 600, 900, 800]], 1200))                          # mine drives off
    feed((ev("1000.0-m1", "car", [900, 600, 1200, 800], 1204, "end"), 1204)); guard.frigate_tick(1206, background=False)
    assert len(said) == 2 and "was parked is leaving the Driveway" in said[1][0] and said[1][1]["urgent"]
    feed(*drive("1000.0-v2", [[900, 600, 1200, 800], [400, 500, 720, 700], MINE], 1300, stationary=True)); assert len(said) == 3


def test_cars_that_came_while_guard_was_off_or_before_a_restart_are_known(env):
    from ghost_server import parking
    _, said = env; guard.save_settings({"vehicles": True})
    guard._status["on"] = False
    feed(*drive("1000.0-m1", [[900, 300, 1200, 460], [500, 300, 800, 460], MINE], 1000, stationary=True)); guard.frigate_tick(1050, background=False)
    feed((ev("1000.0-p9", "person", [1, 1, 50, 100], 1051, "new"), 1051)); assert "1000.0-p9" not in guard._fg
    guard._status["on"] = True
    guard.frigate_tick(1060, background=False); assert said == []
    guard._fg.clear(); parking._spots = None                                     # Ghost Server restarts
    feed(*drive("2000.0-m1", [MINE, [250, 300, 560, 460], [600, 300, 900, 460]], 2000)); guard.frigate_tick(2050, background=False)
    assert parking.at("Driveway", MINE) is None and len(said) == 1 and "leaving" in said[0][0]      # it left; it didn't arrive


def test_a_car_leaving_is_said_once_with_whose_it_is_and_only_on_guard(env):
    _, said = env; guard.save_settings({"vehicles": True}); off = [MINE, [250, 330, 560, 500], [700, 400, 1000, 600]]
    settle("1000.0-m1", MINE, 1000); feed(*drive("1000.0-m1", off, 1100, sub_label=["Jane's car", .9]))
    assert said == []                                                            # not believed for a few seconds
    for t in (1107, 1108, 1200): guard.frigate_tick(t, background=False)
    assert [x[0].split(" Number")[0] for x in said] == ["Jane's car is leaving the Driveway camera. If that isn't one of you, check now."]
    settle("1000.0-m2", MINE, 2000); guard._status["on"] = False
    guard.save_settings({"leaving": False})
    feed(*drive("1000.0-m2", off, 2100)); guard.frigate_tick(2110, background=False); assert len(said) == 1


def test_a_family_car_leaving_off_guard_is_followed_up(env, monkeypatch):
    from ghost_server import carwatch
    _, said = env; guard.save_settings({"vehicles": True}); guard._status["on"] = False; got = []
    monkeypatch.setattr(carwatch, "follow", lambda cam, frame, kind, whose, plate, since, left: got.append((cam.name, kind, since, left)))
    settle("1000.0-m1", MINE, 1000); feed(*drive("1000.0-m1", [MINE, [250, 330, 560, 500], [700, 400, 1000, 600]], 9000))
    guard.frigate_tick(9010, background=False); guard.frigate_tick(9020, background=False)
    assert said == [] and got == [("Driveway", "car", 1040, 9002)]
    guard.save_settings({"cameras": ["Somewhere else"]}); settle("1000.0-m2", MINE, 9500)
    feed(*drive("1000.0-m2", [MINE, [250, 330, 560, 500], [700, 400, 1000, 600]], 9600)); guard.frigate_tick(9610, background=False); assert len(got) == 1


def test_a_flicker_away_and_back_is_not_leaving(env):
    _, said = env; guard.save_settings({"vehicles": True}); settle("1000.0-m1", MINE, 1000)
    feed(*drive("1000.0-m1", [[430, 100, 600, 200], [700, 100, 900, 200], MINE], 1100)); guard.frigate_tick(1110, background=False)
    assert said == []
    feed(*drive("1000.0-m1", [[430, 100, 600, 200], [700, 100, 900, 200]], 1200)); feed((ev("1000.0-m9", "car", MINE, 1203, "new"), 1203))
    guard.frigate_tick(1210, background=False); assert said == []                # the tracker went off with a passing car; mine is still there
