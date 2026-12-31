"""Naming somebody at the door: several looks, not one, and the sharper picture for the later ones."""
import io
from types import SimpleNamespace as NS

import pytest
from PIL import Image

from ghost_server import cameras, door, faces, frigate, store

CAM = cameras.Cam("camera.porch", "Porch", "ha")


@pytest.fixture
def at_door(tmp_path, monkeypatch):
    store.init(tmp_path / "f.db"); store.put("faces_enabled", True)
    f = NS(now=0.0, looks=0, clear_at=2, there=True)
    monkeypatch.setattr(door, "time", NS(monotonic=lambda: f.now, sleep=lambda s: setattr(f, "now", f.now + s), time=lambda: 1.0))
    monkeypatch.setattr(door, "_has_people", lambda: True); monkeypatch.setattr(door, "somebody", lambda j: f.there)

    def closer(cam, like): f.looks += 1; f.now += .3; return b"look%d" % f.looks
    monkeypatch.setattr(door, "_closer", closer)
    monkeypatch.setattr(door, "known_faces", lambda j, c: ["Jane"] if j == b"look%d" % f.clear_at else [])
    return f


def test_they_are_named_once_they_look_up(at_door):
    assert door.recognise(b"down", CAM) == (["Jane"], b"look2") and at_door.looks == 2


def test_it_gives_up_after_a_few_seconds(at_door):
    at_door.clear_at = 99; assert door.recognise(b"down", CAM) == ([], b"down") and door.LOOK_AGAIN <= at_door.now < door.LOOK_AGAIN + 1


def test_no_waiting_for_a_parcel_or_in_an_emergency(at_door):
    at_door.there = False; assert door.recognise(b"parcel", CAM) == ([], b"parcel")
    at_door.there = True; assert door.recognise(b"fire", CAM, 0) == ([], b"fire") and not at_door.looks


def test_a_missed_picture_is_not_the_end(at_door, monkeypatch):
    real = door._closer; n = []
    monkeypatch.setattr(door, "_closer", lambda c, l: (n.append(1), 1 / 0)[1] if not n else real(c, l))
    assert door.recognise(b"down", CAM)[0] == ["Jane"]


def pic(w, h):
    b = io.BytesIO(); Image.new("RGB", (w, h), "red").save(b, "JPEG"); return b.getvalue()


def test_frigates_picture_gets_its_shape_back(monkeypatch):
    got = NS(status_code=200, content=pic(1280, 720))
    class C:
        def __enter__(self): return NS(get=lambda url, **k: got if url == "/api/porch/latest.jpg" else None)
        def __exit__(self, *a): pass
    monkeypatch.setattr(frigate, "healthy", lambda: True); monkeypatch.setattr(frigate, "_http", C)
    monkeypatch.setattr(frigate, "camera_names", lambda: {"porch": "Porch"})
    size = lambda b: Image.open(io.BytesIO(b)).size
    assert size(frigate.latest(CAM, pic(640, 480))) == (960, 720) and size(frigate.latest(CAM, pic(640, 360))) == (1280, 720)
    got.status_code = 404; assert frigate.latest(CAM) == b"" and frigate.latest(cameras.Cam("x", "Shed", "ha")) == b""


def test_looking_through_old_pictures_leaves_no_trace(monkeypatch):
    monkeypatch.setattr(faces.engine, "faces", lambda j: [([0, 0, 9, 9], [1]), ([0, 0, 9, 9], [2])])
    monkeypatch.setattr(faces, "name_for", lambda feat, lately=(): ("Jane", .5) if feat == [1] else None)
    before = dict(faces._presence); assert faces.names_in(b"x") == ["Jane"] and faces._presence == before
