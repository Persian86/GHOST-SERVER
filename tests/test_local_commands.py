"""Commands understood without the AI or the internet."""
import asyncio
import base64

import pytest
from fastapi.testclient import TestClient

from ghost_server import access, action_feedback, chat, household, live, local_commands as lc, net, pc_speech as speech, store, tools, voice_timing
from ghost_server.tools import Ctx, home


def h(**a):
    return "home_assistant", a


@pytest.mark.parametrize("said, want", [
    ("Turn off the lounge lights.", h(action="off", target="lounge lights")),
    ("Hey Ghost, turn the lounge lights off please", h(action="off", target="lounge lights")),
    ("lights off", h(action="off", target="lights")),
    ("Can you switch on the fan?", h(action="on", target="fan")),
    ("turn on all the lights", h(action="on", target="all lights")),
    ("a bit brighter", h(action="adjust", target="", direction="brighter")),
    ("Make the lounge lights a lot dimmer", h(action="adjust", target="lounge lights", direction="dimmer", amount="a lot")),
    ("dim the kitchen lights", h(action="adjust", target="kitchen lights", direction="down")),
    ("Dim the kitchen lights to 30%.", h(action="set", target="kitchen lights", brightness="30")),
    ("set the bedroom lamp to fifty percent", h(action="set", target="bedroom lamp", brightness="50")),
    ("blinds halfway", h(action="set", target="blinds", position="halfway")),
    ("open the lounge blinds halfway", h(action="set", target="lounge blinds", position="halfway")),
    ("close the blinds", h(action="close", target="blinds")),
    ("stop the blinds", h(action="stop", target="blinds")),
    ("fan on low", h(action="set", target="fan", speed="low")),
    ("turn the bedroom fan up", h(action="adjust", target="bedroom fan", direction="up")),
    ("set the air con to 22 degrees", h(action="set", target="air con", temperature=22.0)),
    ("lock the front door", h(action="lock", target="front door")),
    ("Set a ten minute timer.", ("timer", {"action": "set", "minutes": 10.0})),
    ("set a 10 minute pasta timer", ("timer", {"action": "set", "minutes": 10.0, "label": "pasta"})),
    ("timer for an hour", ("timer", {"action": "set", "hours": 1.0})),
    ("set a timer for twenty five minutes", ("timer", {"action": "set", "minutes": 25.0})),
    ("wake me at 6:30", ("timer", {"action": "alarm", "time": "6:30am", "days": ""})),
    ("Wake me up at 7 a.m. tomorrow", ("timer", {"action": "alarm", "time": "7 am", "days": ""})),
    ("set an alarm for 6:30 am every weekday", ("timer", {"action": "alarm", "time": "6:30 am", "days": "weekdays"})),
    ("stop", ("timer", {"action": "stop"})),
    ("remind me tomorrow at 5 to call mum", ("reminder", {"action": "set", "text": "call mum", "date": "tomorrow", "time": "5"})),
    ("remind me to take the bins out at 8pm", ("reminder", {"action": "set", "text": "take the bins out", "date": "", "time": "8pm"})),
    ("remind me in half an hour to check the oven", ("reminder", {"action": "set", "text": "check the oven", "minutes": 30.0})),
    ("remind me to call the vet on Tuesday at 10am", ("reminder", {"action": "set", "text": "call the vet", "date": "on tuesday", "time": "10am"})),
    ("what time is it?", ("say", {"what": "time"})),
    ("unlock the front door", ("say", {"what": "security"})),
    ("open the garage", ("say", {"what": "security"})),
])
def test_understood(said, want):
    assert lc.parse(said) == want


@pytest.mark.parametrize("said", [
    "", "turn off the lights and lock the door", "turn off the lights in 10 minutes", "turn it off", "turn everything off",
    "turn off the lights if it's late", "don't turn off the lights", "what's the weather", "play some music", "turn the volume up",
    "why are the lights on", "tell me a story about a fan", "set the air con to 80", "remind me about the dentist",
    "open spotify and play jazz", "Thank you.", "x" * 400])
def test_not_guessed(said):
    got = lc.parse(said)
    assert got is None


