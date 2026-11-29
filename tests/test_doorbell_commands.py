"""'Show the doorbell' and 'ring the doorbell' are two separate commands."""
from ghost_server import cameras, door, store, tools
from ghost_server.tools import security

CAM = cameras.Cam("camera.front_bell_fluent", "FRONT BELL", "ha", area="Porch")


def _setup(tmp_path, monkeypatch):
    store.init(tmp_path / "b.db")
    tools.load()
    calls = {"shown": [], "rang": []}
    monkeypatch.setattr(door, "door_cameras", lambda: [])
    monkeypatch.setattr(cameras, "all_cameras", lambda: [CAM])
    monkeypatch.setattr(security, "show_camera", lambda args, ctx: calls["shown"].append(args["camera"]) or "Showing it")
    monkeypatch.setattr(door, "ring", lambda cam, source="doorbell": calls["rang"].append(cam.id) or "Someone's at the porch.")
    return calls


def test_show_doorbell_only_shows(tmp_path, monkeypatch):
    calls = _setup(tmp_path, monkeypatch)
    out = tools.run("show_doorbell", {}, tools.Ctx())
    assert calls["shown"] == [CAM.id] and not calls["rang"] and "Showing" in out


def test_ring_doorbell_only_rings(tmp_path, monkeypatch):
    calls = _setup(tmp_path, monkeypatch)
    out = tools.run("ring_doorbell", {}, tools.Ctx())
    assert calls["rang"] == [CAM.id] and not calls["shown"] and out.startswith("Rang the doorbell")


def test_front_door_history_can_no_longer_ring(tmp_path, monkeypatch):
    calls = _setup(tmp_path, monkeypatch)
    tools.run("front_door", {"action": "test"}, tools.Ctx())
    assert not calls["rang"]
