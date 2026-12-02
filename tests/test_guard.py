import math
import os
from pathlib import Path

import pytest

from ghost_server import cameras, guard, store
from ghost_server.tools import Ctx, TOOLS, load

DRIVE = cameras.Cam("driveway", "Driveway", "ha", "camera.driveway")
BACK = cameras.Cam("backyard", "Backyard", "ha", "camera.backyard")


def vec(angle):
    """A unit appearance print; prints with close angles are 'the same person'."""
    v = [0.0] * 8
    v[0], v[1] = math.cos(angle), math.sin(angle)
    return v


class FakeEngine:
    def __init__(self):
        self.frames = {}
        self.cars = {}

    def people(self, jpeg):
        return [{"box": [0, 0, 60, 120], "score": 0.9, "emb": e, "crop": c} for e, c in self.frames.get(jpeg, [])]

    def detect(self, jpeg):
        return {"people": self.people(jpeg),
                "vehicles": [{"box": list(b), "score": 0.8, "kind": "car", "crop": b"car"} for b in self.cars.get(jpeg, [])]}


@pytest.fixture
def env(tmp_path, monkeypatch):
    store.init(tmp_path / "guard.db")
    fake = FakeEngine()
    monkeypatch.setattr(guard, "engine", fake)
    said, notified = [], []
    monkeypatch.setattr(guard, "_announce", lambda text, quiet=False, extra=None: said.append((text, extra or {})))
    monkeypatch.setattr(guard, "_ha_notify", lambda title, text: notified.append(text))
    monkeypatch.setattr(guard, "describe", lambda jpeg, prompt=guard.PERSON_PROMPT:
                        "a white ute" if prompt == guard.VEHICLE_PROMPT else "a person in a dark hoodie")
    monkeypatch.setattr(guard.watcher, "save_picture", lambda *a, **k: "/files/x")
    monkeypatch.setattr(guard.cameras, "issue", lambda cams: "tok")
    monkeypatch.setattr(guard, "_devices", lambda: [])
    monkeypatch.setattr(guard, "family_name", lambda crop: "Adam" if crop == b"adam-face" else "")
    guard.tracks.clear()
    guard.vehicles.clear()
    guard._status.update(on=False, auto=False, reason="")
    return fake, said, notified


def test_stranger_is_reported_once_confirmed_then_followed_to_another_camera(env):
    fake, said, notified = env
    fake.frames = {b"d1": [(vec(0.0), b"")], b"d2": [(vec(0.05), b"")], b"b1": [(vec(0.08), b"")],
                   b"b2": [(vec(0.1), b"")]}
    guard.consider(DRIVE, b"d1", now=1000)
    assert said == []                                    # one frame is not enough
    guard.consider(DRIVE, b"d2", now=1002)
    assert len(said) == 1 and "Driveway" in said[0][0] and "don't recognise" in said[0][0]
    assert said[0][1]["guard"] and notified                # phones away from home hear it too
    guard.consider(DRIVE, b"d2", now=1004)
    assert len(said) == 1                                  # no repeat on the same camera
    guard.consider(BACK, b"b1", now=1030)
    assert len(said) == 2 and "same person is now at the Backyard" in said[1][0] and "Driveway" in said[1][0]
    st = guard.state()
    assert st["people"][0]["route"] == ["Driveway", "Backyard"]


def test_family_face_silences_the_track(env):
    fake, said, _ = env
    fake.frames = {b"f1": [(vec(1.0), b"adam-face")], b"f2": [(vec(1.02), b"")], b"f3": [(vec(1.03), b"")]}
    for i, f in enumerate([b"f1", b"f2", b"f3"]):
        guard.consider(DRIVE, f, now=2000 + i)
    assert said == []
    assert guard.tracks.items[0].family == "Adam"


def test_two_different_people_are_two_tracks(env):
    fake, said, _ = env
    fake.frames = {b"two": [(vec(0.0), b""), (vec(1.5), b"")]}
    guard.consider(DRIVE, b"two", now=3000)
    guard.consider(DRIVE, b"two", now=3002)
    assert len(guard.tracks.items) == 2 and len(said) == 2