@pytest.fixture
def house(monkeypatch):
    rows = [{"entity_id": "light.den", "state": "on", "attributes": {"friendly_name": "Den Lamp", "brightness": 128, "supported_color_modes": ["brightness"]}},
            {"entity_id": "cover.x", "state": "closed", "attributes": {"friendly_name": "Side Entry", "device_class": "gate"}}]
    calls = []

    def call(d, s, data):
        calls.append((s, data["entity_id"]))
        rows[0]["state"] = {"turn_off": "off", "turn_on": "on"}.get(s, rows[0]["state"])
        return 200
    monkeypatch.setattr(home, "_states", lambda: [dict(r) for r in rows])
    monkeypatch.setattr(home, "_call", call)
    monkeypatch.setattr(home, "places", lambda: {"light.den": ("Den", "")})
    monkeypatch.setattr(home, "READBACK_WAITS", (0,))
    monkeypatch.setattr(home, "_ask", lambda t: pytest.fail("a guess was passed on"))
    return calls


DEV = {"id": "d", "name": "Den tablet"}


def test_does_it_and_says_so_briefly(house):
    assert lc.run("turn off the den lights", DEV) == {"text": "Done.", "tool": "home_assistant"} and house == [("turn_off", "light.den")]


def test_never_opens_a_way_in_and_never_guesses(house):
    assert "need" in lc.run("open the side entry", DEV)["text"] or "yes" in lc.run("open the side entry", DEV)["text"]
    assert "couldn't find" in lc.run("turn off the shed lights", DEV)["text"]
    assert "check with you" in lc.run("unlock the front door", DEV)["text"]
    assert "can't help" in lc.run("what's the weather", DEV)["text"]
    assert not house


def test_opening_and_locking_need_something_that_opens_or_locks(house):
    for t in ("open the den lamp", "close the den lamp", "lock the den lamp"):
        assert "couldn't find" in lc.run(t, DEV)["text"]
    assert not house


def test_with_the_internet_up_only_certain_things_skip_the_ai(house):
    sure = lambda t: lc.run(t, DEV, only_sure=True)
    assert sure("turn off the den lights")["text"] == "Done."
    for t in ("open the side entry", "turn off the shed lights", "unlock the front door", "what's the weather", "brighter",
              "stop", "remind me at 5pm to call Mum"):
        assert sure(t) is None
    assert house == [("turn_off", "light.den")]


def test_typed_chat_works_with_the_internet_down(house, monkeypatch):
    monkeypatch.setattr(net, "up", lambda: False)
    monkeypatch.setattr("ghost_server.tools.brain.claude", lambda **k: pytest.fail("asked the AI"))
    assert chat.reply(DEV, "turn off the den lights")["text"] == "Done."
    assert "can't help" in chat.reply(DEV, "write me a poem")["text"]


def test_session_says_at_once_when_the_internet_is_down(monkeypatch):
    monkeypatch.setitem(store.DEFAULTS, "gemini_api_key", "x")
    monkeypatch.setattr(live, "_mint", lambda k: pytest.fail("waited on Google"))
    monkeypatch.setattr(net, "up", lambda: False)
    monkeypatch.setattr(live, "_usable_key", lambda: "x")
    out = live.credentials()
    assert "token" not in out and out.get("error")


def test_one_dropped_check_is_not_an_outage(monkeypatch):
    monkeypatch.setattr(net, "_state", {"up": True, "misses": 0, "since": 0.0})
    answers = {"v": False}
    monkeypatch.setattr(net, "_reach", lambda h, p: answers["v"])
    assert net.check() is True
    assert net.check() is False
    answers["v"] = True
    assert net.check() is True


# ── the whole path, with a pretend Whisper and Piper ─────────────────────────
class Pretend:
    """Speaks just enough of the Wyoming protocol."""
    heard, fail = "turn off the den lights", False

    async def __call__(self, reader, writer):
        got = b""
        while True:
            try:
                kind, data, audio = await speech._event(reader)
            except (ConnectionError, asyncio.IncompleteReadError):
                break
            got += audio
            if kind == "audio-stop":
                Pretend.got = got
                writer.write(speech.encode("transcript", {"text": Pretend.heard}))
            elif kind == "synthesize":
                fmt = {"rate": 8000, "width": 2, "channels": 1}
                writer.write(speech.encode("audio-start", fmt) + speech.encode("audio-chunk", fmt, b"\1\0" * 800) + speech.encode("audio-stop"))
            elif kind == "describe":
                writer.write(speech.encode("info"))
            await writer.drain()
        writer.close()


