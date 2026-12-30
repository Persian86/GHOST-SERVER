"""Gemini answers when Claude can't, so an empty balance doesn't take visitors' descriptions away."""
import base64
from types import SimpleNamespace

import pytest

from ghost_server import cameras, claude, door, guard, spare, store, watcher
from ghost_server.tools import brain


@pytest.fixture
def gemini(tmp_path, monkeypatch):
    store.init(tmp_path / "s.db"); store.put("anthropic_api_key", "a"); store.put("gemini_api_key", "g")
    monkeypatch.setattr(claude, "_warn_out_of_credit", lambda: None)
    monkeypatch.setattr(claude.AnthropicLLM, "complete", lambda self, *a, **k: (_ for _ in ()).throw(RuntimeError("400 Your credit balance is too low")))
    f = SimpleNamespace(asked=[], says="A courier in a red vest with a parcel.", retired=())

    def generate(model, contents, config):
        f.asked.append((model, contents, config))
        if model in f.retired: raise RuntimeError("404")
        return SimpleNamespace(text=f.says)
    monkeypatch.setattr(spare, "_client", lambda: SimpleNamespace(models=SimpleNamespace(generate_content=generate)))
    return f


CAM = cameras.Cam("camera.porch", "Porch", "ha")


def test_a_visitor_is_still_described_when_the_bell_is_pressed(gemini):
    assert door.describe_visitor(b"jpeg", CAM).startswith("A courier in a red vest")
    model, contents, config = gemini.asked[0]
    assert model == spare.MODELS[True][0] and contents[0]["parts"][1]["inline_data"] == {"mime_type": "image/jpeg", "data": b"jpeg"} and config["max_output_tokens"] > 2000


def test_the_door_watch_and_guard_use_it_too(gemini):
    gemini.says = '```json\n{"alert": true, "urgent": false, "summary": "A courier is at the front door with a parcel."}\n```'
    got = watcher.judge(watcher.Watch("door:x", CAM, 9e12, "people", [], "door", door=True), b"jpeg")
    assert got == {"alert": True, "urgent": False, "summary": "A courier is at the front door with a parcel."}
    gemini.says = "a man in a dark hoodie."; assert guard.describe(b"jpeg") == "a man in a dark hoodie"


def test_a_retired_model_is_passed_over(gemini):
    gemini.retired = spare.MODELS[True][:1]; assert brain.claude(fast=True).complete([{"role": "user", "content": "hi"}])[0] == gemini.says
    assert [a[0] for a in gemini.asked] == list(spare.MODELS[True][:2])


def test_claudes_own_error_stays_when_gemini_cannot_or_may_not_help(gemini):
    ask = lambda **k: brain.claude(fast=True).complete([{"role": "system", "content": "s"}, {"role": "user", "content": "hi"}], **k)
    assert ask()[0] and gemini.asked[-1][2]["system_instruction"] == "s"; n = len(gemini.asked)
    with pytest.raises(RuntimeError, match="credit"): ask(tools=[{"name": "t"}])
    store.put("gemini_backup", False)
    with pytest.raises(RuntimeError, match="credit"): ask()
    assert len(gemini.asked) == n
    store.put("gemini_backup", True); gemini.retired = spare.MODELS[True]
    with pytest.raises(RuntimeError, match="credit"): ask()