def test_old_tracks_are_forgotten(env):
    fake, said, _ = env
    fake.frames = {b"a": [(vec(0.0), b"")]}
    guard.consider(DRIVE, b"a", now=4000)
    guard.consider(DRIVE, b"a", now=4002)
    guard.consider(DRIVE, b"a", now=4000 + guard.TRACK_FORGET + 10)
    assert len(guard.tracks.items) == 1 and guard.tracks.items[0].hits == 1   # a new track, not yet confirmed


def test_everyone_away_rule(env, monkeypatch):
    started, stopped = [], []
    monkeypatch.setattr(guard, "start", lambda by="", auto=False, reason="": started.append((by, auto)) or guard._status.update(on=True, auto=auto, reason=reason))
    monkeypatch.setattr(guard, "stop", lambda by="", announce=True: stopped.append(by) or guard._status.update(on=False, auto=False, reason=""))
    guard._status.update(on=False, auto=False)
    away = [{"entity_id": "person.adam", "state": "not_home"}, {"entity_id": "person.hayley", "state": "Work"}]
    home = [{"entity_id": "person.adam", "state": "home"}, {"entity_id": "person.hayley", "state": "Work"}]
    assert guard.everyone_away(away) is True and guard.everyone_away(home) is False
    assert guard.everyone_away([{"entity_id": "person.x", "state": "unknown"}]) is None
    assert guard.auto_tick(away) == "on" and started == [("Everyone left home", True)]
    assert guard.auto_tick(away) == ""
    assert guard.auto_tick(home) == "off" and stopped
    guard.save_settings({"auto_away": False})
    assert guard.auto_tick(away) == ""


def test_manual_guard_is_not_switched_off_when_someone_comes_home(env, monkeypatch):
    guard._status.update(on=True, auto=False)
    monkeypatch.setattr(guard, "stop", lambda by="": pytest.fail("must not stop a guard someone turned on"))
    assert guard.auto_tick([{"entity_id": "person.adam", "state": "home"}]) == ""
    guard._status.update(on=False)


def test_settings_only_take_known_values(env):
    s = guard.save_settings({"cameras": ["Driveway"], "ha_notify": ["mobile_app_pixel", "persistent_notification"],
                             "evil": 1})
    assert s["cameras"] == ["Driveway"] and s["ha_notify"] == ["mobile_app_pixel"] and "evil" not in s


def test_guard_tool(env, monkeypatch):
    load()
    monkeypatch.setattr(cameras, "all_cameras", lambda: [DRIVE, BACK])
    monkeypatch.setattr(guard, "_watch", lambda cam, stop=None: None)
    ctx = Ctx(device_id="")
    on = TOOLS["guard_mode"].handler({"action": "on"}, ctx)
    assert "Guard mode is on" in on and "Driveway" in on
    assert "since" in TOOLS["guard_mode"].handler({"action": "status"}, ctx)
    assert store.get("guard_on")["by"] == "voice"
    assert TOOLS["guard_mode"].handler({"action": "off"}, ctx) == "Guard mode is off."
    assert store.get("guard_on") is None



# ── night guard ──────────────────────────────────────────────────────────────
def at(hhmm: str) -> float:
    """A timestamp today at this local time."""
    import time as _t
    t = _t.localtime()
    h, m = (int(x) for x in hhmm.split(":"))
    return _t.mktime((t.tm_year, t.tm_mon, t.tm_mday, h, m, 0, 0, 0, -1))


def test_night_hours_run_across_midnight(env):
    s = guard.save_settings({"night": True, "night_start": "23:00", "night_end": "6:00"})
    assert s["night_end"] == "06:00"
    assert guard.in_night(at("23:30"), s) and guard.in_night(at("02:00"), s) and guard.in_night(at("05:59"), s)
    assert not guard.in_night(at("06:00"), s) and not guard.in_night(at("12:00"), s)
    day = guard.save_settings({"night_start": "13:00", "night_end": "15:00"})     # a window inside one day
    assert guard.in_night(at("14:00"), day) and not guard.in_night(at("16:00"), day)


