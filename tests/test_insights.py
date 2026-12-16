"""Camera history, parcels at the door, sounds, the evening summary and automations made by voice."""
import time

import pytest

from ghost_server import automations, daily, frigate, homewatch, store, today
from tests.test_today import NOW, T, env  # noqa: F401 — the Seen today fixture (HA history, Frigate, a doorbell)

PETS_AND_SOUNDS = [
    {"id": "1765000000.5-ab1", "camera": "driveway", "label": "dog", "start_time": T(10, 0)},
    {"id": "1765000000.6-ab2", "camera": "driveway", "label": "dog", "start_time": T(10, 5)},        # same dog: once
    {"id": "1765000000.7-ab3", "camera": "driveway", "label": "smoke_detector", "start_time": T(13, 0)},
]


# ── 1. history ──────────────────────────────────────────────────────────────
def test_history_has_everyone_the_cameras_saw(env, monkeypatch):  # noqa: F811 — pytest fixture
    from tests import test_today
    monkeypatch.setattr(test_today, "FRIGATE", test_today.FRIGATE + PETS_AND_SOUNDS)
    store.add_event("", "parcel", {"text": "A parcel was left at the Door bell at 11:10 am.", "picture": ""})
    out = today.history(1, "everything")
    lines = out.splitlines()
    assert lines == sorted(lines, key=lambda l: time.mktime(time.strptime(l.split(" — ")[0] + " 2026", "%a %d %b %I:%M %p %Y")))
    assert "Someone the cameras didn't know at the Driveway" in out          # strangers are in history…
    assert out.count("A dog at the Driveway") == 1
    assert "Smoke alarm sound heard at the Driveway" in out
    assert "A parcel was left" in out
    assert "Someone the cameras didn't know" not in " ".join(i["text"] for i in today.gather(NOW))   # …not in Seen today


def test_history_can_be_narrowed(env, monkeypatch):  # noqa: F811
    from tests import test_today
    monkeypatch.setattr(test_today, "FRIGATE", test_today.FRIGATE + PETS_AND_SOUNDS)
    store.add_event("", "parcel", {"text": "A parcel was left at the Door bell at 11:10 am."})
    assert today.history(1, "parcels").count("\n") == 0 and "parcel" in today.history(1, "parcels")
    assert "dog" in today.history(1, "pets") and "Hayley" not in today.history(1, "pets")
    assert "Hayley got home" in today.history(1, "family") and "dog" not in today.history(1, "family")
    assert today.history(3, "pets").count("dog") == 1
    assert today.history(99, "everything")                              # capped at a week, not an error


def test_history_topics_keep_to_their_subject(env, monkeypatch):  # noqa: F811
    from tests import test_today
    monkeypatch.setattr(test_today, "FRIGATE", test_today.FRIGATE + PETS_AND_SOUNDS)
    store.add_event("", "guard_vehicle", {"text": "A car pulled into the driveway while Guard was on"})
    cars, people = today.history(1, "cars"), today.history(1, "people")
    assert "Guard was on" in cars and "XYZ987" in cars and "dog" not in cars
    assert "dog" not in people and "Smoke alarm" not in people and "XYZ987" not in people
    assert "Someone the cameras didn't know" in people and "Hayley" in people
    assert "Hayley at the Driveway" in today.history(1, "family")            # a family face counts as family


def test_the_history_tool(env):  # noqa: F811
    from ghost_server.tools import TOOLS, Ctx, load
    load()
    assert "Hayley got home" in TOOLS["camera_history"].handler({"days": 1, "about": "family"}, Ctx())
    assert TOOLS["camera_history"].handler({"days": "lots"}, Ctx())       # bad input: today, not a crash


# ── 2. parcels and pets ─────────────────────────────────────────────────────
@pytest.fixture
def sent(tmp_path, monkeypatch):
    store.init(tmp_path / "h.db")
    store.put(frigate.MAP, {"door_bell": "Door Bell", "driveway": "Driveway"})
    out = []
    monkeypatch.setattr(homewatch, "_send", lambda msg, everyone=False: out.append(dict(msg, _everyone=everyone)) or 1)
    homewatch._state.update(parcel_at={}, parcel_there=set(), sound_at={}, sound_after=0.0, checking=set())
    return out


