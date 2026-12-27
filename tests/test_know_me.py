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
    assert "didn't find a face" in faces.who_now("t1")
    look(at(.9)); assert faces.who_now("t1").startswith("In front of this device now: Alex")
    look(at(.05)); assert "can't match" in faces.who_now("t1")
    assert faces.match(at(.38)) is None                   # what child safety goes by hasn't moved


def test_asked_who_he_is_talking_to_he_scans_first(home, monkeypatch):
    from types import SimpleNamespace
    from ghost_server import store, tools
    from ghost_server.hub import hub
    tools.load()
    faces, look = home
    monkeypatch.setattr(faces, "_voices", {})
    monkeypatch.setattr(store, "get", lambda k, *a: True if k == "faces_enabled" else None)
    monkeypatch.setattr(faces, "last_seen", lambda: [])
    asked, face = [], {"see": .9}

    def call(did, name, args, timeout=0):
        asked.append(name)
        if face["see"] is None:
            return {"ok": True, "result": "no face seen"}
        look(at(face["see"]))
        return {"ok": True, "result": "scanned a face"}
    monkeypatch.setattr(hub, "call_sync", call)
    monkeypatch.setattr(hub, "conns", {"t1": SimpleNamespace(capabilities=[{"name": "scan_face"}])})
    who = lambda: tools.TOOLS["who_is_here"].handler({}, tools.Ctx(device_id="t1"))
    assert who().startswith("In front of this device now: Alex") and asked == ["scan_face"]
    assert "Alex" in who() and len(asked) == 1                    # just recognised: no need to look again
    faces._presence["t1"]["at"] -= 60; face["see"] = None         # somebody walked off
    assert "Alex" not in who() and "blurry" in who()
    faces.heard_voice("t1", "Alex"); assert who().startswith("The voice sounds like Alex")
    monkeypatch.setattr(hub, "conns", {"t1": SimpleNamespace(capabilities=[])}); n = len(asked); who(); assert len(asked) == n


def test_he_is_told_what_to_do_before_a_face_is_matched(home):
    faces, look = home
    look(at(.05)); assert "who_is_here" in faces.presence_text("t1") and "never say the picture is blurry" in faces.presence_text("t1")
    look(at(.9)); assert "recognises Alex" in faces.presence_text("t1") and "who_is_here" in faces.presence_text("t1")
