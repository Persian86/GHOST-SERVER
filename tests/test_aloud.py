"""Answers spoken a sentence at a time, and nothing said to be done that wasn't."""
import asyncio
import base64
import json
from types import SimpleNamespace as NS

import httpx
import pytest
from fastapi.testclient import TestClient

from ghost_server import aloud, chat, local_brain as lb, local_commands, pc_speech, store, tools


def split(*pieces):
    out = []; f = aloud.Sentences(out.append)
    for p in pieces: f.add(p)
    early = list(out); f.finish()
    return early, out


def test_each_sentence_goes_as_soon_as_it_ends():
    early, out = split("It's 24 deg", "rees and sunny. Tomor", "row will be cooler, ", "about 19")
    assert early == ["It's 24 degrees and sunny."] and out[-1] == "Tomorrow will be cooler, about 19"


@pytest.mark.parametrize("text,want", [
    ("Yes. The door is locked.", ["Yes. The door is locked."]),
    ("Your appointment is with Dr. Smith at 3 p.m. on Friday. Don't be late.", ["Your appointment is with Dr. Smith at 3 p.m. on Friday.", "Don't be late."]),
    ("It costs 3.50 dollars at the shop. Anything else?", ["It costs 3.50 dollars at the shop.", "Anything else?"]),
    ("First thing on the list\nSecond thing on the list", ["First thing on the list", "Second thing on the list"])])
def test_it_only_stops_where_a_sentence_does(text, want):
    assert split(*text)[1] == want == split(text)[1]


@pytest.fixture
def pc(tmp_path, monkeypatch):
    """The model's answers, as lists of pieces or a tool call, in the order they'll be given."""
    store.init(tmp_path / "a.db"); store.put("local_brain_devices", "Hub")
    f = NS(say=[], sent=[], ran=[], spoke=[])

    def stream(method, url, timeout, json=None):
        f.sent.append(json); got = f.say.pop(0)
        class R:
            def __enter__(s): return s
            def __exit__(s, *a): return False
            def raise_for_status(s): pass
            def iter_lines(s):
                for p in got if isinstance(got, list) else []:
                    yield __import__("json").dumps({"message": {"content": p}, "done": False})
                yield __import__("json").dumps({"message": {"content": "", **(got if isinstance(got, dict) else {})}, "done": True})
        return R()
    monkeypatch.setattr(lb.httpx, "stream", stream)
    monkeypatch.setattr(lb.httpx, "get", lambda url, timeout: httpx.Response(200, json={"models": [{"name": "gemma4:12b"}]}, request=httpx.Request("GET", url)))
    monkeypatch.setattr(lb, "overheard", lambda d, t: False); monkeypatch.setattr(lb, "read_ahead_soon", lambda d: None)
    monkeypatch.setattr(local_commands, "run", lambda *a, **k: None); monkeypatch.setattr(local_commands, "mend", lambda t, r: t)
    monkeypatch.setattr(tools, "run", lambda n, a, c: (f.ran.append(n), "Added.")[1]); monkeypatch.setattr(lb, "_hard", lambda a, left, did: "42.")
    async def say(t): f.spoke.append(t); return t.encode() * 2, 24000
    async def hear(pcm, **k): return "a question"
    monkeypatch.setattr(pc_speech, "say", say); monkeypatch.setattr(pc_speech, "transcribe", hear)
    lb._seen.update(at=-1e9)
    yield f
    lb._seen.update(at=-1e9)


DEV = {"id": "d1", "name": "Hub", "kind": "tablet"}
def call(name, **args): return {"tool_calls": [{"function": {"name": name, "arguments": args}}]}


def talk(text="a question"):
    async def go(): return [x async for x in aloud.answer(dict(DEV), text)]
    return asyncio.run(go())


def test_speech_comes_in_pieces_and_the_whole_answer_last(pc):
    pc.say = [["The moon is far away. ", "Light takes a ", "second to get there."]]
    got = talk(); assert pc.spoke == ["The moon is far away.", "Light takes a second to get there."]
    assert [type(x) for x in got] == [tuple, tuple, dict] and got[-1]["text"] == "The moon is far away. Light takes a second to get there."
    assert store.recent_turns(1)[0]["text"] == got[-1]["text"]


def test_a_slow_question_gets_a_word_first_and_only_once(pc):
    pc.say = [call(lb.HARD, question="why"), call(lb.HARD, question="again"), ["It's forty two."]]
    talk(); assert pc.spoke == [lb.SLOW[lb.HARD], "It's forty two."]


def test_it_doesnt_say_it_did_something_it_didnt(pc):
    pc.say = [["I'll add milk ", "to the shopping list for you. Anything else?"], call("lists", action="add", item="milk"), ["Milk is on the list now."]]
    got = talk("we've run out of milk"); assert pc.ran == ["lists"] and pc.spoke == ["Milk is on the list now."]
    assert got[0][0] == ("lists", {"action": "add", "item": "milk"}) and any("No tool ran" in m["content"] for m in pc.sent[1]["messages"])
    pc.say = [["I've saved that to your routine."], ["I can't save routines."]]
    talk("keep that"); assert pc.spoke[-1] == "I can't save routines."


def test_when_the_model_is_down_the_whole_answer_is_spoken(pc, monkeypatch):
    monkeypatch.setattr(chat, "reply", lambda d, t, v, say: {"text": "Claude says so."})
    assert talk()[-1]["text"] == "Claude says so." and pc.spoke == ["Claude says so."]


def test_both_ways_of_asking(pc):
    from ghost_server import app
    did, key = store.redeem_pair_code(store.new_pair_code(), "Hub", "tablet"); store.x("UPDATE devices SET approved = 1 WHERE id = ?", (did,))
    c, head, pcm = TestClient(app.app), {"Authorization": f"Bearer {key}"}, b"\0\0" * 4000
    pc.say = [["One sentence is here. ", "And then another one."]] * 2
    lines = [json.loads(x) for x in c.post("/api/v1/local/command?stream=1", headers=head, content=pcm).text.splitlines()]
    assert lines[0] == {"heard": "a question"} and [("audio" in x) for x in lines] == [False, True, True, False]
    assert lines[-1] == {"text": "One sentence is here. And then another one.", "over": False, "music": False, "done": True}
    whole = c.post("/api/v1/local/command", headers=head, content=pcm).json()
    assert base64.b64decode(whole["audio"]) == b"".join(base64.b64decode(x["audio"]) for x in lines[1:3]) and whole["rate"] == 24000 and whole["heard"] == "a question" and "done" not in whole


def test_a_short_answer_to_his_question_isnt_judged(tmp_path, monkeypatch):
    import time
    store.init(tmp_path / "o.db")
    monkeypatch.setattr(store, "recent_turns", lambda n, d=None: [{"role": "assistant", "text": "How long for?", "at": time.time()}])
    monkeypatch.setattr(lb.httpx, "post", lambda *a, **k: pytest.fail("asked"))
    for words in ("ten minutes", "no"): assert not lb.overheard(DEV, words)
    monkeypatch.setattr(store, "recent_turns", lambda n, d=None: [])
    for words in ("I'm home", "we've run out of milk", "I want to watch Bluey"): assert not lb.overheard(DEV, words)


def test_it_goes_back_to_the_conversation_after_looking_at_a_bedroom(monkeypatch):
    read = []; monkeypatch.setattr(lb, "read_ahead", read.append); monkeypatch.setattr(lb, "ready", lambda: True)
    monkeypatch.setitem(lb._last, "device", None); lb.again(); assert not read
    monkeypatch.setitem(lb._last, "device", DEV); lb.again(); assert read == [DEV]