def talk(coro_fn):
    async def go():
        srv = await asyncio.start_server(Pretend(), "127.0.0.1", 0)
        port = srv.sockets[0].getsockname()[1]
        keep = {k: store.DEFAULTS[k] for k in ("whisper_url", "piper_url")}
        store.DEFAULTS.update(whisper_url=f"127.0.0.1:{port}", piper_url=f"tcp://127.0.0.1:{port}")
        try:
            return await coro_fn()
        finally:
            store.DEFAULTS.update(keep)
            srv.close()
    return asyncio.run(go())


def test_hears_and_speaks_through_the_pc():
    pcm = b"\5\0" * 16000
    assert talk(lambda: speech.transcribe(pcm)) == Pretend.heard and Pretend.got == pcm
    assert len(talk(lambda: speech.speak("Done."))) == 3200            # 0.1 s, brought up to 16 kHz
    assert talk(speech.probe) == {"whisper": "ok", "piper": "ok"}


@pytest.fixture
def client(monkeypatch):
    from ghost_server import app as appmod
    from ghost_server.auth import device_auth
    appmod.app.dependency_overrides[device_auth] = lambda: dict(DEV, kind="tablet")
    yield TestClient(appmod.app)
    appmod.app.dependency_overrides.pop(device_auth, None)


def test_a_spoken_command_end_to_end(client, house, monkeypatch):
    async def hear(pcm):
        return "Turn off the den lights."

    async def say(text):
        return b"\1\0" * 10
    monkeypatch.setattr(speech, "transcribe", hear)
    monkeypatch.setattr(speech, "speak", say)
    r = client.post("/api/v1/local/command", content=b"\0\0" * 8000).json()
    assert (r["heard"], r["text"], base64.b64decode(r["audio"])) == ("Turn off the den lights.", "Done.", b"\1\0" * 10)
    assert house == [("turn_off", "light.den")]
    assert client.post("/api/v1/local/command", content=b"").status_code == 400
    assert client.post("/api/v1/local/command", content=b"\0" * 600_000).status_code == 413

    async def gone(pcm):
        raise ConnectionError
    monkeypatch.setattr(speech, "transcribe", gone)
    r = client.post("/api/v1/local/command", content=b"\0\0" * 8000)
    assert r.status_code == 503 and "Whisper" in r.json()["detail"]


def test_child_devices_cannot_use_it():
    assert ("POST", "/api/v1/local/command") not in access.PUBLIC_ROUTES


def test_timing_keeps_times_only(client):
    client.post("/api/v1/voice-timing", json={"reply_ms": 900, "connect_ms": 400, "text": "private"})
    client.post("/api/v1/voice-timing", json={"reply_ms": 1500})
    for bad in ({"reply_ms": -1}, {"reply_ms": "x"}, {"reply_ms": True}, {"reply_ms": 9e9}):
        assert client.post("/api/v1/voice-timing", json=bad).json()["saved"] == 0
    d = [x for x in voice_timing.report()["devices"]][0]
    assert (d["count"], d["reply"], d["reply_slow"], d["connect"]) == (2, 900, 1500, 400)


def test_looking_back_stays_on_this_device():
    import time
    old = time.time() - 3 * 86400
    store.x("DELETE FROM turns WHERE device_id IN ('pa','pb')")
    for did, role, text, at in (("pa", "user", "Why is the porch light flickering?", old), ("pa", "assistant", "It may be the globe.", old + 5),
                                ("pa", "user", "Play jazz", old + 4000), ("pb", "user", "porch light secret", old),
                                ("pa", "user", "what did I ask about the porch light", time.time())):
        store.x("INSERT INTO turns (device_id, role, text, at) VALUES (?,?,?,?)", (did, role, text, at))
    look = lambda **a: tools.run("past_conversations", a, Ctx("pa", "pa", "live"))
    out = look(words="porch lights")
    assert "flickering" in out and "globe" in out and "secret" not in out and "jazz" not in out and "what did I ask" not in out
    assert "Nothing in the last 1 days" in look(words="porch light", days=1)
    assert "Nothing" in look(words="100%_") and "jazz" in look()
