import asyncio
import subprocess

import httpx
import pytest
from fastapi.testclient import TestClient

from ghost_server import access, away, camera_rtc, cameras, door_talk, store
from ghost_server.app import app

URL = "rtsp://viewer:secret@192.0.2.20:554/main"
CAM = cameras.Cam("camera.front_door", "Front Door", "ha")


@pytest.fixture
def door(tmp_path, monkeypatch):
    store.init(tmp_path / "door.db")
    store.put("camera_webrtc_enabled", True)
    store.put("camera_go2rtc_url", "http://127.0.0.1:1984")
    store.put("camera_direct_streams", "Front Door = " + URL)
    monkeypatch.setattr(door_talk, "door_camera", lambda: CAM)
    calls = []

    def relay(status=200):
        def handle(req):
            calls.append(req)
            return httpx.Response(404 if req.method == "GET" else 200 if req.method == "PATCH" else status)
        return lambda **k: httpx.Client(transport=httpx.MockTransport(handle), **k)
    door_talk._sounds.clear()
    return calls, relay


def wav(seconds=1.0):
    return subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", f"sine=440:duration={seconds}", "-ar", "16000", "-f", "wav", "pipe:1"],
                          capture_output=True, check=True).stdout


def test_a_recording_goes_to_the_doorbell_once(door):
    calls, relay = door
    seconds = door_talk.play(CAM, door_talk.to_alaw(wav()), relay())
    assert 1.4 < seconds < 1.8
    assert calls[-1].url.params["dst"] == camera_rtc.stream_name(URL)
    src = calls[-1].url.params["src"]
    assert src.startswith("http://127.0.0.1:") and "secret" not in str(calls[-1].url)
    tok = src.rsplit("/", 1)[-1]
    assert door_talk.take(tok) and door_talk.take(tok) is None


def test_refusals_say_why_and_never_show_the_camera_address(door):
    calls, relay = door
    with pytest.raises(door_talk.DoorError) as e:
        door_talk.play(CAM, b"x" * 8000, relay(500))
    assert "secret" not in str(e.value) and not door_talk._sounds
    with pytest.raises(door_talk.DoorError, match="too short"):
        door_talk.to_alaw(wav(.05))
    for bad in (b"", b"not a recording", b"x" * (door_talk.MAX_BYTES + 1)):
        with pytest.raises(door_talk.DoorError):
            door_talk.to_alaw(bad)
    store.put("camera_go2rtc_url", "http://192.0.2.9:1984")
    with pytest.raises(door_talk.DoorError, match="same machine"):
        door_talk.play(CAM, b"x" * 8000, relay())
    store.put("camera_direct_streams", "")
    with pytest.raises(door_talk.DoorError, match="direct stream"):
        door_talk.play(CAM, b"x" * 8000, relay())


def test_quick_replies_never_touch_the_automatic_one(door, monkeypatch):
    from ghost_server.tools import home
    states = [{"entity_id": "select.front_door_auto_quick_reply_message", "attributes": {"options": ["off", "Wrong"]}},
              {"entity_id": "select.front_door_play_quick_reply_message", "attributes": {"options": ["off", "Leave it by the door"]}}]
    sent = []
    monkeypatch.setattr(home, "_states", lambda: states)
    monkeypatch.setattr(home, "_req", lambda m, p, **k: sent.append((p, k["json"])) or httpx.Response(200, request=httpx.Request(m, "http://ha" + p)))
    assert door_talk.status() == {"camera": "Front Door", "talk": True, "hear": True, "replies": ["Leave it by the door"]}
    door_talk.reply("Leave it by the door")
    assert sent == [("/api/services/select/select_option", {"entity_id": "select.front_door_play_quick_reply_message", "option": "Leave it by the door"})]
    with pytest.raises(door_talk.DoorError):
        door_talk.reply("Wrong")


def test_sound_is_paced_and_starts_with_a_header():
    async def run():
        loop = asyncio.get_running_loop()
        t, got = loop.time(), [c async for c in door_talk.spoken(b"\x55" * 1600)]
        return loop.time() - t, got
    took, got = asyncio.run(run())
    assert got[0][:4] == b"RIFF" and len(got[0]) == 44 and len(b"".join(got[1:])) == 1600 + door_talk.TAIL and .6 < took < 1.2


def test_only_this_machine_collects_the_sound(door):
    tok = door_talk._keep(b"\x55" * 400)
    assert TestClient(app).get("/door-sound/" + tok).status_code == 404            # not from anywhere else
    assert door_talk.take(tok)                                                   # and it wasn't used up
    assert not away.permitted("/door-sound/" + tok, "", {})
    c = TestClient(app)
    assert all(r.status_code == 401 for r in (c.get("/api/v1/door"), c.post("/api/v1/door/talk", content=b"x"), c.post("/api/v1/door/say", json={"text": "hi"})))
    assert c.get("/cam/nope/sound/0").status_code == 410
    for route in (("POST", "/api/v1/door/talk"), ("POST", "/api/v1/door/say")):
        assert route not in access.PUBLIC_ROUTES
    assert "speak_at_door" not in access.PUBLIC_TOOLS | access.HOUSEHOLD_TOOLS


def test_the_app_answers_with_what_the_doorbell_can_do_and_who_came(door):
    from ghost_server import app as appmod
    appmod.app.dependency_overrides[appmod.device_auth] = lambda: {"id": "dev_1", "name": "Kitchen", "kind": "tablet"}
    try:
        got = TestClient(appmod.app).get("/api/v1/door").json()
        assert got["talk"] is True and got["camera"] == "Front Door" and got["hear"] is True and "replies" in got
        assert got["items"] == [] and "bells" in got
    finally:
        appmod.app.dependency_overrides.clear()


def test_no_address_is_answered_twice():
    """A second function at the same address is never reached, so it fails without a word."""
    import re
    from collections import Counter
    from pathlib import Path
    seen = Counter()
    for f in (Path(__file__).parents[1] / "ghost_server").rglob("*.py"):
        text = f.read_text(encoding="utf-8")
        prefix = re.search(r'APIRouter\([^)]*prefix="([^"]+)"', text)
        for how, path in re.findall(r'^@(?:app|router)\.(get|post|put|delete|patch)\(\s*"([^"]*)"', text, re.M):
            seen[how, (prefix[1] if prefix else "") + re.sub(r"\{(\w+)[^}]*\}", "{}", path)] += 1
    assert len(seen) > 100
    assert [k for k, n in seen.items() if n > 1] == []
