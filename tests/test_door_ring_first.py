"""The tablets hear about a ring before Ghost has worked out who it is."""
import threading
from types import SimpleNamespace

import pytest

from ghost_server import cameras, door
from ghost_server.hub import hub


def test_a_slow_tablet_holds_up_nobody(monkeypatch):
    slow, told, said = threading.Event(), threading.Event(), []

    def send(device, msg):
        assert msg["type"] == "door_ring" and msg["camera"] == "Porch"
        if device == "gone":
            slow.wait(5)
        elif device == "t":
            told.set()
        else:
            raise AssertionError("only tablets")
    monkeypatch.setattr(hub, "online", lambda: [SimpleNamespace(kind=k, device_id=d) for k, d in (("tablet", "gone"), ("tablet", "t"), ("phone", "p"))])
    monkeypatch.setattr(hub, "send_sync", send)
    monkeypatch.setattr(cameras, "snapshot", lambda cam, timeout=8: b"" if told.wait(3) else pytest.fail("looked first"))
    monkeypatch.setattr(door, "known_faces", lambda jpeg, cam: [])
    monkeypatch.setattr(door, "describe_visitor", lambda jpeg, cam: "")
    monkeypatch.setattr(door, "deliver", lambda *a, **k: said.append(k["kind"]))
    try:
        door.ring(SimpleNamespace(name="Porch"))
        assert said == ["bell"] and not slow.is_set()
    finally:
        slow.set()


def test_a_tablet_that_cannot_be_reached_does_not_stop_the_ring(monkeypatch):
    def lost(*_):
        raise RuntimeError("gone")
    monkeypatch.setattr(hub, "online", lambda: [SimpleNamespace(kind="tablet", device_id="t")])
    monkeypatch.setattr(hub, "send_sync", lost)
    door._ring_first(SimpleNamespace(name="Porch"))
