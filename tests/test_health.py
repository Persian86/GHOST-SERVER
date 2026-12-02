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
