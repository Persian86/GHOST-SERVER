"""Camera pictures described on this PC, with Gemini and Claude behind it."""
import io
import json
from types import SimpleNamespace as NS

import httpx
import pytest
from PIL import Image

from ghost_server import cameras, door, eyes, guard, health, spare, store, watcher
from ghost_server.tools import brain

CAM = cameras.Cam("camera.porch", "Porch", "ha")


def jpeg(w=640, h=360):
    b = io.BytesIO(); Image.new("RGB", (w, h), "red").save(b, "JPEG"); return b.getvalue()


@pytest.fixture
def pc(tmp_path, monkeypatch):
    store.init(tmp_path / "e.db"); store.put("local_eyes", True); store.put("gemini_api_key", "g")
    eyes._rest_until = 0.0; eyes.last.update(by="", error=""); eyes._sun.update(at=float("inf"), up=True)
    f = NS(sent=[], says="Two adults in dark coats.", fail=None, cloud=[], gemini=True)

    def post(url, json, timeout):
        f.sent.append((url, json, timeout))
        if f.fail: raise f.fail
        return httpx.Response(200, json={"message": {"content": f.says}}, request=httpx.Request("POST", url))
    monkeypatch.setattr(eyes.httpx, "post", post)

    def gem(messages, fast, n):
        if not f.gemini: raise RuntimeError("no")
        f.cloud.append("gemini"); return "From Gemini."
    monkeypatch.setattr(spare, "ask", gem)
    monkeypatch.setattr(brain, "claude", lambda **k: NS(complete=lambda m, **kw: (f.cloud.append("claude"), ("From Claude.", []))[1]))
    f.near = False; monkeypatch.setattr(door, "somebody", lambda j: f.near)
    yield f
    eyes._rest_until = 0.0; eyes.last.update(by="", error="")


def test_the_front_door_is_described_here_and_guard_by_gemini(pc):
    assert door.describe_visitor(jpeg(), CAM) == pc.says and not pc.cloud and pc.sent[0][0].startswith("http://127.0.0.1:")
    assert "courier" not in pc.sent[0][1]["messages"][0]["content"]            # it would repeat it
    assert guard.describe(jpeg()) == "From Gemini" and len(pc.sent) == 1


def test_gemini_has_the_nights(pc):
    eyes._sun["up"] = False; assert door.describe_visitor(jpeg(), CAM) == "From Gemini." and not pc.sent
    watcher.judge(watch(), jpeg()); assert not pc.sent and pc.cloud == ["gemini", "gemini"]
    store.put("local_eyes_night", True); assert door.describe_visitor(jpeg(), CAM) == pc.says


@pytest.mark.parametrize("state,up", [({"state": "above_horizon", "attributes": {"elevation": 40}}, True), ({"state": "above_horizon", "attributes": {"elevation": 1.5}}, False),
                                      ({"state": "below_horizon", "attributes": {}}, False)])
def test_day_and_night_come_from_the_sun(monkeypatch, state, up):
    from ghost_server.tools import home
    monkeypatch.setattr(home, "_req", lambda *a: NS(json=lambda: state)); eyes._sun["at"] = -1e9
    assert eyes.daytime() is up


def test_off_means_claude_as_before(pc):
    store.put("local_eyes", False); assert door.describe_visitor(jpeg(), CAM) == "From Claude." and not pc.sent and pc.cloud == ["claude"]


def test_gemini_then_claude_when_it_fails_and_then_it_rests(pc):
    pc.fail = httpx.ReadTimeout("slow"); assert door.describe_visitor(jpeg(), CAM) == "From Gemini." and "12 seconds" in eyes.last["error"]
    pc.gemini = False; assert door.describe_visitor(jpeg(), CAM) == "From Claude." and len(pc.sent) == 1        # not asked again yet
    assert not health.check_eyes()[0]["ok"]
    pc.fail = None; assert eyes.warm() and door.describe_visitor(jpeg(), CAM) == pc.says and health.check_eyes()[0]["ok"]


def watch(is_door=True): return watcher.Watch("x", CAM, 9e12, "people", [], "door", door=is_door)


def test_the_door_watch_and_a_second_opinion_on_danger(pc):
    pc.says = json.dumps({"alert": True, "urgent": False, "summary": "A person is holding a box."})
    assert watcher.judge(watch(), jpeg()) == {"alert": True, "urgent": False, "summary": "A person is holding a box."} and not pc.cloud
    for bad in (json.dumps({"alert": True, "urgent": True, "summary": "Fire!"}), "not json", '{"alert": true}', '{"alert": "yes"}', "[]"):
        pc.cloud.clear(); pc.says = bad; watcher.judge(watch(), jpeg()); assert pc.cloud == ["gemini"], bad
    pc.sent.clear(); pc.cloud.clear(); watcher.judge(watch(False), jpeg()); assert not pc.sent and pc.cloud == ["claude"]


def test_big_pictures_are_made_smaller():
    assert Image.open(io.BytesIO(eyes.shrink(jpeg(3840, 2160)))).size == (1280, 720)
    small = jpeg(); assert eyes.shrink(small) is small


