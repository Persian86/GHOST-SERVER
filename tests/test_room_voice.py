import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace as NS

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ghost_server import room_voice as voice


def test_resampler_is_invariant_to_cloud_packet_boundaries():
    source = (np.sin(np.arange(24001) * 0.04) * 20000).astype("<i2").tobytes()
    expected = voice.PCM16k().feed(source)
    for packet_samples in (1, 17, 320, 1024):
        resampler = voice.PCM16k()
        result = b"".join(resampler.feed(source[i:i+packet_samples*2])
                          for i in range(0, len(source), packet_samples*2))
        assert result == expected
    assert len(expected) == 16000 * 2


@pytest.mark.parametrize("data,total,elapsed", [(b"a",0,1), (b"a"*4098,0,1),
    (b"",0,1), (b"aa",640000,30), (b"a"*4096,8192,0)])
def test_invalid_and_unbounded_microphone_frames_are_rejected(data,total,elapsed):
    with pytest.raises(ValueError): voice.check_pcm(data,total,elapsed)


@pytest.mark.parametrize("row", [None, {"id":"room","revoked":1,"approved":1},
    {"id":"room","revoked":0,"approved":0}])
def test_unpaired_revoked_and_unapproved_cannot_open_cloud_session(row):
    with pytest.raises(PermissionError): voice.policy(row)


def setup(monkeypatch):
    row = {"id":"room", "name":"Kitchen Ghost", "kind":"room", "revoked":0, "approved":1}
    settings = {"gemini_api_key":"private-cloud-secret", "gemini_live_model":"test-model", "gemini_voice":"Fenrir"}
    monkeypatch.setattr(voice.store,"get",lambda key:settings.get(key))
    monkeypatch.setattr(voice.store,"device",lambda did:row)
    monkeypatch.setattr(voice.access,"role",lambda did:"adult")
    monkeypatch.setattr(voice.access,"check_route",lambda *args:None)
    monkeypatch.setattr(voice.tools,"declarations",lambda *args:[])
    monkeypatch.setattr(voice.prompt,"build",lambda row,earlier=False:"Ghost in the kitchen")
    return row, settings


class Socket:
    def __init__(self):
        self.messages=[];self.queue=asyncio.Queue();self.closed=[]
    async def send_json(self, message): self.messages.append(message)
    async def send_bytes(self, data): self.messages.append(data)
    async def close(self, **kwargs): self.closed.append(kwargs)
    async def receive(self): return await self.queue.get()


class Cloud:
    def __init__(self, socket):
        self.socket=socket;self.end=asyncio.Event();self.closed=False;self.input=[];self.config=None
        self.aio=NS(live=NS(connect=self.connect),aclose=self.close)
    async def close(self): self.closed=True
    def connect(self, **kwargs): self.config=kwargs;return self
    async def __aenter__(self): return self
    async def __aexit__(self,*args): pass
    async def send_realtime_input(self, **kwargs):
        self.input.append(kwargs)
        if "activity_start" in kwargs:
            await self.socket.queue.put({"type":"websocket.receive","bytes":bytes(640)})
            await self.socket.queue.put({"type":"websocket.receive","text":'{"type":"stop"}'})
        if "activity_end" in kwargs: self.end.set()
    async def receive(self):
        await self.end.wait()
        yield NS(data=bytes(960),tool_call=None,server_content=None)
        yield NS(data=None,tool_call=None,server_content=NS(input_transcription=NS(text="Hello"),
            output_transcription=NS(text="Hi there"),turn_complete=True))


def test_real_protocol_order_pcm_and_credentials_stay_server_side(monkeypatch):
    row, settings=setup(monkeypatch);turns=[]
    monkeypatch.setattr(voice.store,"add_turn",lambda *args:turns.append(args))
    async def run():
        ws=Socket();cloud=Cloud(ws);credentials=[]
        def factory(**kwargs): credentials.append(kwargs);return cloud
        await voice.serve(ws,row,lambda row:None,client_factory=factory)
        assert [m["type"] for m in ws.messages if isinstance(m,dict)] == ["ready","thinking","speaking","done"]
        assert any(isinstance(m,bytes) and len(m)>0 for m in ws.messages)
        assert "private-cloud-secret" not in repr(ws.messages)
        assert credentials[0]["api_key"] == settings["gemini_api_key"]
        assert cloud.closed and row["id"] not in voice._active
        assert cloud.config["config"].realtime_input_config.automatic_activity_detection.disabled
    asyncio.run(run())
    assert turns == [("room","user","Hello"),("room","assistant","Hi there")]