def test_parcels_are_looked_for_at_door_cameras_only(sent):
    assert homewatch.parcel_cameras() == ["Door Bell"]
    store.put("parcel_cameras", "Driveway")
    assert homewatch.parcel_cameras() == ["Driveway"]


def test_a_parcel_left_at_the_door(sent, monkeypatch):
    import ghost_server.watcher as watcher
    monkeypatch.setattr(homewatch, "_frame", lambda fcam: b"\xff\xd8jpeg")
    monkeypatch.setattr(homewatch, "_looks_like_parcel", lambda jpeg: True)
    monkeypatch.setattr(watcher, "save_picture", lambda cam, jpeg, device_id="", prefix="": f"/files/{prefix}1")
    assert homewatch.check_parcel("Door Bell", "door_bell", now=1000) is True
    assert sent[0]["picture"] == "/files/parcel1" and sent[0]["camera"] == "Door Bell" and "parcel" in sent[0]["text"]
    assert sent[0]["_everyone"] is False                                       # the owner's phone
    assert store.recent_events(5, "parcel")
    assert homewatch.check_parcel("Door Bell", "door_bell", now=1000 + 60) is False     # not again straight away
    assert len(sent) == 1


def test_the_same_parcel_isnt_reported_again_when_someone_else_walks_past(sent, monkeypatch):
    import ghost_server.watcher as watcher
    seen = {"parcel": True}
    monkeypatch.setattr(homewatch, "_frame", lambda fcam: b"\xff\xd8jpeg")
    monkeypatch.setattr(homewatch, "_looks_like_parcel", lambda jpeg: seen["parcel"])
    monkeypatch.setattr(watcher, "save_picture", lambda cam, jpeg, device_id="", prefix="": "/files/p")
    assert homewatch.check_parcel("Door Bell", "door_bell", now=1000)
    assert not homewatch.check_parcel("Door Bell", "door_bell", now=1000 + 5 * homewatch.PARCEL_GAP)  # still sitting there
    seen["parcel"] = False
    assert not homewatch.check_parcel("Door Bell", "door_bell", now=1000 + 6 * homewatch.PARCEL_GAP)  # collected
    seen["parcel"] = True
    assert homewatch.check_parcel("Door Bell", "door_bell", now=1000 + 7 * homewatch.PARCEL_GAP)      # a new one
    assert len(sent) == 2


def test_no_parcel_no_message(sent, monkeypatch):
    monkeypatch.setattr(homewatch, "_frame", lambda fcam: b"\xff\xd8jpeg")
    monkeypatch.setattr(homewatch, "_looks_like_parcel", lambda jpeg: False)
    assert homewatch.check_parcel("Door Bell", "door_bell") is False
    monkeypatch.setattr(homewatch, "_looks_like_parcel", lambda jpeg: (_ for _ in ()).throw(RuntimeError("no model")))
    assert homewatch.check_parcel("Door Bell", "door_bell") is False and sent == []


def test_only_a_person_leaving_a_door_camera_starts_a_check(sent, monkeypatch):
    started = []
    monkeypatch.setattr(homewatch.threading, "Thread", lambda target, args, **k: type("T", (), {"start": lambda s: started.append(args)})())
    homewatch.on_frigate({"type": "update", "after": {"label": "person", "camera": "door_bell"}}, "Door Bell")
    homewatch.on_frigate({"type": "end", "after": {"label": "dog", "camera": "door_bell"}}, "Door Bell")
    homewatch.on_frigate({"type": "end", "after": {"label": "person", "camera": "driveway"}}, "Driveway")
    assert started == []
    homewatch.on_frigate({"type": "end", "after": {"label": "person", "camera": "door_bell"}}, "Door Bell")
    homewatch.on_frigate({"type": "end", "after": {"label": "person", "camera": "door_bell"}}, "Door Bell")  # already checking
    assert started == [("Door Bell", "door_bell")]
    store.put("parcel_watch", "off")
    homewatch._state["checking"].clear()
    homewatch.on_frigate({"type": "end", "after": {"label": "person", "camera": "door_bell"}}, "Door Bell")
    assert len(started) == 1


