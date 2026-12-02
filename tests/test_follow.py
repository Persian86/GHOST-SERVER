"""Music follows you between rooms."""
import pytest

from ghost_server import follow, spotify, store

SPEAKERS = [{"id": "k", "name": "Kitchen Echo"}, {"id": "b", "name": "Bedroom Echo"},
            {"id": "z", "name": "Zoey's Echo Dot"}, {"id": "g", "name": "Everywhere"}]
DEVICES = {"hub": {"id": "hub", "name": "Kitchen Tablet", "kind": "tablet"},
           "bed": {"id": "bed", "name": "Master Bedroom Hub", "kind": "tablet"}}


@pytest.fixture
def house(monkeypatch):
    settings, moves = {}, []
    playing = {"item": {"title": "x"}, "playing": True, "device": {"id": "k", "name": "Kitchen Echo"}}
    monkeypatch.setattr(store, "get", lambda k, d=None: settings.get(k, d))
    monkeypatch.setattr(store, "put", lambda k, v: settings.__setitem__(k, v))
    monkeypatch.setattr(store, "device", lambda i: DEVICES.get(i))
    monkeypatch.setattr(spotify, "connected", lambda: True)
    monkeypatch.setattr(spotify, "devices", lambda http=None: SPEAKERS)
    monkeypatch.setattr(spotify, "state", lambda http=None, fresh=False: playing)
    monkeypatch.setattr(spotify, "control", lambda *a, **k: moves.append(k.get("device_id")) or "Moved.")
    follow._last_move["at"] = 0
    return settings, moves, playing


def test_speaker_for_a_room():
    assert follow.speaker_for("Kitchen", SPEAKERS)["id"] == "k"
    assert follow.speaker_for("Master Bedroom", SPEAKERS)["id"] == "b", "the only bedroom speaker"
    assert follow.speaker_for("Zoey Bedroom", SPEAKERS)["id"] == "z"
    assert follow.speaker_for("Garage", SPEAKERS) is None and follow.speaker_for("", SPEAKERS) is None


def test_move_here_and_follow_me(house):
    settings, moves, playing = house
    assert follow.move_to_room("Master Bedroom") == "Moved the music to Bedroom Echo." and moves == ["b"]
    assert "already playing" in follow.move_to_room("Kitchen")
    follow.on_wake("bed")
    assert moves == ["b"], "follow-me is off until asked"
    settings["music_follow"] = True
    follow._last_move["at"] = 0
    follow.on_wake("bed")
    assert moves == ["b", "b"]
    follow.on_wake("bed")
    assert moves == ["b", "b"], "not twice in a row"
    playing["playing"] = False
    follow._last_move["at"] = 0
    follow.on_wake("bed")
    assert moves == ["b", "b"], "paused music stays put"


def test_voice_tool(house):
    settings, moves, playing = house
    from ghost_server.tools import Ctx, devices
    assert "follow you" in devices.music_follow({"action": "on"}, Ctx("hub", "Kitchen Tablet"))
    assert settings["music_follow"] is True
    assert devices.music_follow({}, Ctx("bed", "Master Bedroom Hub")) == "Moved the music to Bedroom Echo."
    assert "Garage" in devices.music_follow({"room": "Garage"}, Ctx("hub", "Kitchen Tablet"))
