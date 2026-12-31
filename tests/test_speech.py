"""Announcements in Ghost's voice: made once, cached."""
import io
import wave

import pytest
from fastapi.testclient import TestClient

from ghost_server import speech, store


@pytest.fixture
def env(tmp_path, monkeypatch):
    store.init(tmp_path / "s.db")
    speech._cache.clear()
    calls = []
    monkeypatch.setattr(speech, "_gemini", lambda text: calls.append(("gemini", text)) or speech.wav(b"\0\0" * 2400, 24000))
    return calls


def test_made_once_in_ghosts_voice(env):
    a = speech.make("  Someone is at the   front door. ")
    b = speech.make("Someone is at the front door.")
    assert a == b and env == [("gemini", "Someone is at the front door.")]
    with wave.open(io.BytesIO(a)) as w:
        assert (w.getframerate(), w.getnchannels(), w.getsampwidth()) == (24000, 1, 2)
    store.put("gemini_voice", "Puck")                      # a new voice is a new clip
    speech.make("Someone is at the front door.")
    assert len(env) == 2


def test_the_endpoint(env, monkeypatch):
    from ghost_server import app as appmod
    appmod.app.dependency_overrides[appmod.device_auth] = lambda: {"id": "dev_1", "name": "Kitchen"}
    try:
        c = TestClient(appmod.app)
        r = c.get("/api/v1/speech", params={"text": "Jane is home."})
        assert r.status_code == 200 and r.headers["content-type"] == "audio/wav"
        assert c.get("/api/v1/speech", params={"text": " "}).status_code == 400
        monkeypatch.setattr(speech, "_gemini", lambda t: (_ for _ in ()).throw(RuntimeError("down")))
        assert c.get("/api/v1/speech", params={"text": "Another"}).status_code == 503
    finally:
        appmod.app.dependency_overrides.clear()


def test_hearing_a_voice_before_choosing_it(env, monkeypatch):
    from ghost_server import app as appmod
    asked = []
    monkeypatch.setattr(speech, "_gemini", lambda text, name="": asked.append(name) or speech.wav(name.encode() * 200, 24000))
    appmod.app.dependency_overrides[appmod.device_auth] = lambda: {"id": "dev_1", "name": "PC"}
    try:
        c = TestClient(appmod.app)
        r = c.get("/api/v1/speech", params={"text": "Hello.", "voice": "Sulafat"})
        assert r.status_code == 200 and r.headers["x-ghost-voice"] == "Sulafat"
        house = c.get("/api/v1/speech", params={"text": "Hello."})
        assert house.headers["x-ghost-voice"] == "Fenrir" and house.content != r.content     # never the other's cached clip
        assert asked == ["Sulafat", ""] and store.get("gemini_voice") == "Fenrir"             # listening changes nothing
        assert c.get("/api/v1/speech", params={"text": "Hello.", "voice": "Nobody"}).status_code == 400
    finally:
        appmod.app.dependency_overrides.clear()