def test_disconnect_cancels_cloud_session_and_releases_slot(monkeypatch):
    row,_=setup(monkeypatch)
    async def run():
        ws=Socket();cloud=Cloud(ws)
        async def start(**kwargs):
            await ws.queue.put({"type":"websocket.disconnect"})
        cloud.send_realtime_input=start
        await voice.serve(ws,row,lambda row:None,client_factory=lambda **kwargs:cloud)
        assert cloud.closed and "room" not in voice._active
    asyncio.run(run())


def test_provider_exception_is_redacted_and_slot_released(monkeypatch):
    row,_=setup(monkeypatch)
    async def run():
        ws=Socket()
        def factory(**kwargs): raise RuntimeError("private-cloud-secret")
        await voice.serve(ws,row,lambda row:None,client_factory=factory)
        assert "private-cloud-secret" not in repr(ws.messages)
        assert ws.messages[-1]["type"]=="error" and "room" not in voice._active
    asyncio.run(run())


def test_duplicate_session_does_not_contact_cloud(monkeypatch):
    row,_=setup(monkeypatch)
    async def run():
        ws=Socket();voice._active.add("room")
        try:
            await voice.serve(ws,row,lambda row:None,client_factory=lambda **kwargs:pytest.fail("cloud opened"))
            assert ws.closed[0]["code"]==4429
        finally: voice._active.discard("room")
    asyncio.run(run())


def test_revocation_during_reply_closes_before_audio_or_transcript(monkeypatch):
    row,_=setup(monkeypatch)
    monkeypatch.setattr(voice.store,"add_turn",lambda *args:pytest.fail("revoked transcript saved"))
    async def run():
        ws=Socket();cloud=Cloud(ws)
        async def receive():
            await cloud.end.wait()
            row["revoked"]=1
            yield NS(data=bytes(960),tool_call=None,server_content=None)
        cloud.receive=receive
        await voice.serve(ws,row,lambda row:None,client_factory=lambda **kwargs:cloud)
        assert not any(isinstance(m,bytes) for m in ws.messages)
        assert any(c.get("code")==4403 for c in ws.closed)
        assert cloud.closed and "room" not in voice._active
    asyncio.run(run())


def test_model_cannot_invoke_a_tool_not_offered_to_this_device(monkeypatch):
    row,_=setup(monkeypatch)
    monkeypatch.setattr(voice.tools,"run",lambda *args:pytest.fail("unoffered tool executed"))
    async def run():
        ws=Socket();cloud=Cloud(ws)
        async def receive():
            await cloud.end.wait()
            yield NS(data=None,tool_call=NS(function_calls=[NS(id="1",name="delete_private_files",args={})]),server_content=None)
        cloud.receive=receive
        await voice.serve(ws,row,lambda row:None,client_factory=lambda **kwargs:cloud)
        assert any(c.get("code")==4403 for c in ws.closed)
        assert cloud.closed and "room" not in voice._active
    asyncio.run(run())


def test_timeout_closes_cloud_and_releases_capacity(monkeypatch):
    row,_=setup(monkeypatch)
    monkeypatch.setattr(voice,"MAX_SESSION_SECONDS",0.02)
    async def run():
        ws=Socket();cloud=Cloud(ws)
        async def send(**kwargs): pass
        cloud.send_realtime_input=send
        await voice.serve(ws,row,lambda row:None,client_factory=lambda **kwargs:cloud)
        assert ws.messages[-1]["type"]=="error"
        assert cloud.closed and "room" not in voice._active
    asyncio.run(run())


