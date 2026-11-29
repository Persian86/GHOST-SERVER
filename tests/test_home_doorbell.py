"""'Show the doorbell' must never ring it: sound-makers only run when the request names the sound."""
from ghost_server import store, tools
from ghost_server.tools import home

STATES = [
    {"entity_id": "switch.door_bell_doorbell_button_sound", "state": "off", "attributes": {"friendly_name": "DOOR BELL Doorbell button sound"}},
    {"entity_id": "siren.door_bell_siren", "state": "off", "attributes": {"friendly_name": "DOOR BELL Siren"}},
    {"entity_id": "light.kitchen", "state": "off", "attributes": {"friendly_name": "Kitchen light"}},
]


def _setup(tmp_path, monkeypatch):
    store.init(tmp_path / "d.db")
    tools.load()
    sent = []
    monkeypatch.setattr(home, "_states", lambda: STATES)
    monkeypatch.setattr(home, "_send", lambda d, s, data: sent.append((d, s, data)))
    monkeypatch.setattr(home, "READBACK_WAITS", (0,))
    return sent


def test_turning_on_the_doorbell_does_not_ring_it(tmp_path, monkeypatch):
    sent = _setup(tmp_path, monkeypatch)
    for target in ("doorbell", "the doorbell", "door bell"):
        out = tools.run("home_assistant", {"action": "on", "target": target}, tools.Ctx())
        assert not sent and "show_camera" in out


def test_naming_the_sound_still_works(tmp_path, monkeypatch):
    sent = _setup(tmp_path, monkeypatch)
    tools.run("home_assistant", {"action": "on", "target": "door bell siren"}, tools.Ctx())
    assert sent and sent[0][2]["entity_id"] == "siren.door_bell_siren"


def test_ordinary_devices_unaffected(tmp_path, monkeypatch):
    sent = _setup(tmp_path, monkeypatch)
    tools.run("home_assistant", {"action": "on", "target": "kitchen light"}, tools.Ctx())
    assert sent and sent[0][2]["entity_id"] == "light.kitchen"