def test_frigate_tracks_pets_and_listens(tmp_path):
    store.init(tmp_path / "f.db")
    cams = [type("C", (), {"name": "Door Bell", "id": "c1"})(), type("C", (), {"name": "Driveway", "id": "c2"})()]
    from ghost_server import camera_rtc
    orig = camera_rtc.source
    camera_rtc.source = lambda cam, which=None: "rtsp://u:p@10.0.0.1/s"
    try:
        store.put(frigate.NO_AUDIO, "Driveway")
        cfg = frigate.managed(cams)["config"]
    finally:
        camera_rtc.source = orig
    assert {"dog", "cat"} <= set(cfg["objects"]["track"]) and "person" in cfg["objects"]["track"]
    door, drive = cfg["cameras"]["door_bell"], cfg["cameras"]["driveway"]
    assert door["audio"] == {"enabled": True, "listen": homewatch.LISTEN}
    assert door["ffmpeg"]["inputs"][0]["roles"] == ["detect", "audio"]
    assert drive["audio"] == {"enabled": False} and drive["ffmpeg"]["inputs"][0]["roles"] == ["detect"]


# ── 3. sounds ───────────────────────────────────────────────────────────────
def test_a_smoke_alarm_sound_goes_to_every_phone_once(sent):
    names = {"door_bell": "Door Bell"}
    evs = [{"label": "smoke_detector", "camera": "door_bell", "start_time": 100},
           {"label": "smoke_detector", "camera": "door_bell", "start_time": 160},            # same alarm still going
           {"label": "bark", "camera": "door_bell", "start_time": 170},                     # not one we report
           {"label": "glass", "camera": "nowhere", "start_time": 180}]                      # not a Ghost camera
    found = homewatch.sound_events(evs, names, 200)
    assert found == [("smoke_detector", "Door Bell", "a smoke alarm")]
    homewatch.report_sound(*found[0])
    assert sent[0]["safety"] is True and sent[0]["_everyone"] is True
    assert homewatch.sound_events(evs, names, 300) == []                                 # replayed: nothing new
    later = [{"label": "smoke_detector", "camera": "door_bell", "start_time": 100 + homewatch.SOUND_GAP + 1}]
    assert len(homewatch.sound_events(later, names, 2000)) == 1


def test_glass_breaking_goes_to_the_owner(sent):
    homewatch.report_sound("glass", "Door Bell", "glass breaking")
    assert sent[0]["_everyone"] is False and sent[0]["urgent"] is True and sent[0]["camera"] == "Door Bell"
    assert "Glass breaking" in sent[0]["text"]


# ── 4. automations ──────────────────────────────────────────────────────────
STATES = [
    {"entity_id": "light.porch", "state": "off", "attributes": {"friendly_name": "Porch light"}},
    {"entity_id": "fan.bedroom", "state": "off", "attributes": {"friendly_name": "Bedroom fan"}},
    {"entity_id": "scene.movie_night", "state": "", "attributes": {"friendly_name": "Movie night"}},
    {"entity_id": "lock.front_door", "state": "locked", "attributes": {"friendly_name": "Front door lock"}},
    {"entity_id": "alarm_control_panel.house", "state": "disarmed", "attributes": {"friendly_name": "House alarm"}},
    {"entity_id": "person.adam", "state": "home", "attributes": {"friendly_name": "Adam"}},
    {"entity_id": "binary_sensor.front_door", "state": "off", "attributes": {"friendly_name": "Front door sensor"}},
    {"entity_id": "automation.x", "state": "on", "attributes": {"id": "ghost_porch_ab12cd", "friendly_name": "Ghost: Porch"}},
    {"entity_id": "automation.y", "state": "on", "attributes": {"id": "1700000", "friendly_name": "Garden lights"}},
]


def test_home_after_dark_porch_light():
    cfg, plan, names = automations.build(STATES, {"type": "arrive", "person": "Adam"},
                                         [{"action": "turn_on", "device": "porch light", "brightness": 80}],
                                         only_if=["after_dark"])
    assert cfg["triggers"] == [{"trigger": "state", "entity_id": "person.adam", "to": "home"}]
    assert cfg["conditions"] == [{"condition": "state", "entity_id": "sun.sun", "state": "below_horizon"}]
    assert cfg["actions"] == [{"action": "light.turn_on", "target": {"entity_id": "light.porch"}, "data": {"brightness_pct": 80}}]
    assert plan == "When Adam gets home, if it's dark: turn on Porch light at 80%."
    assert names == ["person.adam", "light.porch"]