def test_websocket_does_not_accept_a_device_key_in_the_url(monkeypatch):
    from fastapi.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect
    from ghost_server.app import app
    _,_=setup(monkeypatch)
    seen=[]
    monkeypatch.setattr(voice.store,"device_by_key",lambda key:seen.append(key))
    with pytest.raises(WebSocketDisconnect) as err:
        with TestClient(app).websocket_connect("/api/v1/room-voice?key=private-device-key") as ws:
            ws.receive_json()
    assert seen==[""] and err.value.code==4401


class ConversationCloud(Cloud):
    def __init__(self, socket):
        super().__init__(socket)
        self.ends = asyncio.Queue()
        self.number = 0

    async def send_realtime_input(self, **kwargs):
        self.input.append(kwargs)
        if "activity_start" in kwargs:
            await self.socket.queue.put({"type": "websocket.receive", "bytes": bytes(640)})
            await self.socket.queue.put({"type": "websocket.receive", "text": '{"type":"stop"}'})
        if "activity_end" in kwargs:
            self.number += 1
            await self.ends.put(self.number)

    async def receive(self):
        number = await self.ends.get()
        yield NS(data=bytes(960), tool_call=None, server_content=None)
        yield NS(data=None, tool_call=None, server_content=NS(
            input_transcription=NS(text=f"Question {number}"),
            output_transcription=NS(text=f"Answer {number}"), turn_complete=True))


def test_follow_up_reuses_provider_session_and_separates_transcripts_and_limits(monkeypatch):
    row, _ = setup(monkeypatch)
    turns, totals = [], []
    monkeypatch.setattr(voice.store, "add_turn", lambda *args: turns.append(args))
    check = voice.check_pcm
    def checked(data, total, elapsed):
        totals.append(total)
        return check(data, total, elapsed)
    monkeypatch.setattr(voice, "check_pcm", checked)
    async def run():
        ws = Socket()
        original_send = ws.send_json
        completed = 0
        async def send(message):
            nonlocal completed
            await original_send(message)
            if message["type"] == "done":
                completed += 1
                await ws.queue.put({"type": "websocket.receive", "text": json.dumps(
                    {"type": "start" if completed == 1 else "cancel"})})
        ws.send_json = send
        cloud = ConversationCloud(ws)
        creations = []
        def factory(**kwargs): creations.append(1); return cloud
        await voice.serve(ws, row, lambda row: None, client_factory=factory, continuous=True)
        events = [m for m in ws.messages if isinstance(m, dict)]
        assert len(creations) == 1
        assert [m["type"] for m in events] == ["ready", "thinking", "speaking", "done"] * 2
        assert all(m["continuous"] for m in events if m["type"] == "ready")
        assert sum("activity_start" in m for m in cloud.input) == 2
        assert cloud.closed and "room" not in voice._active
    asyncio.run(run())
    assert totals == [0, 0]
    assert turns == [("room", "user", "Question 1"), ("room", "assistant", "Answer 1"),
                     ("room", "user", "Question 2"), ("room", "assistant", "Answer 2")]


def test_follow_up_rechecks_revocation_before_starting_another_turn(monkeypatch):
    row, _ = setup(monkeypatch)
    monkeypatch.setattr(voice.store, "add_turn", lambda *args: None)
    async def run():
        ws = Socket()
        original_send = ws.send_json
        async def send(message):
            await original_send(message)
            if message["type"] == "done":
                row["revoked"] = 1
                await ws.queue.put({"type": "websocket.receive", "text": '{"type":"start"}'})
        ws.send_json = send
        cloud = ConversationCloud(ws)
        await voice.serve(ws, row, lambda row: None, client_factory=lambda **kwargs: cloud, continuous=True)
        assert sum("activity_start" in m for m in cloud.input) == 1
        assert any(c.get("code") == 4403 for c in ws.closed)
        assert cloud.closed and "room" not in voice._active
    asyncio.run(run())


