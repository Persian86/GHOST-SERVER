"""The bedroom watch: who gets told, when, and that its pictures never leave this PC."""
import datetime as dt
import json

import pytest

from ghost_server import bedwatch as bw, cameras, eyes, guard, local_brain, security, store, watcher
from ghost_server.tools import brain

CAM = cameras.Cam("camera.nursery", "Nursery", "ha")
IN, UP, EMPTY = {"bed": "person", "up": False}, {"bed": "empty", "up": True}, {"bed": "empty", "up": False}


@pytest.fixture
def room(tmp_path, monkeypatch):
    store.init(tmp_path / "b.db")
    for k, v in (("bed_watch", True), ("bed_cameras", "Nursery")): store.put(k, v)
    bw.rooms.clear(); bw._waiting.clear()
    monkeypatch.setattr(cameras, "all_cameras", lambda: [CAM]); monkeypatch.setattr(cameras, "snapshot", lambda c, timeout=15: b"jpeg")
    def cloud(*a, **k): raise AssertionError("a bedroom picture left the PC")
    monkeypatch.setattr(brain, "claude", cloud); monkeypatch.setattr(eyes, "cloud", cloud)
    got = {"sent": [], "online": True, "says": json.dumps(IN)}
    monkeypatch.setattr(security, "notify", lambda text, title="", data=None: (got["sent"].append((text, data)), 1)[1] if got["online"] else 0)
    def ask(*a, **k):
        if isinstance(got["says"], Exception): raise got["says"]
        return got["says"]
    monkeypatch.setattr(local_brain, "see", ask)
    yield got
    bw.rooms.clear(); bw._waiting.clear()


def run(r, looks, t=1000.0, gap=20):
    out = []
    for v in looks:
        out.append(bw.step(r, "Nursery", v, t)); t += gap
    return out


@pytest.mark.parametrize("clock,inside", [("21:59", False), ("22:00", True), ("02:30", True), ("05:59", True), ("06:00", False), ("13:00", False)])
def test_only_between_ten_and_six(room, clock, inside):
    from ghost_server.quiet import _tz
    h, m = map(int, clock.split(":"))
    assert bw.watching(dt.datetime(2027, 1, 2, h, m, tzinfo=_tz()).timestamp()) is inside


def test_one_odd_look_isnt_an_alert_and_two_are_told_once():
    assert run(bw.Room(), [IN, UP, IN, UP, IN]) == [""] * 5
    assert run(bw.Room(), [IN, UP, UP, UP, UP]) == ["", "", "Somebody is out of bed in Nursery.", "", ""]


def test_back_in_bed_then_up_again_is_told_again_and_staying_up_is_a_reminder():
    r = bw.Room(); assert [t for t in run(r, [UP, UP, IN, IN, UP, UP]) if t] == ["Somebody is out of bed in Nursery."] * 2
    assert bw.step(r, "Nursery", UP, r.told + bw.REMIND + 1) == "Somebody is still out of bed in Nursery."


def test_an_empty_bed_only_matters_once_somebody_was_in_it():
    assert not any(run(bw.Room(), [EMPTY] * 10))
    assert run(bw.Room(), [IN] + [EMPTY] * 4)[-1] == "The bed in Nursery is empty, and nobody is in view."


def test_a_look_goes_to_the_phone_with_no_picture(room, monkeypatch):
    monkeypatch.setattr(bw, "watching", lambda now=None: True)
    room["says"] = json.dumps(UP)
    assert bw.once() == bw.AGAIN_SOON and not room["sent"]
    bw.once(); assert room["sent"] == [("Somebody is out of bed in Nursery.", {"action": "camera_alert", "camera": "Nursery"})]


def test_an_alert_waits_for_a_phone_that_is_off(room):
    room["online"] = False; assert not bw.tell("Nursery", "Up.", 1000.0)
    bw.deliver(1060.0); assert len(bw._waiting) == 1
    room["online"] = True; bw.deliver(1300.0); assert room["sent"][0][0].endswith(": Up.") and not bw._waiting


def test_not_being_able_to_look_is_told_once_and_nobody_else_is_asked(room, monkeypatch):
    monkeypatch.setattr(bw, "watching", lambda now=None: True)
    room["says"] = RuntimeError("off"); bw.once(); assert not room["sent"]
    bw.rooms["Nursery"].blind_since -= bw.BLIND + 1
    bw.once(); bw.once(); assert len(room["sent"]) == 1 and "10 minutes" in room["sent"][0][0]


@pytest.mark.parametrize("says", ['{"bed": "maybe", "up": false}', '{"bed": "person", "up": "yes"}', "[]", "hello"])
def test_a_strange_answer_is_never_a_guess(room, says):
    room["says"] = says
    with pytest.raises(Exception): bw.look(CAM)


def test_asking_about_or_watching_that_camera_stays_here_too(room):
    room["says"] = "It's quiet."; assert cameras.describe(CAM, "") == "It's quiet."
    room["says"] = '{"alert": true, "summary": "Somebody is up."}'
    assert watcher.judge(watcher.Watch("x", CAM, 0, "", [], ""), b"jpeg")["alert"]
    store.put("bed_watch", False); assert bw.private(CAM) and CAM not in guard._cams()


def test_the_model_that_looks_is_the_one_that_thinks_and_must_answer_in_full(tmp_path, monkeypatch):
    import httpx
    store.init(tmp_path / "s.db"); sent = []
    def post(url, timeout, json):
        sent.append((url, json)); return httpx.Response(200, json={"message": {"content": '{"bed": "person", "up": false}'}}, request=httpx.Request("POST", url))
    monkeypatch.setattr(local_brain.httpx, "post", post); monkeypatch.setattr(eyes, "shrink", lambda j: j); monkeypatch.setattr(cameras, "snapshot", lambda c, timeout=15: b"jpeg")
    assert bw.look(CAM) == IN
    url, body = sent[0]; assert url.startswith("http://127.0.0.1:11435") and body["format"]["required"] == ["bed", "up"] and body["options"]["num_ctx"] == local_brain.CONTEXT
