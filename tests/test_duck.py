"""Music drops while Ghost listens in a room and comes back afterwards."""
import json

from ghost_server import duck, rooms, store
from ghost_server.tools import home


class Resp:
    def __init__(self, body, code=200):
        self.text, self.status_code = json.dumps(body), code


def setup(tmp_path, monkeypatch, playing=True, vol=0.5):
    store.init(tmp_path / "d.db")
    duck._ducked.clear()
    monkeypatch.setattr(store, "device", lambda did: {"id": did, "name": "Kitchen screen"})
    monkeypatch.setattr(rooms, "device_room", lambda d: "Kitchen")
    asked = []
    monkeypatch.setattr(home, "_req", lambda m, p, **kw: asked.append(kw["json"]["template"]) or
                        Resp(["media_player.kitchen_echo", "media_player.kitchen_tv"]))
    state = {"media_player.kitchen_echo": {"state": "playing" if playing else "idle", "vol": vol},
             "media_player.kitchen_tv": {"state": "off", "vol": 0.3},
             "media_player.lounge_echo": {"state": "playing", "vol": 0.6}}
    monkeypatch.setattr(home, "_states", lambda: [
        {"entity_id": e, "state": v["state"], "attributes": {"volume_level": v["vol"]}} for e, v in state.items()])
    sent = []

    def send(domain, service, data):
        sent.append((service, data["entity_id"], data["volume_level"]))
        state[data["entity_id"]]["vol"] = data["volume_level"]
    monkeypatch.setattr(home, "_send", send)
    return state, sent, asked


def test_only_whats_playing_in_the_room_goes_down_and_back(tmp_path, monkeypatch):
    state, sent, asked = setup(tmp_path, monkeypatch)
    assert duck.duck("scr1") == ["media_player.kitchen_echo"]
    assert sent == [("volume_set", "media_player.kitchen_echo", duck.LOW)]
    assert '"Kitchen"' in asked[0]
    duck.restore("scr1")
    assert sent[-1] == ("volume_set", "media_player.kitchen_echo", 0.5)
    assert state["media_player.lounge_echo"]["vol"] == 0.6


def test_a_volume_changed_during_the_chat_is_left_alone(tmp_path, monkeypatch):
    state, sent, _ = setup(tmp_path, monkeypatch)
    duck.duck("scr1")
    state["media_player.kitchen_echo"]["vol"] = 0.8          # someone turned it up by hand
    duck.restore("scr1")
    assert len(sent) == 1 and state["media_player.kitchen_echo"]["vol"] == 0.8


def test_two_screens_share_one_duck(tmp_path, monkeypatch):
    state, sent, _ = setup(tmp_path, monkeypatch)
    duck.duck("scr1"); duck.duck("scr2")
    assert len(sent) == 1
    duck.restore("scr1")
    assert state["media_player.kitchen_echo"]["vol"] == duck.LOW   # scr2 still talking
    duck.restore("scr2")
    assert state["media_player.kitchen_echo"]["vol"] == 0.5


def test_nothing_playing_or_already_quiet_or_turned_off(tmp_path, monkeypatch):
    _, sent, _ = setup(tmp_path, monkeypatch, playing=False)
    assert duck.duck("scr1") == [] and sent == []
    _, sent, _ = setup(tmp_path, monkeypatch, vol=0.1)
    assert duck.duck("scr1") == [] and sent == []
    _, sent, _ = setup(tmp_path, monkeypatch)
    store.put("duck_music", False)
    assert duck.duck("scr1") == [] and sent == []