def test_conversation_turn_cap_ends_without_another_recording(monkeypatch):
    row, _ = setup(monkeypatch)
    monkeypatch.setattr(voice, "MAX_CONVERSATION_TURNS", 1)
    monkeypatch.setattr(voice.store, "add_turn", lambda *args: None)
    async def run():
        ws = Socket(); cloud = ConversationCloud(ws)
        await voice.serve(ws, row, lambda row: None, client_factory=lambda **kwargs: cloud, continuous=True)
        done = [m for m in ws.messages if isinstance(m, dict) and m["type"] == "done"]
        assert done == [{"type": "done", "follow_up": False}]
        assert cloud.closed and "room" not in voice._active
    asyncio.run(run())


def test_legacy_session_rejects_follow_up_start_control(monkeypatch):
    row, _ = setup(monkeypatch)
    async def run():
        ws = Socket(); cloud = Cloud(ws)
        async def send(**kwargs):
            await ws.queue.put({"type": "websocket.receive", "text": '{"type":"start"}'})
        cloud.send_realtime_input = send
        await voice.serve(ws, row, lambda row: None, client_factory=lambda **kwargs: cloud)
        assert any(c.get("code") == 4400 for c in ws.closed)
        assert cloud.closed and "room" not in voice._active
    asyncio.run(run())


def test_cancel_of_silent_follow_up_does_not_generate_another_reply(monkeypatch):
    row, _ = setup(monkeypatch)
    saved = []
    monkeypatch.setattr(voice.store, "add_turn", lambda *args: saved.append(args))
    async def run():
        ws = Socket(); cloud = ConversationCloud(ws)
        original_send = ws.send_json
        original_input = cloud.send_realtime_input
        async def send(message):
            await original_send(message)
            if message["type"] == "done":
                await ws.queue.put({"type": "websocket.receive", "text": '{"type":"start"}'})
        async def provider_input(**kwargs):
            if "activity_start" in kwargs and cloud.number == 1:
                cloud.input.append(kwargs)
                await ws.queue.put({"type": "websocket.receive", "text": '{"type":"cancel"}'})
            else:
                await original_input(**kwargs)
        ws.send_json = send; cloud.send_realtime_input = provider_input
        await voice.serve(ws, row, lambda row: None, client_factory=lambda **kwargs: cloud, continuous=True)
        assert cloud.number == 1
        assert cloud.closed and "room" not in voice._active
    asyncio.run(run())
    assert len(saved) == 2


@pytest.mark.parametrize("kind", ["tool", "audio", "done"])
def test_provider_cannot_act_between_follow_up_questions(monkeypatch, kind):
    row, _ = setup(monkeypatch)
    monkeypatch.setattr(voice.store, "add_turn", lambda *args: None)
    monkeypatch.setattr(voice.tools, "declarations", lambda *args: [{"name": "weather", "parameters": {"type": "OBJECT"}}])
    monkeypatch.setattr(voice.access, "tool_allowed", lambda *args: True)
    monkeypatch.setattr(voice.tools, "run", lambda *args: pytest.fail("tool ran without another question"))
    async def run():
        ws = Socket(); cloud = ConversationCloud(ws)
        original_receive = cloud.receive
        received = 0
        async def receive():
            nonlocal received
            received += 1
            if received == 1:
                async for message in original_receive(): yield message
            else:
                yield NS(data=bytes(960) if kind == "audio" else None,
                         server_content=NS(input_transcription=None, output_transcription=None,
                                           turn_complete=True) if kind == "done" else None,
                         tool_call=NS(function_calls=[NS(id="1", name="weather", args={})]) if kind == "tool" else None)
        cloud.receive = receive
        await voice.serve(ws, row, lambda row: None, client_factory=lambda **kwargs: cloud, continuous=True)
        assert any(c.get("code") == 4400 for c in ws.closed)
        assert cloud.closed and "room" not in voice._active
    asyncio.run(run())


