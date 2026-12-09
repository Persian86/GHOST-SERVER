"""Announcements in Ghost's voice: made once, cached, Piper when unplugged."""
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
    monkeypatch.setattr(speech, "_piper", lambda text: calls.append(("piper", text)) or speech.wav(b"\0\0" * 1600, 16000))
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


def test_unplugged_uses_piper(env):
    store.put("unplugged", True)
    speech.make("Hello")
    assert env == [("piper", "Hello")]


def test_the_endpoint(env, monkeypatch):
    from ghost_server import app as appmod
    appmod.app.dependency_overrides[appmod.device_auth] = lambda: {"id": "dev_1", "name": "Kitchen"}
    try:
        c = TestClient(appmod.app)
        r = c.get("/api/v1/speech", params={"text": "Hayley is home."})
        assert r.status_code == 200 and r.headers["content-type"] == "audio/wav"
        assert c.get("/api/v1/speech", params={"text": " "}).status_code == 400
        monkeypatch.setattr(speech, "_gemini", lambda t: (_ for _ in ()).throw(RuntimeError("down")))
        assert c.get("/api/v1/speech", params={"text": "Another"}).status_code == 503
    finally:
        appmod.app.dependency_overrides.clear()