def test_night_times_are_checked(env):
    with pytest.raises(ValueError):
        guard.save_settings({"night_start": "25:00"})
    with pytest.raises(ValueError):
        guard.save_settings({"night_start": "06:00", "night_end": "06:00"})
    assert guard.settings()["night_start"] == "23:00"                              # nothing half-saved


@pytest.fixture
def rules(env, monkeypatch):
    calls = []

    def fake_start(by="", auto=False, reason=""):
        calls.append(("start", reason))
        guard._status.update(on=True, auto=auto, reason=reason)

    def fake_stop(by="", announce=True):
        calls.append(("stop", announce))
        guard._status.update(on=False, auto=False, reason="")

    monkeypatch.setattr(guard, "start", fake_start)
    monkeypatch.setattr(guard, "stop", fake_stop)
    guard.save_settings({"night": True, "night_start": "23:00", "night_end": "06:00"})
    return calls


HOME = [{"entity_id": "person.adam", "state": "home"}]
AWAY = [{"entity_id": "person.adam", "state": "not_home"}]


def test_night_guard_turns_on_and_off_with_the_hours(rules):
    assert guard.auto_tick(HOME, at("22:00")) == ""
    assert guard.auto_tick(HOME, at("23:01")) == "on" and rules == [("start", "night")]
    assert guard.auto_tick(HOME, at("03:00")) == ""
    assert guard.auto_tick(HOME, at("06:01")) == "off"


def test_everyone_leaving_upgrades_the_night_guard_and_coming_home_goes_back(rules):
    guard.auto_tick(HOME, at("23:30"))
    assert guard.auto_tick(AWAY, at("23:40")) == "switch" and guard._status["reason"] == "away"
    assert ("stop", False) in rules                                  # quiet switch, no "Guard mode is off"
    assert guard.auto_tick(HOME, at("01:00")) == "switch" and guard._status["reason"] == "night"


def test_night_guard_never_touches_a_guard_turned_on_by_hand(rules):
    guard._status.update(on=True, auto=False, reason="manual")
    assert guard.auto_tick(HOME, at("06:30")) == "" and guard.auto_tick(HOME, at("23:30")) == ""
    assert guard._status["reason"] == "manual"


def test_night_guard_off_does_nothing_at_night(rules):
    guard.save_settings({"night": False})
    assert guard.auto_tick(HOME, at("02:00")) == ""


def test_night_guard_uses_its_own_cameras(env, monkeypatch):
    lounge = cameras.Cam("lounge", "Lounge", "ha", "camera.lounge")
    monkeypatch.setattr(cameras, "all_cameras", lambda: [DRIVE, BACK, lounge])
    guard.save_settings({"night_cameras": ["Driveway", "backyard"]})
    assert [c.name for c in guard._cams("night")] == ["Driveway", "Backyard"]
    assert len(guard._cams("away")) == 3


def test_a_new_run_does_not_wake_the_old_threads(env, monkeypatch):
    monkeypatch.setattr(cameras, "all_cameras", lambda: [DRIVE])
    seen = []
    monkeypatch.setattr(guard, "_watch", lambda cam, stop=None: seen.append(stop))
    guard.start("test")
    guard.stop("test", announce=False)
    guard.start("test")
    assert seen[0].is_set() and not seen[1].is_set()               # the first run's cameras stay stopped
    guard.stop("test", announce=False)


# ── vehicles ─────────────────────────────────────────────────────────────────
PARKED = (100, 300, 300, 160)


def test_a_car_that_pulls_up_and_stops_is_reported_once(env):
    fake, said, notified = env
    fake.cars = {b"empty": [], b"in1": [(400, 300, 300, 160)], b"in2": [(250, 300, 300, 160)], b"stop": [PARKED]}
    guard.consider(DRIVE, b"empty", now=100)
    guard.consider(DRIVE, b"in1", now=110)           # arriving
    guard.consider(DRIVE, b"in2", now=112)
    guard.consider(DRIVE, b"stop", now=114)          # parked…
    assert said == []
    guard.consider(DRIVE, b"stop", now=119)
    assert said == []                                # 5 s: not settled yet
    guard.consider(DRIVE, b"stop", now=123)          # …and still there VEHICLE_SETTLE seconds later
    assert len(said) == 1 and "pulled up at the Driveway" in said[0][0] and "white ute" in said[0][0]
    assert said[0][1]["guard"] and said[0][1]["kind"] == "car" and notified
    guard.consider(DRIVE, b"stop", now=400)
    assert len(said) == 1
    assert guard.state()["vehicles"][0]["description"] == "a white ute"