@pytest.mark.parametrize("heard,over", [("", True), ("   ", True), ("Thanks!", True),
    ("No, that's all.", True), ("Thank you Ghost", True), ("Bye", True), ("Goodnight Ghost", True),
    ("Ok thanks Ghost, that's all", True), ("Cheers mate", True), ("Nah I'm good", True),
    ("That'll be all for now, thanks", True), ("Thanks heaps, see ya", True),
    ("Good night", True), ("That's it", True),
    ("Turn off the kitchen lights", False), ("Thanks, now turn off the lights", False),
    ("No I mean the bedroom", False), ("What's the weather tonight", False),
    ("Good morning", False), ("Yes please", False), ("Is the door locked", False)])
def test_conversation_ends_on_silence_or_a_closer(heard, over):
    assert voice.conversation_over(heard) is over


def test_follow_up_that_heard_nothing_ends_the_conversation(monkeypatch):
    row, _ = setup(monkeypatch)
    monkeypatch.setattr(voice.store, "add_turn", lambda *args: None)

    class Silent(ConversationCloud):
        async def receive(self):
            await self.ends.get()
            yield NS(data=bytes(960), tool_call=None, server_content=None)
            yield NS(data=None, tool_call=None, server_content=NS(
                input_transcription=None, output_transcription=NS(text="Hmm?"), turn_complete=True))

    async def run():
        ws = Socket(); cloud = Silent(ws)
        await voice.serve(ws, row, lambda row: None, client_factory=lambda **kwargs: cloud, continuous=True)
        done = [m for m in ws.messages if isinstance(m, dict) and m["type"] == "done"]
        assert done == [{"type": "done", "follow_up": False}]
    asyncio.run(run())


def test_long_reply_is_not_cut_off_by_the_between_turns_wait(monkeypatch):
    """A long answer streams while the device stays silent; that silence must
    be judged by the reply wait, not the shorter between-turns wait."""
    row, _ = setup(monkeypatch)
    monkeypatch.setattr(voice.store, "add_turn", lambda *args: None)
    monkeypatch.setattr(voice, "BETWEEN_TURNS_WAIT_SECONDS", 0.1)
    monkeypatch.setattr(voice, "REPLY_WAIT_SECONDS", 5)

    class SlowCloud(Cloud):
        async def receive(self):
            await self.end.wait()
            for _ in range(4):                       # ~0.4 s of streaming reply
                await asyncio.sleep(0.1)
                yield NS(data=bytes(960), tool_call=None, server_content=None)
            yield NS(data=None, tool_call=None, server_content=NS(
                input_transcription=NS(text="Count to a hundred"),
                output_transcription=NS(text="One, two, three"), turn_complete=True))

    async def run():
        ws = Socket(); cloud = SlowCloud(ws)
        await voice.serve(ws, row, lambda row: None, client_factory=lambda **kwargs: cloud)
        kinds = [m["type"] for m in ws.messages if isinstance(m, dict)]
        assert "error" not in kinds and kinds[-1] == "done"
    asyncio.run(run())


def test_reply_audio_cap_allows_long_answers():
    assert voice.MAX_REPLY_AUDIO_SECONDS >= 120


def test_weather_card_is_small_and_complete():
    from ghost_server import cards
    data = {"city": "Richmond", "temp": 21, "desc": "Partly cloudy", "is_day": True,
            "days": [{"date": "2026-11-21", "max": 24, "min": 13, "desc": "Light rain", "rain": 60},
                     {"date": "2026-11-22", "max": 27, "min": 15, "desc": "Clear", "rain": 5},
                     {"date": "2026-11-23", "max": 19, "min": 11, "desc": "Thunderstorm", "rain": None},
                     {"date": "2026-11-24", "max": 20, "min": 10, "desc": "Clear", "rain": 0}]}
    card = cards.weather_card(data)
    assert card["kind"] == "weather" and card["temp"] == 21 and card["city"] == "Richmond"
    assert card["days"][0] == ["Sat", 24, 13, "Light rain", 60] and card["days"][2][4] == -1
    assert len(card["days"]) == 3
    assert len(json.dumps(card).encode()) <= cards.MAX_CARD_BYTES
    huge = dict(data, city="X" * 400, desc="Y" * 400)
    assert len(json.dumps(cards.weather_card(huge)).encode()) <= cards.MAX_CARD_BYTES
    assert cards.weather_card(None) is None