def test_sunset_with_a_turn_off_later_and_weekdays():
    cfg, plan, _ = automations.build(STATES, {"type": "sunset", "offset_minutes": -30},
                                     [{"action": "turn_on", "device": "porch light"}],
                                     days=["Monday", "fri"], off_after_minutes=240)
    assert cfg["triggers"][0] == {"trigger": "sun", "event": "sunset", "offset": "-00:30:00"}
    assert cfg["conditions"] == [{"condition": "time", "weekday": ["mon", "fri"]}]
    assert cfg["actions"][-2:] == [{"delay": {"minutes": 240}}, {"action": "homeassistant.turn_off", "target": {"entity_id": ["light.porch"]}}]
    assert cfg["mode"] == "restart" and "30 minutes before sunset" in plan and "after 240 minutes" in plan


def test_time_scene_and_door_sensor_triggers():
    cfg, plan, _ = automations.build(STATES, {"type": "time", "at": "7:05"}, [{"action": "scene", "device": "movie night"}],
                                     between="18:00-23:00")
    assert cfg["triggers"][0] == {"trigger": "time", "at": "07:05:00"}
    assert cfg["actions"] == [{"action": "scene.turn_on", "target": {"entity_id": "scene.movie_night"}}]
    assert cfg["conditions"] == [{"condition": "time", "after": "18:00:00", "before": "23:00:00"}]
    cfg, _, _ = automations.build(STATES, {"type": "device_on", "device": "front door sensor"},
                                  [{"action": "turn_on", "device": "porch light"}])
    assert cfg["triggers"][0] == {"trigger": "state", "entity_id": "binary_sensor.front_door", "to": "on"}
    cfg, _, _ = automations.build(STATES, {"type": "everyone_leaves"}, [{"action": "turn_off", "device": "bedroom fan"}])
    assert cfg["triggers"][0]["entity_id"] == "zone.home" and cfg["actions"][0]["action"] == "homeassistant.turn_off"


@pytest.mark.parametrize("when,steps", [
    ({"type": "time", "at": "7:05"}, [{"action": "turn_off", "device": "front door lock"}]),          # locks never
    ({"type": "time", "at": "7:05"}, [{"action": "turn_off", "device": "house alarm"}]),              # nor the alarm
    ({"type": "time", "at": "25:00"}, [{"action": "turn_on", "device": "porch light"}]),
    ({"type": "whenever"}, [{"action": "turn_on", "device": "porch light"}]),
    ({"type": "time", "at": "07:00"}, [{"action": "unlock", "device": "porch light"}]),
    ({"type": "time", "at": "07:00"}, []),
    ({"type": "sunset", "offset_minutes": 600}, [{"action": "turn_on", "device": "porch light"}]),
])
def test_what_automations_refuse(when, steps):
    with pytest.raises(automations.Problem):
        automations.build(STATES, when, steps)


def test_the_tool_asks_first_then_saves(tmp_path, monkeypatch):
    from ghost_server.tools import TOOLS, Ctx, load, home
    load()
    store.init(tmp_path / "a.db")
    monkeypatch.setattr(home, "_states", lambda: STATES)
    saved = []
    monkeypatch.setattr(automations, "save", lambda name, cfg, req: saved.append((name, cfg, req)) or "ghost_x")
    args = {"name": "Porch light when I get home", "request": "when I get home after dark turn on the porch light",
            "when": {"type": "arrive", "person": "Adam"}, "only_if": ["after_dark"],
            "steps": [{"action": "turn_on", "device": "porch light"}]}
    first = TOOLS["make_automation"].handler(args, Ctx(device_id=""))
    assert first.startswith("Plan: When Adam gets home, if it's dark") and saved == []
    done = TOOLS["make_automation"].handler({**args, "confirm": True}, Ctx(device_id=""))
    assert done.startswith("Done") and saved[0][0] == "Porch light when I get home"
    bad = TOOLS["make_automation"].handler({**args, "steps": [{"action": "turn_off", "device": "front door lock"}], "confirm": True}, Ctx())
    assert bad.startswith("Can't make that automation") and len(saved) == 1


