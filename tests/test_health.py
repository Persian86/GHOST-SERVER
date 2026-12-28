"""Ghost's daily health check: only what's broken, with how to fix it."""
import datetime as dt
import time

from ghost_server import health, store


def ent(eid, state, **attrs):
    return {"entity_id": eid, "state": state, "attributes": attrs}


def test_finds_dead_cameras_and_low_batteries(tmp_path):
    store.init(tmp_path / "h.db"); store.put("ha_token", "t")
    states = [ent("camera.backyard", "unavailable", friendly_name="Back Yard Camera"),
              ent("camera.door", "idle", friendly_name="Door"),
              ent("sensor.irrigation_battery", "12", device_class="battery", friendly_name="Irrigation Timer Battery"),
              ent("sensor.phone_battery", "88", device_class="battery", friendly_name="Phone Battery"),
              ent("valve.hose", "unavailable", friendly_name="Hose Valve")]
    checks = {c["name"]: c for c in health.check_home_assistant(states, "")}
    assert not checks["Cameras"]["ok"] and "Back Yard Camera" in checks["Cameras"]["detail"]
    assert not checks["Batteries"]["ok"] and "Irrigation Timer 12%" in checks["Batteries"]["detail"]
    assert "Phone" not in checks["Batteries"]["detail"]
    assert not checks["Taps and locks"]["ok"]
    assert not health.check_home_assistant(None, "ConnectError")[0]["ok"]


def test_offline_devices_and_backups(tmp_path):
    store.init(tmp_path / "h.db")
    now = time.time()
    store.x("INSERT INTO devices (id, name, kind, key_hash, created_at, last_seen) VALUES (?,?,?,?,?,?)",
            ("d1", "Ghost room screen AFB8", "screen", "k", now, now - 8 * 3600))
    store.x("INSERT INTO devices (id, name, kind, key_hash, created_at, last_seen) VALUES (?,?,?,?,?,?)",
            ("d2", "Kitchen tablet", "tablet", "k2", now, now - 60))
    dev = health.check_devices(now, online=set())[0]
    assert not dev["ok"] and "AFB8" in dev["detail"] and "Kitchen" not in dev["detail"]
    assert health.check_devices(now, online={"d1"})[0]["ok"]
    stamp = tmp_path / "last_backup"
    assert not health.check_backup(now, stamp)[0]["ok"]            # never ran: not switched on
    stamp.write_text(str(now - 3600))
    assert health.check_backup(now, stamp)[0]["ok"]
    stamp.write_text(str(now - 5 * 86400))
    assert "5 days" in health.check_backup(now, stamp)[0]["detail"]


def test_summary_lists_only_problems_and_runs_once_a_day(tmp_path):
    store.init(tmp_path / "h.db")
    checks = [{"name": "Spotify", "ok": True, "detail": "connected", "fix": ""},
              {"name": "Backups", "ok": False, "detail": "Nightly backups aren't switched on.", "fix": "Run it."}]
    text = health.summary(checks)
    assert text.startswith("1 thing needs a look") and "Backups" in text and "Spotify" not in text
    assert health.summary(checks[:1]).startswith("Everything's working")
    morning = dt.datetime(2026, 12, 3, 8, 5)
    assert health.due(morning, "") and not health.due(morning, "2026-12-03")
    assert not health.due(morning.replace(hour=7), "")
    store.put("health_check", False)
    assert not health.due(morning, "")


HOUR = 3600


def outage(w, out, now, hold=False, blind=frozenset()):
    return w.step(out, now, hold, blind)


def test_one_message_when_it_drops_out_and_one_when_it_is_back(tmp_path):
    store.init(tmp_path / "h.db")
    w, t = health.Watch(), 1_000_000.0
    cam = {"camera.yard": "Back Yard"}
    assert outage(w, cam, t) == [] and outage(w, cam, t + 300) == []        # a blip isn't news
    assert outage(w, cam, t + 600) == ["Back Yard has stopped responding."]
    assert outage(w, cam, t + 720) == []
    assert outage(health.Watch(), cam, t + 5000) == []                       # nor is it news again after a restart
    assert outage(w, {}, t + 6000) == ["Back Yard is working again."]
    assert outage(w, {}, t + 6120) == []