def test_weather_tool_sends_a_card_to_continuous_screens(monkeypatch):
    row, _ = setup(monkeypatch)
    monkeypatch.setattr(voice.store, "add_turn", lambda *args: None)
    monkeypatch.setattr(voice.tools, "declarations", lambda *args: [{"name": "weather"}])
    monkeypatch.setattr(voice.tools, "run", lambda name, args, ctx: "21 and partly cloudy")
    monkeypatch.setattr(voice.cards, "for_tool", lambda name, args, city: {
        "type": "card", "kind": "weather", "city": "Richmond", "temp": 21, "desc": "Sunny", "day": True, "days": []})

    class WeatherCloud(ConversationCloud):
        async def receive(self):
            await self.ends.get()
            yield NS(data=None, tool_call=NS(function_calls=[NS(id="w1", name="weather", args={})]), server_content=None)
            await asyncio.sleep(0.05)
            yield NS(data=bytes(960), tool_call=None, server_content=None)
            yield NS(data=None, tool_call=None, server_content=NS(
                input_transcription=NS(text="What's the weather"),
                output_transcription=NS(text="Sunny"), turn_complete=True))
        async def send_tool_response(self, **kwargs):
            pass

    async def run():
        ws = Socket(); cloud = WeatherCloud(ws)
        original_send = ws.send_json
        async def send(message):
            await original_send(message)
            if message["type"] == "done":
                await ws.queue.put({"type": "websocket.receive", "text": '{"type":"cancel"}'})
        ws.send_json = send
        await voice.serve(ws, row, lambda row: None, client_factory=lambda **kwargs: cloud, continuous=True)
        cards_sent = [m for m in ws.messages if isinstance(m, dict) and m["type"] == "card"]
        assert cards_sent and cards_sent[0]["kind"] == "weather" and cards_sent[0]["temp"] == 21
        assert [m["type"] for m in ws.messages if isinstance(m, dict)][-1] == "done"
    asyncio.run(run())


def test_screens_are_told_they_can_show_the_weather():
    assert "weather tool" in voice.SCREEN_NOTE and "audio-only" in voice.SCREEN_NOTE


@pytest.mark.parametrize("result, follow_up", [
    ("Playing Kind of Blue on Kitchen Echo.", False),       # music started: stop listening
    ("Nothing is playing Spotify right now. Which speaker should it play on?", True)])
def test_screen_stops_listening_once_music_starts(monkeypatch, result, follow_up):
    """After 'play jazz on the kitchen Echo' the screen mustn't open the mic to the song."""
    row, _ = setup(monkeypatch)
    monkeypatch.setattr(voice.store, "add_turn", lambda *args: None)
    monkeypatch.setattr(voice.tools, "declarations", lambda *args: [{"name": "speaker_music"}])
    monkeypatch.setattr(voice.tools, "run", lambda name, args, ctx: result)
    monkeypatch.setattr(voice.cards, "for_tool", lambda *a: None)

    class MusicCloud(ConversationCloud):
        async def receive(self):
            await self.ends.get()
            yield NS(data=None, tool_call=NS(function_calls=[NS(id="m1", name="speaker_music",
                     args={"query": "jazz", "where": "kitchen"})]), server_content=None)
            yield NS(data=bytes(960), tool_call=None, server_content=None)
            yield NS(data=None, tool_call=None, server_content=NS(
                input_transcription=NS(text="Play jazz on the kitchen Echo"),
                output_transcription=NS(text="Playing jazz"), turn_complete=True))
        async def send_tool_response(self, **kwargs):
            pass

    async def run():
        ws = Socket(); cloud = MusicCloud(ws)
        original_send = ws.send_json
        async def send(message):
            await original_send(message)
            if message["type"] == "done" and message.get("follow_up"):
                await ws.queue.put({"type": "websocket.receive", "text": '{"type":"cancel"}'})
        ws.send_json = send
        await voice.serve(ws, row, lambda row: None, client_factory=lambda **kwargs: cloud, continuous=True)
        done = [m for m in ws.messages if isinstance(m, dict) and m["type"] == "done"]
        assert done[0] == {"type": "done", "follow_up": follow_up}
    asyncio.run(run())


