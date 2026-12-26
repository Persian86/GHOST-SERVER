"""Who Ghost says is in front of a device (faces.name_for, who_now)."""
import numpy as np
import pytest


def at(cos, axis=1, base=0):
    v = np.zeros(8, dtype="float32"); v[base] = cos; v[axis] = (1 - cos * cos) ** .5
    return v.tolist()


@pytest.fixture
def home(monkeypatch):
    from ghost_server import childsafe, faces
    pic = {"it": None}

    class Engine:
        def faces(self, _):
            return [] if pic["it"] is None else [([0, 0, 90, 90], pic["it"])]
    monkeypatch.setattr(faces, "engine", Engine())
    monkeypatch.setattr(faces, "_prints", lambda: {"ids": [1, 2], "names": {1: "Alex", 2: "Sam"},
                                                   "mat": np.array([at(1, 1, 0), at(1, 2, 3)], dtype="float32")})
    monkeypatch.setattr(childsafe, "on", lambda: False)
    monkeypatch.setattr(faces, "_presence", {})

    def look(v, dev="t1"):
        pic["it"] = v
        return faces.identify(b"x", {"id": dev, "name": "Hub"})
    return faces, look


def test_a_blurred_picture_does_not_forget_who_it_was(home):
    faces, look = home
    assert look(at(.30))["guests"] == 1                 # a weak likeness on its own isn't enough
    assert look(at(.38))["people"][0]["name"] == "Alex"   # a clear lead is
    assert look(at(.28))["people"][0]["name"] == "Alex"   # a poor angle a moment later
    assert look(at(.10))["people"] == []                  # somebody else altogether
    assert look(at(.28), "t2")["people"] == []            # not carried to another room


def test_it_does_not_drift_on_poor_matches(home, monkeypatch):
    faces, look = home
    look(at(.5))
    start = faces.time.time()
    monkeypatch.setattr(faces.time, "time", lambda: start + faces.STILL_FOR - 1)
    assert look(at(.28))["people"]
    monkeypatch.setattr(faces.time, "time", lambda: start + faces.STILL_FOR + 5)
    assert not look(at(.28))["people"]


def test_a_close_call_between_two_people_names_nobody(home):
    faces, look = home
    v = np.zeros(8, dtype="float32"); v[0] = .38; v[3] = .36; v[7] = (1 - .38 ** 2 - .36 ** 2) ** .5
    assert look(v.tolist())["people"] == []


def test_in_words(home):
    faces, look = home
    assert "hasn't had a clear look" in faces.who_now("t1")
    look(at(.9)); assert faces.who_now("t1").startswith("In front of this device now: Alex")
    look(at(.05)); assert "can't match" in faces.who_now("t1")
    assert faces.match(at(.38)) is None                   # what child safety goes by hasn't moved