def test_compare(pc, tmp_path, monkeypatch):
    p = tmp_path / "v.jpg"; p.write_bytes(jpeg()); link = "/files/" + store.add_file("v.jpg", p)
    monkeypatch.setattr(door, "history", lambda n=8: [{"at": 5.0, "picture": ""}, {"at": 6.0, "picture": link}])
    r = eyes.compare(); assert len(r) == 1 and r[0]["here"] == pc.says and r[0]["cloud"] == "From Gemini."
    pc.fail = httpx.ConnectError("no"); assert "isn't running" in eyes.compare()[0]["here"]


def test_no_ai_is_offered_nobody_when_the_detector_sees_somebody(pc):
    assert "can't see anyone" in door.visitor_prompts(b"", CAM)[1]
    pc.near = True; assert all("see anyone" not in p for p in door.visitor_prompts(b"", CAM)); door.describe_visitor(jpeg(), CAM)
    assert "There is someone" in pc.sent[-1][1]["messages"][0]["content"]


def run_once(monkeypatch, verdict, last=0.0, there=0.0):
    w = watch(); w.last_alert = last; w.somebody_at = there; w.background = [0.0] * 3456 + [255.0] * 3456; said = []
    monkeypatch.setattr(cameras, "snapshot", lambda c, timeout=12: (w.stop.set(), jpeg())[1])
    monkeypatch.setattr(watcher, "judge", lambda *a: verdict); monkeypatch.setattr(watcher, "alert", lambda w, s, j, urgent=False: said.append(s))
    watcher._run(w); return said


def test_a_visitor_the_ai_missed_is_still_announced(pc, monkeypatch):
    import time
    nothing = {"alert": False, "urgent": False, "summary": ""}
    assert run_once(monkeypatch, nothing) == []                                  # really nobody there
    pc.near = True; assert run_once(monkeypatch, nothing)[0].endswith("Two adults in dark coats.")
    assert run_once(monkeypatch, nothing, time.time() - 120) == []               # the same visitor, still waiting
    assert run_once(monkeypatch, {"alert": True, "urgent": False, "summary": "A courier."}) == ["A courier."]
    assert run_once(monkeypatch, nothing, time.time() - 900, time.time() - 60) == []        # gardening by the door for a quarter of an hour
    assert run_once(monkeypatch, nothing, time.time() - 900, time.time() - 600)             # gone, and somebody new


def test_being_busy_with_another_picture_is_not_a_failure(pc, monkeypatch):
    monkeypatch.setattr(eyes, "WAIT", .1)
    with eyes._one:
        assert eyes.look(jpeg(), "Who?", 80) == "From Gemini."
    assert not eyes.last["error"] and eyes.look(jpeg(), "Who?", 80) == pc.says        # straight back to this PC


def test_every_camera_here_and_never_gemini(tmp_path, monkeypatch):
    from ghost_server import eyes, spare, store
    from ghost_server.tools import brain
    store.init(tmp_path / "e.db"); store.put("local_eyes", True); store.put("local_eyes_all", True)
    monkeypatch.setattr(eyes, "daytime", lambda: False); monkeypatch.setattr(eyes, "_rest_until", 0.0)
    monkeypatch.setattr(spare, "ready", lambda: True); monkeypatch.setattr(spare, "ask", lambda *a: (_ for _ in ()).throw(AssertionError("Gemini was asked")))
    monkeypatch.setattr(eyes, "ask_local", lambda *a, **k: "a man in a red cap")
    assert eyes.look(b"x", "who?", 60, here=False) == "a man in a red cap"
    def down(*a, **k): raise RuntimeError("down")
    monkeypatch.setattr(eyes, "ask_local", down)
    monkeypatch.setattr(brain, "claude", lambda **k: type("C", (), {"complete": lambda self, m, **kw: ("Claude saw", [])})())
    assert eyes.look(b"x", "who?", 60, here=False) == "Claude saw"


def test_missing_somebody_asks_the_next_one(tmp_path, monkeypatch):
    """It said "I can't see anyone" of a courier a detector had already found."""
    from ghost_server import eyes, store
    store.init(tmp_path / "e.db"); store.put("local_eyes", True); store.put("local_eyes_night", True)
    monkeypatch.setattr(eyes, "_rest_until", 0.0); monkeypatch.setattr(eyes, "cloud", lambda *a, **k: "a courier")
    for said, used in (("I can't see anyone.", "a courier"), ("There is no one visible.", "a courier"), ("Nobody is there.", "a courier"),
                       ("One adult in a black shirt, carrying nothing.", None), ("A man in a red cap with nothing in his hands.", None)):
        monkeypatch.setattr(eyes, "ask_local", lambda *a, _s=said, **k: _s)
        assert eyes.look(b"x", "who?", 60) == (used or said)


def test_quiet_connections_outlast_the_apps():
    import inspect, re
    from ghost_server import app
    src = inspect.getsource(app)
    assert int(re.search(r"KEEP_OPEN = (\d+)", src)[1]) > 300 and src.count("timeout_keep_alive=KEEP_OPEN") == src.count("uvicorn.Config(")


def test_gemini_can_have_every_outside_camera(pc):
    store.put("local_eyes_door", False)
    assert door.describe_visitor(jpeg(), CAM) == "From Gemini." and not pc.sent and pc.cloud == ["gemini"]


def test_the_small_model_is_unloaded_when_gemini_has_every_camera(pc):
    store.put("local_eyes_door", False); assert not eyes.needed() and not health.check_eyes()
    eyes.unload(); assert pc.sent[-1][1]["keep_alive"] == 0
    store.put("local_eyes_all", True); assert eyes.needed() and eyes.its_turn()