def test_music_rule_matches_the_apps():
    from ghost_server.music_handoff import starts_music
    assert starts_music("speaker_music", {"action": "resume"}, "Resumed.")
    assert starts_music("music_follow", {}, "Moved the music to the Kitchen Echo.")
    assert not starts_music("speaker_music", {"action": "pause"}, "Paused.")
    assert not starts_music("spotify_control", {"action": "play"}, "status=failed connect Spotify first")
    assert not starts_music("weather", {}, "Sunny.")


def test_screen_can_start_talking_before_the_ai_session_is_open(monkeypatch):
    """'ready' goes out before the (slow) AI connect; audio sent meanwhile is held, not lost."""
    row, _ = setup(monkeypatch)
    monkeypatch.setattr(voice.store, "add_turn", lambda *args: None)
    order = []

    class SlowCloud(ConversationCloud):
        async def __aenter__(self):
            order.append("connected")
            return await super().__aenter__()

    async def run():
        ws = Socket(); cloud = SlowCloud(ws)
        original_send = ws.send_json
        async def send(message):
            order.append(message["type"])
            await original_send(message)
            if message["type"] == "done":
                await ws.queue.put({"type": "websocket.receive", "text": '{"type":"cancel"}'})
        ws.send_json = send
        await voice.serve(ws, row, lambda row: None, client_factory=lambda **kwargs: cloud, continuous=True)
        assert order.index("ready") < order.index("connected")


def test_screen_stands_down_when_another_device_already_answered(monkeypatch):
    """One answer per 'Hey Ghost': a screen whose claim loses gets 'done' with stand_down."""
    row, _ = setup(monkeypatch)
    from ghost_server import wake

    async def run():
        wake.arbiter.__init__()
        assert await wake.arbiter.claim("phone-1", 30, window=0.01)       # the phone heard it first
        ws = Socket()
        await voice.serve(ws, row, lambda row: None, client_factory=lambda **kw: (_ for _ in ()).throw(AssertionError("no AI session")),
                          continuous=True, wake=12)
        msgs = [m for m in ws.messages if isinstance(m, dict)]
        assert msgs == [{"type": "done", "follow_up": False, "stand_down": True}]
    asyncio.run(run())


def test_stand_down_works_with_a_real_database_row(monkeypatch):
    """The live server passes a sqlite3.Row (no .get): standing down must not crash and hang up."""
    import sqlite3
    row, _ = setup(monkeypatch)
    from ghost_server import wake
    db = sqlite3.connect(":memory:"); db.row_factory = sqlite3.Row
    real = db.execute("SELECT ? AS id, ? AS name", (row["id"], "Kitchen screen")).fetchone()
    monkeypatch.setattr(voice, "policy", lambda r: None)

    async def run():
        wake.arbiter.__init__()
        assert await wake.arbiter.claim("phone-1", 30, window=0.01)
        ws = Socket()
        await voice.serve(ws, real, lambda r: None, client_factory=lambda **kw: None, continuous=True, wake=12)
        assert [m for m in ws.messages if isinstance(m, dict)] == [{"type": "done", "follow_up": False, "stand_down": True}]
    asyncio.run(run())


def test_music_goes_down_for_the_chat_and_back_up_after(monkeypatch):
    row, _ = setup(monkeypatch)
    from ghost_server import duck
    calls = []
    monkeypatch.setattr(duck, "duck", lambda did: calls.append(("down", did)) or ["media_player.kitchen_echo"])
    monkeypatch.setattr(duck, "restore", lambda did: calls.append(("up", did)))

    async def run():
        ws = Socket(); cloud = Cloud(ws)
        async def start(**kwargs):
            await ws.queue.put({"type": "websocket.disconnect"})
        cloud.send_realtime_input = start
        await voice.serve(ws, row, lambda r: None, client_factory=lambda **kw: cloud)
        for _ in range(50):
            if ("up", "room") in calls:
                break
            await asyncio.sleep(0.01)
    asyncio.run(run())
    assert calls == [("down", "room"), ("up", "room")]


