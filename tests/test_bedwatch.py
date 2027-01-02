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
    monkeypatch.setattr(cameras, "all_cameras", lambda: [CAM]); monkeypatch.setattr(cameras, "snapshot", lambda c, timeout=15: frame())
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


OUT, DARK = "Somebody has got out of bed in Nursery.", {"bed": "unsure", "up": False}


def test_getting_up_is_told_once_and_one_odd_look_isnt_enough(room):
    assert not any(run(bw.Room(), [IN, IN, UP, IN, UP, IN]))
    assert run(bw.Room(), [IN, IN, UP, UP, UP, UP, EMPTY]) == ["", "", "", OUT, "", "", ""]


def test_back_in_bed_then_up_again_is_told_again(room):
    assert [t for t in run(bw.Room(), [IN, IN, UP, UP, IN, IN, UP, UP]) if t] == [OUT] * 2


def test_nobody_in_the_room_or_not_in_bed_yet_says_nothing(room):
    assert not any(run(bw.Room(), [EMPTY] * 10 + [UP] * 10 + [EMPTY] * 10))
    assert not any(run(bw.Room(), [IN] * 5 + [EMPTY] * 50))


def test_a_bed_it_cant_make_out_in_the_dark_still_counts_after_a_while(room):
    assert not any(run(bw.Room(), [DARK] * 5 + [UP] * 2))
    assert run(bw.Room(), [DARK] * bw.SETTLED_LOOKS + [UP] * 2)[-1] == OUT


def frame(x=None, light=40, noise=4, seed=0):
    """A dark room, grainy, with somebody standing at [x]."""
    import io

    import numpy as np
    from PIL import Image
    im = light + np.random.default_rng(seed).normal(0, noise, (360, 640))
    im[200:330, 60:300] += 25                                                  # the bed
    if x is not None: im[60:330, x:x + 70] += 60
    out = io.BytesIO(); Image.fromarray(im.clip(0, 255).astype("uint8")).save(out, "JPEG"); return out.getvalue()


def test_movement_is_somebody_moving_not_grain_or_the_light():
    same = bw.squares(frame(seed=1))
    assert not bw.movement(same, bw.squares(frame(seed=2))) and not bw.movement(same, bw.squares(frame(light=70, seed=3)))
    assert bw.movement(same, bw.squares(frame(x=420, seed=4))) and bw.movement(bw.squares(frame(x=420)), bw.squares(frame(x=540)))


def test_walking_in_is_seen_straight_away_with_no_picture_sent(room, monkeypatch):
    monkeypatch.setattr(bw, "watching", lambda now=None: True)
    now = {"t": 5000.0, "x": None}; n = [0]
    monkeypatch.setattr(bw.time, "time", lambda: now["t"])
    monkeypatch.setattr(cameras, "snapshot", lambda c, timeout=15: (n.__setitem__(0, n[0] + 1), frame(now["x"], seed=n[0]))[1])
    asked = []
    for _ in range(8): asked.append(bw.once()); now["t"] += 3
    assert asked.count(True) == 2 and bw.rooms["Nursery"].in_bed and not room["sent"]      # every 10 s or so when nothing moves
    now["x"] = 420; room["says"] = json.dumps({"bed": "person", "up": True}); bw.once()
    assert room["sent"] == [("Somebody is up in Nursery, and there's still somebody in bed.", {"action": "camera_alert", "camera": "Nursery"})]
    for _ in range(5): now["t"] += 3; bw.once()
    assert len(room["sent"]) == 1
    saw = bw.lately(); assert "Told your phone" in saw[0] and any("Something moved" in x for x in saw)


def test_somebody_visits_and_then_the_bed_is_empty_too(room):
    r = bw.Room(); both = {"bed": "person", "up": True}
    got = [t for t in run(r, [IN, IN, both, both, both, UP, UP, UP]) if t]
    assert got == ["Somebody is up in Nursery, and there's still somebody in bed.", OUT]
    assert [t for t in run(r, [IN, IN, UP, UP]) if t] == [OUT]


def test_an_alert_waits_for_a_phone_that_is_off(room):
    room["online"] = False; assert not bw.tell("Nursery", "Up.", 1000.0)
    bw.deliver(1060.0); assert len(bw._waiting) == 1
    room["online"] = True; bw.deliver(1300.0); assert room["sent"][0][0].endswith(": Up.") and not bw._waiting


def test_not_being_able_to_look_is_told_once_and_nobody_else_is_asked(room, monkeypatch):
    monkeypatch.setattr(bw, "watching", lambda now=None: True)
    room["says"] = RuntimeError("off"); bw.once(); assert not room["sent"]
    bw.rooms["Nursery"].blind_since -= bw.BLIND + 1; bw.rooms["Nursery"].looked = 0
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