def test_something_that_keeps_dropping_out_is_not_a_nag(tmp_path):
    store.init(tmp_path / "h.db")
    w, t, said = health.Watch(), 1_000_000.0, []
    for i in range(0, 5 * HOUR, 120):
        said += outage(w, {"camera.yard": "Back Yard"} if i // 1200 % 2 == 0 else {}, t + i)
    assert len(said) == 2                                                     # out once, back once


def test_nights_wait_for_the_morning_except_home_assistant(tmp_path):
    store.init(tmp_path / "h.db")
    w, t = health.Watch(), 1_000_000.0
    out = {"camera.yard": "Back Yard", "ha": "Home Assistant"}
    outage(w, out, t, hold=True)
    assert outage(w, out, t + 700, hold=True) == ["Home Assistant has stopped responding."]
    assert outage(w, {"camera.yard": "Back Yard"}, t + 800) == ["Back Yard has stopped responding.", "Home Assistant is working again."]


def test_cameras_are_not_judged_while_home_assistant_is_out(tmp_path, monkeypatch):
    store.init(tmp_path / "h.db"); store.put("ha_token", "t")
    store.put("health_told", {"camera.yard": {"out": True, "at": 1.0, "name": "Back Yard"}})
    from ghost_server.tools import home
    monkeypatch.setattr(home, "_states", lambda: (_ for _ in ()).throw(OSError("down")))
    monkeypatch.setattr(health, "watching", health.Watch()); monkeypatch.setattr(health, "check_disk", lambda: [])
    assert health.watch_once(dt.datetime(2026, 12, 25, 12, 0)) == []         # not "Back Yard is working again"
    assert health.headline() == {"problems": 1, "first": "Back Yard"}


def test_tablets_and_screens_should_always_be_here_but_phones_leave_home(tmp_path):
    store.init(tmp_path / "h.db")
    now = time.time()
    for i, (name, kind) in enumerate([("Kitchen tablet", "tablet"), ("Kitchen screen", "room"), ("Alex's phone", "phone")]):
        store.x("INSERT INTO devices (id, name, kind, key_hash, created_at, last_seen) VALUES (?,?,?,?,?,?)",
                (f"d{i}", name, kind, f"k{i}", now, now - 1200))
    assert set(health.outages(None, now, set()).values()) == {"Kitchen tablet", "Kitchen screen"}
    assert set(health.outages(None, now, {"d0"}).values()) == {"Kitchen screen"}
    c = health.check_devices(now, set())[0]
    assert not c["ok"] and "phone" not in c["detail"] and [i["ok"] for i in c["items"]].count(True) == 1


def test_the_page_checks_once_for_everyone(tmp_path, monkeypatch):
    store.init(tmp_path / "h.db")
    runs = []
    monkeypatch.setattr(health, "run", lambda: runs.append(1) or [{"name": "Disk space", "ok": False, "detail": "2%", "fix": ""}])
    assert health.report()["problems"] == 1 and health.report()["problems"] == 1 and len(runs) == 1


def test_a_device_nobody_uses_is_left_out_of_every_battery_warning(tmp_path):
    from ghost_server import battery
    from ghost_server.tools import home
    store.init(tmp_path / "h.db"); store.put("ha_token", "t")
    states = [ent("sensor.old_tab_battery_level", "2", device_class="battery", friendly_name="Old Tablet Battery level"),
              ent("sensor.gate_battery", "9", device_class="battery", friendly_name="Gate Battery")]
    said = lambda: [{c["name"]: c for c in health.check_home_assistant(states, "")}["Batteries"]["detail"], home.summary(states),
                    battery.words([b for b in battery.scan(states) if b["low"]])]
    assert all("Old Tablet" in t and "Gate" in t for t in said())
    for ignore in ("old tablet", "Something, Old Tablet level", "sensor.old_tab_battery_level"):
        store.put("battery_ignore", ignore); assert all("Old Tablet" not in t and "Gate" in t for t in said()), ignore
