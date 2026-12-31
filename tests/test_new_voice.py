"""Moving Ghost's voice from one Gemini model to the next, a device at a time, and never on to a retired one."""
import asyncio
from types import SimpleNamespace as NS

import pytest

from ghost_server import health, live, speech, store


@pytest.fixture(autouse=True)
def db(tmp_path):
    store.init(tmp_path / "v.db"); store.put("gemini_api_key", "k"); live._gone.clear(); yield; live._gone.clear()


def test_only_the_devices_named_try_the_new_voice():
    store.put("gemini_live_try", "kitchen TABLET, Hub")
    assert live.model_for("Kitchen tablet") == live.NEW and live.model_for("Phone") == live.model_for() == live.OLD
    store.put("gemini_live_model", "models/gemini-3.8-live"); assert live.model_for("Phone") == live.NEW


def test_tools_are_waited_for_only_where_that_has_to_be_said():
    d = [{"name": "lights", "description": "x"}]
    for m in (live.OLD, "gemini-2.5-flash-native-audio-preview-12-2025", "test-model", ""): assert live.blocking(d, m) is d
    for m in (live.NEW, "models/gemini-3.8-live-extended-thinking", "gemini-4-live"): assert live.blocking(d, m)[0]["behavior"] == "BLOCKING"
    assert "behavior" not in d[0]


def test_a_retired_model_is_never_handed_out_and_is_mentioned(monkeypatch):
    from google import genai
    class Missing(Exception): code = 404
    class Busy(Exception): code = 503
    def get(model):
        if model == live.OLD: raise Missing()
        if model == live.NEW: raise Busy()
    monkeypatch.setattr(genai, "Client", lambda **k: NS(models=NS(get=get)))
    assert live.check_models() == {live.OLD} and live.model_for("Phone") == live.NEW
    row = health.check_voice()[0]; assert not row["ok"] and live.NEW in row["detail"]
    store.put("gemini_live_model", live.NEW); assert health.check_voice()[0]["ok"]
    live._gone.update({live.NEW}); assert live.model_for() == live.NEW        # nothing left: let Google say so


def cloud(tool=True, early=False):
    sent = []
    class Session:
        async def send_client_content(self, **k): pass
        async def send_tool_response(self, function_responses): sent.append(function_responses)
        async def receive(self):
            say = lambda t: NS(tool_call=None, server_content=NS(output_transcription=NS(text=t), model_turn=object()))
            if early: yield say("It's pineapple.")
            if tool: yield NS(tool_call=NS(function_calls=[NS(id="1", name="read_house_word")]), server_content=None)
            yield say("The word is pineapple." if tool else "I don't know.")
    class Connect:
        def __init__(self, model, config): sent.append(config)
        async def __aenter__(self): return Session()
        async def __aexit__(self, *a): pass
    return sent, lambda **k: NS(aio=NS(live=NS(connect=Connect)))


@pytest.mark.parametrize("kw,ok", [({}, True), ({"tool": False}, False), ({"early": True}, False)])
def test_the_real_check_wants_a_tool_used_then_the_answer(monkeypatch, kw, ok):
    async def quick(s): pass
    monkeypatch.setattr(live.asyncio, "sleep", quick)
    sent, factory = cloud(**kw); got = asyncio.run(live.try_out(live.NEW, factory))
    assert got["ok"] is ok
    assert sent[0].tools[0].function_declarations[0].behavior.value == "BLOCKING"


def test_announcements_move_on_from_retired_models(monkeypatch):
    from google import genai
    def make(model, **k):
        if model.startswith("gemini-3.8-flash-tts"): raise RuntimeError("404")
        return NS(candidates=[NS(content=NS(parts=[NS(inline_data=NS(data=b"\0\0" * 50, mime_type="audio/pcm;rate=24000"))]))])
    monkeypatch.setattr(genai, "Client", lambda **k: NS(models=NS(generate_content=make)))
    assert speech.try_out() == "gemini-3.8-flash-lite-tts"


def test_the_new_announcement_voice_is_given_only_the_words_to_say(monkeypatch):
    from google import genai
    sent, gone = {}, []
    def make(model, contents, config):
        sent[model] = contents
        if model in gone: raise RuntimeError("404")
        return NS(candidates=[NS(content=NS(parts=[NS(inline_data=NS(data=b"RIFFxx", mime_type="audio/wav"))]))])
    monkeypatch.setattr(genai, "Client", lambda **k: NS(models=NS(generate_content=make)))
    speech._gemini("Dinner is ready."); assert sent == {"gemini-3.8-flash-tts": "Dinner is ready."}
    gone += ["gemini-3.8-flash-tts", "gemini-3.8-flash-lite-tts"]; speech._gemini("Dinner is ready.")
    assert sent["gemini-3.8-flash-lite-tts"] == "Dinner is ready." and sent["gemini-3.1-flash-tts-preview"] == "Say calmly: Dinner is ready."
