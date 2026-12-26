"""The tablets hear about a ring before Ghost has worked out who it is."""
from types import SimpleNamespace

from ghost_server import cameras, door
from ghost_server.hub import hub


def test_tablets_are_told_before_the_picture_is_looked_at(monkeypatch):
    order = []
    monkeypatch.setattr(hub, "online", lambda: [SimpleNamespace(kind="tablet", device_id="t"), SimpleNamespace(kind="phone", device_id="p")])
    monkeypatch.setattr(hub, "send_sync", lambda device, msg: order.append((device, msg["type"], msg["camera"])))
    monkeypatch.setattr(cameras, "snapshot", lambda cam, timeout=8: order.append("looked") or b"")
    monkeypatch.setattr(door, "known_faces", lambda jpeg, cam: [])
    monkeypatch.setattr(door, "describe_visitor", lambda jpeg, cam: "")
    monkeypatch.setattr(door, "deliver", lambda *a, **k: order.append("said"))
    door.ring(SimpleNamespace(name="Porch"))
    assert order == [("t", "door_ring", "Porch"), "looked", "said"]


def test_a_tablet_that_cannot_be_reached_does_not_stop_the_ring(monkeypatch):
    def lost(*_):
        raise RuntimeError("gone")
    monkeypatch.setattr(hub, "online", lambda: [SimpleNamespace(kind="tablet", device_id="t")])
    monkeypatch.setattr(hub, "send_sync", lost)
    door._ring_first(SimpleNamespace(name="Porch"))