# ── on the house's own PC ──
@pytest.fixture
def here(monkeypatch):
    from ghost_server import chat, local_commands, pc_speech, rooms, voices
    row, settings = setup(monkeypatch); settings["local_brain_devices"] = "Kitchen Ghost"
    monkeypatch.setattr(voice.access, "limited", lambda did: False); monkeypatch.setattr(rooms, "device_room", lambda d: "Kitchen")
    monkeypatch.setattr(local_commands, "mend", lambda t, r: t); monkeypatch.setattr(voices, "identify", lambda *a: None)
    monkeypatch.setattr(voice.local_brain, "read_ahead_soon", lambda d: None); monkeypatch.setattr(voice, "_duck", lambda d: [])
    f = NS(row=row, ws=Socket(), says=["what's the weather", "thanks"], asked=[], out={"text": "Sunny.", "calls": [("weather", {})]})
    async def hear(pcm, **k): return f.says.pop(0)
    async def say(text): return b"\1\0" * 2400, 24000
    def reply(dev, text, spoken): f.asked.append((text, dev["room"], spoken)); return f.out
    monkeypatch.setattr(pc_speech, "transcribe", hear); monkeypatch.setattr(pc_speech, "say", say); monkeypatch.setattr(chat, "reply", reply)
    monkeypatch.setattr(voice.cards, "for_tool", lambda n, a, c: {"type": "card", "kind": n})

    def talk(*frames, continuous=True):
        for m in frames: f.ws.queue.put_nowait({"type": "websocket.receive", **m})
        asyncio.run(asyncio.wait_for(voice.serve(f.ws, f.row, lambda r: None, client_factory=lambda **k: pytest.fail("Gemini was opened"), continuous=continuous), 10))
        return [m if isinstance(m, dict) else len(m) for m in f.ws.messages]
    f.talk = talk
    return f


SOUND, STOP, START = {"bytes": bytes(3200)}, {"text": '{"type":"stop"}'}, {"text": '{"type":"start"}'}


class Turns(Socket):
    """A screen: it only starts its next recording once the last answer is done."""
    async def send_json(self, m):
        await super().send_json(m)
        if m.get("type") == "done" and m.get("follow_up"):
            for x in (START, SOUND, STOP): self.queue.put_nowait({"type": "websocket.receive", **x})


def test_a_screen_talks_to_the_ai_on_this_pc_and_keeps_going_until_thanks(here):
    here.ws = Turns(); got = here.talk(SOUND, STOP)
    kinds = [m["type"] for m in got if isinstance(m, dict)]
    assert kinds == ["ready", "thinking", "card", "speaking", "done", "ready", "thinking", "card", "speaking", "done"]
    assert here.asked == [("what's the weather", "Kitchen", True), ("thanks", "Kitchen", True)] and got[-1] == {"type": "done", "follow_up": False}
    assert sum(m for m in got if isinstance(m, int)) == 2 * 3200 and max(m for m in got if isinstance(m, int)) <= 2048, "16 kHz, in small packets"


def test_silence_ends_it_and_nothing_is_asked(here):
    here.says = [""]; got = here.talk(SOUND, STOP)
    assert not here.asked and [m["type"] for m in got] == ["ready", "thinking", "done"] and got[-1]["follow_up"] is False


def test_a_screen_taken_away_mid_answer_is_cut_off(here, monkeypatch):
    from ghost_server import chat
    def reply(*a): here.row["revoked"] = 1; return here.out
    monkeypatch.setattr(chat, "reply", reply); got = here.talk(SOUND, STOP)
    assert not [m for m in got if isinstance(m, int)] and here.ws.closed[0]["code"] == 4403 and not voice._active


def test_cancel_stops_it(here):
    assert [m["type"] for m in here.talk({"text": '{"type":"cancel"}'})] == ["ready"] and not voice._active