def test_listing_and_removing_only_ghosts_own(tmp_path, monkeypatch):
    from ghost_server.tools import TOOLS, Ctx, load, home
    load()
    with pytest.raises(automations.Problem):
        automations.remove("1700000")                                     # one made in Home Assistant itself
    store.init(tmp_path / "b.db")
    monkeypatch.setattr(home, "_states", lambda: STATES)
    gone = []
    monkeypatch.setattr(automations, "remove", lambda aid: gone.append(aid))
    assert TOOLS["automations"].handler({"action": "list"}, Ctx()) == "Automations Ghost made: Porch"
    assert TOOLS["automations"].handler({"action": "remove", "name": "garden"}, Ctx()).startswith("No automation")
    assert TOOLS["automations"].handler({"action": "remove", "name": "porch"}, Ctx()).startswith("Removed")
    assert gone == ["ghost_porch_ab12cd"]


def test_save_sends_a_named_automation(monkeypatch):
    from ghost_server.tools import home
    calls = []
    monkeypatch.setattr(home, "_req", lambda method, path, **kw: calls.append((method, path, kw["json"])) or type("R", (), {"status_code": 200})())
    aid = automations.save("Porch light", {"triggers": [], "conditions": [], "actions": [], "mode": "single"}, "when I get home")
    method, path, body = calls[0]
    assert method == "POST" and path == f"/api/config/automation/config/{aid}" and aid.startswith("ghost_porch_light_")
    assert body["alias"] == "Ghost: Porch light" and body["description"] == "Made by Ghost from: when I get home"


# ── 5. the evening summary ──────────────────────────────────────────────────
def test_the_summary_goes_once_in_the_evening(tmp_path):
    store.init(tmp_path / "d.db")
    at = lambda h, m: time.mktime((2026, 12, 8, h, m, 0, 0, 0, -1))   # noqa: E731
    assert not daily.due(at(20, 29)) and daily.due(at(20, 30)) and daily.due(at(23, 0))
    assert not daily.due(at(23, 31))                                    # missed by hours: skip, not at 3 am
    store.put(daily.SENT, "2026-12-08")
    assert not daily.due(at(21, 0))
    store.put(daily.SENT, "")
    store.put(daily.TIME, "07:15")
    assert daily.due(at(7, 20)) and not daily.due(at(20, 30))
    store.put(daily.ON, "off")
    assert not daily.due(at(7, 20))


def test_the_summary_reads_well(tmp_path):
    store.init(tmp_path / "e.db")
    from ghost_server import alarm
    states = [{"entity_id": "person.adam", "state": "home", "attributes": {"friendly_name": "Adam"}},
              {"entity_id": "person.hayley", "state": "not_home", "attributes": {"friendly_name": "Hayley"}},
              {"entity_id": "alarm_control_panel.master_bedroom_security_panel", "state": "disarmed", "attributes": {"friendly_name": "Security Panel"}},
              {"entity_id": "sensor.master_sensor_battery", "state": "12", "attributes": {"device_class": "battery", "unit_of_measurement": "%", "friendly_name": "Master Sensor Battery"}},
              {"entity_id": "binary_sensor.zoey_smoke", "state": "unavailable", "attributes": {"device_class": "smoke", "friendly_name": "Zoey Smoke"}}]
    store.put(alarm.QUIET, {"binary_sensor.zoey_smoke": {"since": 0, "warned": True}})
    items = [{"at": T(11, 10), "kind": "parcel", "icon": "📦", "text": "A parcel was left at the Door Bell at 11:10 am."}]
    text = daily.compose(states, items)
    assert "a parcel was left" in text.lower()
    assert "Now: alarm off, 1 of 2 home." in text
    assert "1 battery low: Master Sensor 12%." in text
    assert "Still not reporting: Zoey Smoke." in text


def test_the_summary_waits_for_a_phone(tmp_path, monkeypatch):
    store.init(tmp_path / "g.db")
    from ghost_server import alarm, security
    monkeypatch.setattr(alarm, "_ha_states", lambda: [])
    monkeypatch.setattr(today, "gather", lambda now=None: [])
    monkeypatch.setattr(security, "notify", lambda *a, **k: 0)
    daily.send(NOW)
    assert not store.get(daily.SENT)                                      # no phone on: try again
    monkeypatch.setattr(security, "notify", lambda *a, **k: 1)
    daily.send(NOW)
    assert store.get(daily.SENT) == "2026-12-08"
