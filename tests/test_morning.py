"""The morning routine: when it runs, the music fade, the spoken good morning, follow-me after."""
import datetime as dt

import pytest

from ghost_server import follow, morning, spotify, store

DEVICES = {"bed": {"id": "bed", "name": "Master Bedroom Hub", "kind": "tablet"}}


@pytest.fixture
def house(monkeypatch):
    settings, calls, said = {}, [], []
    monkeypatch.setattr(store, "get", lambda k, d=None: settings.get(k, d))
    monkeypatch.setattr(store, "put", lambda k, v: settings.__setitem__(k, v))
    monkeypatch.setattr(store, "device", lambda i: DEVICES.get(i))
    monkeypatch.setattr(spotify, "connected", lambda: True)
    monkeypatch.setattr(spotify, "devices", lambda http=None: [{"id": "b", "name": "Bedroom Echo"}, {"id": "k", "name": "Kitchen Echo"}])
    monkeypatch.setattr(spotify, "best", lambda q, http=None: {"uri": "spotify:playlist:m", "title": "Morning Acoustic"})
    monkeypatch.setattr(spotify, "control", lambda *a, **k: calls.append((a, k)) or "ok")
    from ghost_server.hub import hub
    monkeypatch.setattr(hub, "send_sync", lambda did, msg: said.append((did, msg["text"])) or True)
    from ghost_server.tools import web
    monkeypatch.setattr(web, "briefing_parts", lambda: {"Weather": "Sunny, 24 degrees.", "Today": "Dentist at 3."})
    monkeypatch.setattr(morning, "_greeting", lambda parts, owner: f"Good morning {owner}. {parts['Weather']}")
    settings["owner_name"] = "Adam"
    return settings, calls, said


def test_when_it_is_due():
    s = {**morning.DEFAULTS, "enabled": True, "weekday": "06:45", "weekend": "08:00"}
    wed = dt.datetime(2026, 12, 2, 6, 46)
    sat = dt.datetime(2026, 12, 5, 6, 46)
    assert morning.due(s, wed, "") and not morning.due(s, wed, "2026-12-02"), "once a day"
    assert not morning.due(s, sat, ""), "weekends are later"
    assert morning.due(s, sat.replace(hour=8, minute=3), "")
    assert not morning.due(s, wed.replace(hour=7, minute=5), ""), "more than 15 min late: skip"
    assert not morning.due({**s, "enabled": False}, wed, "")


def test_fade_in_then_good_morning_then_follow(house):
    settings, calls, said = house
    s = morning.save({"enabled": True, "device_id": "bed", "playlist": "Morning Acoustic", "volume_start": 10,
                      "volume_end": 30, "ramp_minutes": 1, "weekday": "6:5", "follow_minutes": 60, "nonsense": 1})
    assert s["weekday"] == "06:05" and "nonsense" not in s
    out = morning.run(s, sleep=lambda t: None)
    assert out == "Morning routine: Morning Acoustic on Bedroom Echo, then good morning."
    vols = [k["volume"] for a, k in calls if a == ("volume",)]
    assert vols == [10, 20, 30, 10, 30], vols                          # fade in, dip for the greeting, back up
    assert (("play", "spotify:playlist:m", "b"), {}) in calls
    assert said == [("bed", "Good morning Adam. Sunny, 24 degrees.")]
    assert settings["music_follow_until"] > 0


def test_follow_me_window_after_the_routine(house, monkeypatch):
    settings, calls, said = house
    import time
    monkeypatch.setattr(spotify, "state", lambda http=None, fresh=False: {"playing": True, "device": {"id": "b"}})
    DEVICES["kit"] = {"id": "kit", "name": "Kitchen Tablet", "kind": "tablet"}
    follow._last_move["at"] = 0
    follow.on_wake("kit")
    assert not calls, "follow-me off, no morning window"
    settings["music_follow_until"] = time.time() + 600
    follow.on_wake("kit")
    assert calls[-1] == (("transfer",), {"device_id": "k"})