def test_cars_already_parked_and_passing_traffic_are_not_reported(env):
    fake, said, _ = env
    fake.cars = {b"p": [PARKED]}
    for t in (0, 20, 40, 60):                        # parked before Guard's first look
        guard.consider(DRIVE, b"p", now=1000 + t)
    road = {}
    for i in range(10):                              # a car driving past, a little further along each look
        road[b"r%d" % i] = [PARKED, (i * 120, 50, 200, 100)]
    fake.cars = road
    for i in range(10):
        guard.consider(DRIVE, b"r%d" % i, now=1100 + i * 2)
    assert said == []


def test_vehicle_alerts_can_be_off_or_limited_to_some_cameras(env):
    fake, said, _ = env
    fake.cars = {b"e": [], b"c": [PARKED]}
    guard.save_settings({"vehicle_cameras": ["Driveway"]})
    for cam in (BACK, DRIVE):
        guard.consider(cam, b"e", now=0)
        guard.consider(cam, b"c", now=10)
        guard.consider(cam, b"c", now=30)
    assert len(said) == 1 and "Driveway" in said[0][0]
    guard.vehicles.clear()
    guard.save_settings({"vehicles": False, "vehicle_cameras": []})
    guard.consider(DRIVE, b"e", now=0)
    guard.consider(DRIVE, b"c", now=10)
    guard.consider(DRIVE, b"c", now=30)
    assert len(said) == 1


# ── Break-in button ──────────────────────────────────────────────────────────
def test_only_break_in_controllers_are_offered_the_button(env, monkeypatch):
    sent = []
    monkeypatch.undo()                                   # the real _announce, not the recording stand-in
    store.init(Path(os.environ.get("TMPDIR", "/tmp")) / "guard-breakin.db")
    monkeypatch.setattr(guard, "_devices", lambda: ["adam-phone", "hayley-phone", "kitchen"])
    from ghost_server import breakin
    from ghost_server.hub import hub
    monkeypatch.setattr(hub, "send_sync", lambda d, msg: sent.append((d, msg)) or True)
    monkeypatch.setattr(breakin, "settings", lambda: {"enabled": True, "initiators": ["adam-phone"]})
    guard._announce("Someone I don't recognise is at the Driveway camera.", extra={"guard": True})
    by = {d: m for d, m in sent}
    assert by["adam-phone"]["breakin"] is True and by["hayley-phone"]["breakin"] is False
    assert by["kitchen"]["breakin"] is False
    sent.clear()
    monkeypatch.setattr(breakin, "settings", lambda: {"enabled": False, "initiators": ["adam-phone"]})
    guard._announce("x", extra={"guard": True})
    assert not any(m["breakin"] for _, m in sent)        # Break-in mode off: nobody gets the button
    sent.clear()
    guard._announce("Guard mode is on.", quiet=True)
    assert all("breakin" not in m for _, m in sent)      # only sightings carry it


ZOO = Path("/tmp/claude-0/zoo")


@pytest.mark.skipif(not (ZOO / "bus.jpg").exists(), reason="real models and pictures not on this machine")
def test_real_models_find_people_and_tell_them_apart(monkeypatch):
    monkeypatch.setenv("GHOST_MODELS", str(ZOO))
    eng = guard.Engine()
    people = eng.people((ZOO / "bus.jpg").read_bytes())
    assert len(people) >= 3
    a, b = people[0]["emb"], people[1]["emb"]
    assert guard._cos(a, a) > 0.99 and guard._cos(a, b) < guard.SAME_PERSON
