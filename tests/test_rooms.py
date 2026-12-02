"""Which room each device is in, and which room you're in now."""
import time

import pytest

from ghost_server import rooms, store, wake


DEVICES = {"hub1": {"id": "hub1", "name": "Kitchen Hub", "kind": "tablet"},
           "ph1": {"id": "ph1", "name": "Adam Phone", "kind": "phone"}}


@pytest.fixture(autouse=True)
def db(monkeypatch):
    """Settings and devices in memory: other test files share the real database and its tables."""
    settings = {}
    monkeypatch.setattr(store, "get", lambda k, d=None: settings.get(k, d))
    monkeypatch.setattr(store, "put", lambda k, v: settings.__setitem__(k, v))
    monkeypatch.setattr(store, "device", lambda i: DEVICES.get(i))
    wake.arbiter.last = {}
    yield
    wake.arbiter.last = {}


def test_guessing_a_room_from_the_device_name():
    ha = ["Master Bedroom", "Kitchen", "Zoey Bedroom", "Front Lounge", "Office"]
    assert rooms.guess("Kitchen Tablet", ha) == "Kitchen"
    assert rooms.guess("Zoey Bedroom Screen", ha) == "Zoey Bedroom", "the longest matching room wins"
    assert rooms.guess("Master Bedroom Hub", ha) == "Master Bedroom"
    assert rooms.guess("Bedroom hub", ["Master Bedroom", "Kitchen"]) == "Master Bedroom", "the only bedroom"
    assert rooms.guess("Bedroom hub", ha) == "Bedroom", "two bedrooms: no guessing which"
    assert rooms.guess("Adam's PC", ha) == "" and rooms.guess("Office PC", []) == "Office"


def test_device_rooms_and_where_you_are():
    hub = dict(store.device("hub1"))
    assert rooms.device_room(hub) == "Kitchen" and rooms.device_room(dict(store.device("ph1"))) == ""
    rooms.set_room("hub1", "  Family   Room ")
    assert rooms.device_room(hub) == "Family Room"
    assert rooms.where_now()["room"] == ""
    wake.arbiter.last = {"device_id": "hub1", "at": time.time(), "score": 20}
    assert rooms.where_now() == {"room": "Family Room", "how": "wake", "device_id": "hub1"}
    wake.arbiter.last = {"device_id": "hub1", "at": time.time() - 3600, "score": 20}
    assert rooms.where_now()["room"] == "", "an hour ago is too old"
    rooms.set_room("hub1", "")
    assert rooms.device_room(hub) == "", "cleared on purpose: no guessing"


def test_the_prompt_tells_ghost_the_room():
    from ghost_server import prompt
    line = rooms.prompt_line({"id": "x", "name": "Kitchen Tablet", "kind": "tablet"})
    assert "Kitchen" in line and "the lights" in line
    assert rooms.prompt_line({"id": "y", "name": "Adam Phone", "kind": "phone"}) == ""
    from ghost_server import rooms as r
    assert "[WHERE YOU ARE]" in r.prompt_line({"id": "x", "name": "Kitchen Tablet", "kind": "tablet"})
