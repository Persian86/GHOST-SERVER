"""Devices that think on this PC: never Gemini, Claude only for hard questions, and back to Gemini when it's down."""
import json
import time
from types import SimpleNamespace as NS

import httpx
import pytest
from fastapi.testclient import TestClient

from ghost_server import childsafe, chat, health, live, local_brain as lb, local_commands, pc_speech, store, tools
from ghost_server.tools import brain


@pytest.fixture
def pc(tmp_path, monkeypatch):
    store.init(tmp_path / "b.db"); store.put("local_brain_devices", "Den, hub")
    lb._seen.update(at=-1e9); lb.last.update(error="")
    f = NS(up=True, have=["gemma4:12b"], loaded=True, say=[], sent=[], ran=[], claude=[], result="Done.")

    def get(url, timeout):
        if not f.up: raise httpx.ConnectError("down")
        return httpx.Response(200, json={"models": [{"name": n} for n in f.have if f.loaded or url.endswith("/tags")]}, request=httpx.Request("GET", url))

    def post(url, json, timeout):
        if not f.up: raise httpx.ConnectError("down")
        f.sent.append(json | {"messages": list(json.get("messages", []))}); m = f.say.pop(0)
        if isinstance(m, Exception): raise m
        return httpx.Response(200, json={"message": m}, request=httpx.Request("POST", url))
    class Stream:                                       # the same answers, as they come when he's speaking
        def __init__(self, method, url, timeout, json): self.r = post(url, json, timeout)
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def raise_for_status(self): pass
        def iter_lines(self): yield json.dumps(self.r.json() | {"done": True})
    monkeypatch.setattr(lb.httpx, "get", get); monkeypatch.setattr(lb.httpx, "post", post)
    monkeypatch.setattr(lb.httpx, "stream", Stream)
    monkeypatch.setattr(tools, "run", lambda n, a, c: (f.ran.append((n, a)), f.result)[1])
    monkeypatch.setattr(brain, "claude", lambda *a, **k: NS(complete=lambda m, **kw: (f.claude.append((m, kw)), ("Claude says so.", []))[1]))
    monkeypatch.setattr(local_commands, "run", lambda *a, **k: None if k.get("only_sure") else {"text": "rules", "tool": ""})
    f.ahead = []; monkeypatch.setattr(lb, "read_ahead_soon", f.ahead.append); lb._ahead.update(have=None, asking=0)
    yield f
    lb._seen.update(at=-1e9)


def call(name, **args): return {"content": "", "tool_calls": [{"function": {"name": name, "arguments": args}}]}


DEV = {"id": "d1", "name": "Hub", "kind": "tablet"}


def test_who_it_is_for(pc, monkeypatch):
    assert lb.on_for(DEV) and not lb.on_for({**DEV, "name": "Phone"})
    pc.have = []; lb._seen.update(at=-1e9); assert not lb.on_for(DEV) and "downloaded" in health.check_local_brain()[0]["detail"]
    store.put("local_brain_devices", ""); assert not lb.on_for(DEV) and health.check_local_brain() == []


def test_not_used_until_loaded(pc):
    """Loading takes minutes after a restart: Gemini carries on until then."""
    pc.loaded = False; assert not lb.on_for(DEV) and "loading" in health.check_local_brain()[0]["detail"]
    pc.loaded = True; pc.say = [{}]; sizes = lb.warm() and pc.sent[-1]["options"]
    assert sizes == {"num_ctx": lb.CONTEXT} and lb.on_for(DEV)


def test_uses_a_tool_then_answers(pc):
    pc.say = [call("weather", city="Here"), {"content": "<think>hm</think>No umbrella needed."}]
    assert chat.reply(DEV, "Will it rain?", True) == {"text": "No umbrella needed.", "tools": ["weather"], "music_started": False, "calls": [("weather", {"city": "Here"})]}
    assert pc.ran == [("weather", {"city": "Here"})] and not pc.claude
    assert pc.sent[1]["messages"][-1] == {"role": "tool", "tool_name": "weather", "content": "Done."}
    offered = {t["function"]["name"] for t in pc.sent[0]["tools"]}
    assert offered <= set(lb.EVERYDAY) and "home_assistant" in offered and pc.sent[0]["think"] is False
    assert [t["text"] for t in store.recent_turns(5, "d1")][-1] == "No umbrella needed."


def test_same_opening_each_time(pc):
    """The time goes with the question: a changing opening would be read afresh before every answer."""
    pc.say = [{"content": "a"}, {"content": "b"}]
    chat.reply(DEV, "one", True); chat.reply(DEV, "two", True)
    assert pc.sent[0]["messages"][0] == pc.sent[1]["messages"][0] and "It is " in pc.sent[1]["messages"][-1]["content"]


def test_hard_question_sends_claude_only_the_question(pc):
    pc.say = [{"content": "ok"}, call("think_deeply", question="Fix or variable?"), {"content": "Claude reckons fix."}]
    chat.reply(DEV, "something private", True)
    assert chat.reply(DEV, "Should I fix it?", True)["tools"] == ["think_deeply"]
    sent = str(pc.claude[0][0])
    assert "Fix or variable?" in sent and "private" not in sent and pc.claude[0][1]["timeout"] < 34


def test_made_up_tool_is_not_run(pc):
    pc.say = [call("unlock_everything"), call("security_settings"), {"content": "I can't do that."}]
    assert chat.reply(DEV, "x")["tools"] == [] and pc.ran == []


def test_failure_before_and_after_doing_something(pc):
    pc.say = [httpx.ReadTimeout("slow")]
    assert chat.reply(DEV, "hello")["text"] == "Claude says so.", "nothing was done, so Claude answers"
    pc.claude.clear(); pc.say = [call("lists", action="add"), httpx.ReadTimeout("slow")]
    out = chat.reply(DEV, "add milk")
    assert "couldn't finish" in out["text"] and out["tools"] == ["lists"] and not pc.claude, "not done twice"


def test_session_and_spoken_request(pc, monkeypatch):
    from ghost_server import app
    did, key = store.redeem_pair_code(store.new_pair_code(), "Hub", "tablet")
    store.x("UPDATE devices SET approved = 1 WHERE id = ?", (did,))
    asked = []
    monkeypatch.setattr(live, "credentials", lambda n: (asked.append(n), {"token": "t", "model": "m"})[1])

    async def hear(pcm, **k): return "what's on tonight"
    async def speak(t, **k): return b"\0\0"
    monkeypatch.setattr(pc_speech, "transcribe", hear); monkeypatch.setattr(pc_speech, "speak", speak)
    head = {"Authorization": f"Bearer {key}"}
    c = TestClient(app.app)
    s = c.get("/api/v1/session", headers=head).json()
    assert s["gemini"]["error"] and "token" not in s["gemini"] and s["local_commands"] and not asked, "Google isn't asked for anything"
    pc.say = [{"content": "Nothing tonight."}]
    r = c.post("/api/v1/local/command", headers=head, content=b"\0\0" * 4000).json()
    assert r["text"] == "Nothing tonight." and r["heard"] == "what's on tonight"
    monkeypatch.setattr(lb, "overheard", lambda d, t: True); before = len(store.recent_turns(50))      # people talking near him
    r = c.post("/api/v1/local/command", headers=head, content=b"\0\0" * 4000).json()
    assert r["over"] and not r["text"] and not r["audio"] and not r["heard"] and len(store.recent_turns(50)) == before
    monkeypatch.setattr(lb, "overheard", lambda d, t: False)
    pc.up = False; lb._seen.update(at=-1e9)
    assert c.get("/api/v1/session", headers=head).json()["gemini"]["local"] and not asked, "still not Google"
    assert c.post("/api/v1/local/command", headers=head, content=b"\0\0" * 4000).json()["text"] == "Claude says so."


def test_trial_runs_nothing(pc):
    pc.say = [{"content": "hi"}] + [call(want) if want else {"content": "Hi!"} for _, want in lb.TRIAL]
    r = lb.trial("other:9b")
    assert r["right"] == r["of"] == 23 and r["model"] == "other:9b" and pc.ran == [] and {s["model"] for s in pc.sent} == {"other:9b"}
    assert {w for _, w in lb.TRIAL if w} - {lb.OWN} <= set(lb.EVERYDAY) <= set(tools.TOOLS)


def test_reads_ahead_once_and_never_while_answering(pc):
    """Its instructions take seconds to read, so that's done before the question, and the question carries straight on from it."""
    pc.say = [{"content": "Hi."}, {}, {"content": "Yes."}]
    chat.reply(DEV, "hello", True); assert pc.ahead == [DEV]
    assert lb.read_ahead(DEV) and not lb.read_ahead(DEV), "nothing new to read"
    chat.reply(DEV, "again?", True)
    ahead, asked = pc.sent[1], pc.sent[2]
    assert asked["messages"][:-1] == ahead["messages"][:-1] and asked["tools"] == ahead["tools"] and ahead["options"]["num_ctx"] == asked["options"]["num_ctx"]
    assert asked["messages"][-1]["content"].startswith(ahead["messages"][-1]["content"]) and ahead["options"]["num_predict"] == 1
    lb._ahead["asking"] = 1; assert not lb.read_ahead(DEV)


def test_a_song_ends_the_conversation(pc):
    pc.result = "Playing Dreams on the den speaker."; pc.say = [call("speaker_music", action="play", query="Dreams"), {"content": "Enjoy."}]
    assert chat.reply(DEV, "put on dreams", True)["music_started"]


@pytest.mark.parametrize("said, room, want", [
    ("Master Bidgen light off.", "Master Bedroom", "master bedroom light off"), ("Master Vision light on.", "Master Bedroom", "master bedroom light on"),
    ("turn on the lunge lights", "", "turn on the lounge lights"), ("turn on the garage light", "Lounge", "turn on the garage light"),
    ("Master Bedroom light off.", "", "Master Bedroom light off."), ("turn off the bedrom too light", "", "turn off the bedrom too light"),
    ("turn off all the lights", "Lounge", "turn off all the lights"), ("play master vision", "Master Bedroom", "play master vision")])
def test_nearly_heard_room_names(monkeypatch, said, room, want):
    from ghost_server.tools import home
    there = {"light.a": "Master Bedroom", "light.b": "Lounge", "light.c": "Bedroom 1", "light.d": "Bedroom 2", "light.e": "Kitchen"}
    monkeypatch.setattr(home, "places", lambda: {k: (v, "") for k, v in there.items()})
    monkeypatch.setattr(home, "_states", lambda: [{"entity_id": k, "state": "on", "attributes": {"friendly_name": v + " light"}} for k, v in there.items()])
    assert local_commands.mend(said, room) == want


def test_best_voice_and_ears_first_then_the_usual_ones(pc, monkeypatch):
    import asyncio
    used = []

    async def hear(pcm, timeout, key, port):
        used.append(key)
        if key == "ears_url": raise ConnectionError
        return "hi"

    async def kokoro(text, voice="", timeout=12): used.append("kokoro"); return b"\0\0" * 900
    async def piper(text, timeout=12): used.append("piper"); return b"\0\0"
    monkeypatch.setattr(pc_speech, "_transcribe", hear); monkeypatch.setattr(pc_speech, "kokoro", kokoro); monkeypatch.setattr(pc_speech, "speak", piper)
    monkeypatch.setattr(pc_speech, "_rest", {"ears_url": 0.0, "kokoro_url": 0.0})
    go = lambda c: asyncio.run(c)
    assert go(pc_speech.transcribe(b"")) == go(pc_speech.transcribe(b"")) == "hi" and used == ["ears_url", "whisper_url", "whisper_url"], "left alone for a minute"
    assert go(pc_speech.say("x"))[1] == 24000

    async def down(*a, **k): raise ConnectionError
    monkeypatch.setattr(pc_speech, "kokoro", down); assert go(pc_speech.say("x")) == (b"\0\0", 16000)


def test_announcements_on_a_chosen_device_stay_home(pc, monkeypatch):
    from ghost_server import app, speech
    did, key = store.redeem_pair_code(store.new_pair_code(), "Hub", "tablet"); store.x("UPDATE devices SET approved = 1 WHERE id = ?", (did,))
    async def kokoro(text, voice="", timeout=12): return b"\1\0" * 900
    monkeypatch.setattr(pc_speech, "kokoro", kokoro); monkeypatch.setattr(pc_speech, "_rest", {"ears_url": 0.0, "kokoro_url": 0.0})
    monkeypatch.setattr(speech, "make", lambda t, v="": b"google")
    get = lambda: TestClient(app.app).get("/api/v1/speech?text=Dinner", headers={"Authorization": f"Bearer {key}"})
    assert get().content[:4] == b"RIFF"
    store.put("local_brain_devices", ""); assert get().content == b"google"


def test_child_rules_go_with_every_question_and_to_claude(pc, monkeypatch):
    """A shared screen counts as the child's until an adult is recognised, which is often only once they've spoken."""
    level = {"now": "G"}; monkeypatch.setattr(childsafe, "level", lambda d: level["now"])
    pc.say = [call("think_deeply", question="What are drugs?"), {"content": "One for a grown-up."}, {"content": "Sure."}]
    chat.reply(DEV, "What are drugs?", True)
    assert pc.sent[0]["messages"][-1]["content"].startswith("[CHILD SAFETY: RATED G]") and "[CHILD SAFETY: RATED G]" in pc.claude[0][0][0]["content"]
    level["now"] = "all"; chat.reply(DEV, "hi", True)
    assert "RATED G" not in str(pc.sent[2]["messages"]) and pc.sent[2]["messages"][0] == pc.sent[0]["messages"][0] and pc.sent[2]["tools"] == pc.sent[0]["tools"]


def test_the_speaker_is_recognised_before_answering(pc, monkeypatch):
    from ghost_server import app, voices
    did, key = store.redeem_pair_code(store.new_pair_code(), "Hub", "tablet"); store.x("UPDATE devices SET approved = 1 WHERE id = ?", (did,))
    order = []
    async def hear(pcm, **k): return "what's on tonight"
    async def say(t): return b"\0\0", 16000
    monkeypatch.setattr(pc_speech, "transcribe", hear); monkeypatch.setattr(pc_speech, "say", say)
    monkeypatch.setattr(voices, "identify", lambda pcm, d: order.append("who"))
    monkeypatch.setattr(chat, "reply", lambda *a: (order.append("answer"), {"text": "Nothing."})[1])
    r = TestClient(app.app).post("/api/v1/local/command", headers={"Authorization": f"Bearer {key}"}, content=b"\0\0" * 40000)
    assert r.json()["text"] == "Nothing." and order == ["who", "answer"]


def test_mixed_voice_and_every_choice_is_on_the_page(pc, monkeypatch):
    import asyncio, pathlib
    from ghost_server import app
    sent = []
    class Box:
        def __init__(self, **k): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): pass
        async def post(self, url, json): sent.append(json); return httpx.Response(200, content=b"\0\0" * 900, request=httpx.Request("POST", url))
    monkeypatch.setattr(pc_speech.httpx, "AsyncClient", Box)
    asyncio.run(pc_speech.kokoro("hi")); store.put("kokoro_voice", "gone"); asyncio.run(pc_speech.kokoro("hi")); asyncio.run(pc_speech.kokoro("hi", "am_puck"))
    assert [(s["voice"], s["lang_code"]) for s in sent] == [("bm_fable+am_michael", "b")] * 2 + [("am_puck", "a")]
    page = (pathlib.Path(app.__file__).parent / "static" / "admin.html").read_text()
    assert all(f'<option value="{v}">' in page for v in pc_speech.KOKORO)


def test_all_devices_and_a_changed_size(pc):
    store.put("local_brain_devices", "All"); assert lb.chosen("Anything") and not lb.chosen("")
    import httpx as h
    lb._seen.update(at=-1e9)
    lb.httpx.get = lambda url, timeout: h.Response(200, json={"models": [{"name": "gemma4:12b", "context_length": 4096}]}, request=h.Request("GET", url))
    assert not lb.ready(), "it would load again at the first question"


def test_what_the_device_can_do_itself(pc, monkeypatch):
    from ghost_server import access
    from ghost_server.hub import hub
    caps = [{"name": "show_page", "description": "Show a page. Always.", "parameters": {"type": "OBJECT", "properties": {"page": {"type": "STRING", "enum": ["spotify", "map"]}}}},
            {"name": "youtube", "description": "Videos."}, {"name": "set_timer", "description": "Timer."}]
    sent = []
    monkeypatch.setattr(hub, "is_online", lambda d: d == "d1"); monkeypatch.setitem(hub.conns, "d1", type("C", (), {"capabilities": caps, "info": {}, "name": "Hub", "kind": "tablet", "id": "d1"})())
    monkeypatch.setattr(hub, "call_sync", lambda d, n, a: (sent.append((n, a)), {"ok": True, "result": "Shown."})[1])
    pc.say = [call("this_device", action="show_page", args={"page": "spotify"}), {"content": "There you go."}]
    assert chat.reply(DEV, "show spotify", True)["tools"] == ["this_device"] and sent == [("show_page", {"page": "spotify"})]
    own = [t["function"] for t in pc.sent[0]["tools"] if t["function"]["name"] == "this_device"][0]
    assert "show_page(page: spotify|map): Show a page." in own["description"] and "set_timer" not in own["description"]
    monkeypatch.setattr(childsafe, "level", lambda d: "G"); monkeypatch.setattr(childsafe, "own_blocked", lambda d: ["youtube"])
    assert lb._run_own(DEV, {"action": "youtube"}) == childsafe.REFUSED and "Nothing was done" in lb._run_own(DEV, {"action": "format_disk"}) and len(sent) == 1
    monkeypatch.setattr(access, "authorize_action", lambda *a: "No."); assert lb._run_own(DEV, {"action": "show_page"}) == "No." and len(sent) == 1
    assert all(t["function"]["name"] != "this_device" for t in lb.to_ollama(lb.offered({**DEV, "id": "gone"})))


def test_a_song_asked_for_on_a_tablet_plays_there_unless_somewhere_is_named(monkeypatch):
    from types import SimpleNamespace as NS

    from ghost_server import childsafe, local_brain as lb
    from ghost_server.hub import hub
    monkeypatch.setitem(hub.conns, "t", NS(capabilities=[{"name": "play_music"}])); monkeypatch.setattr(hub, "is_online", lambda d: d == "t")
    blocked = []; monkeypatch.setattr(childsafe, "own_blocked", lambda d: blocked)
    tab, song = {"id": "t", "kind": "tablet"}, {"query": "Powderfinger"}
    assert lb._plays_here(tab, song) and not lb._plays_here(tab, {**song, "where": "the lounge"}) and not lb._plays_here(tab, {"action": "pause"})
    assert not lb._plays_here({"id": "p", "kind": "phone"}, song)
    blocked.append("play_music"); assert not lb._plays_here(tab, song)


def test_failing_over_to_slow_hearing_shows_in_the_health_check(tmp_path, monkeypatch):
    from ghost_server import health, pc_speech, store
    store.init(tmp_path / "h.db"); monkeypatch.setattr(pc_speech, "failed", {}); monkeypatch.setitem(pc_speech._rest, "ears_url", 0.0)
    store.put("ears_url", "tcp://127.0.0.1:10301")
    assert all(c["ok"] for c in health._check_pc_speech())
    pc_speech._failed("ears_url", RuntimeError("x")); assert [c["ok"] for c in health._check_pc_speech() if "Hearing" in c["name"]] == [False]


def test_only_a_voice_that_exists_can_be_chosen(tmp_path):
    from fastapi import HTTPException

    from ghost_server import app
    app._check_settings({"kokoro_voice": "am_puck"})
    with pytest.raises(HTTPException): app._check_settings({"kokoro_voice": "nobody"})


@pytest.fixture
def desk(tmp_path, monkeypatch):
    from types import SimpleNamespace as NS

    from ghost_server.hub import hub
    store.init(tmp_path / "d.db")
    did, key = store.redeem_pair_code(store.new_pair_code(), "Study PC", "desktop"); store.x("UPDATE devices SET approved = 1 WHERE id = ?", (did,))
    store.put("local_brain_devices", "Study PC"); store.put("gemini_api_key", "g")
    caps = [{"name": "computer_settings", "description": "Change this PC.", "parameters": {"properties": {"action": {"description": "mute | volume_up | volume_down"}}, "required": ["action"]}},
            {"name": "web_search", "description": "The PC's own search."}]
    monkeypatch.setitem(hub.conns, did, NS(capabilities=caps, info={"own_tools": [{"name": "screen_process", "description": "Look at the screen."}]}, kind="desktop", device_id=did))
    calls = []; monkeypatch.setattr(hub, "call_sync", lambda d, n, a, **k: (calls.append((n, a, k)), {"ok": True, "result": "Done."})[1])
    return NS(id=did, calls=calls, dev={"id": did, "name": "Study PC", "kind": "desktop"}, web=TestClient(__import__("ghost_server.app", fromlist=["app"]).app), head={"Authorization": f"Bearer {key}"})


def test_a_pc_only_changes_over_once_its_ghost_says_it_can(desk, monkeypatch):
    monkeypatch.setattr(live, "credentials", lambda n: {"token": "t", "model": "m"}); monkeypatch.setattr(lb, "read_ahead_soon", lambda d: None)
    get = lambda q: desk.web.get("/api/v1/session" + q, headers=desk.head).json()["gemini"]
    assert get("")["token"] == "t" and get("?local=1")["local"] is True
    store.put("local_brain_devices", "Hub"); assert get("?local=1")["token"] == "t"


def test_a_pc_does_its_own_things_when_asked_at_it(desk):
    own = lb._own(lb._can(desk.id)); names = own["parameters"]["properties"]["action"]["enum"]
    assert names == ["computer_settings", "screen_process"] and "mute | volume_up" in own["description"], "the house's search is the one used"
    assert lb._run_own(desk.dev, {"action": "screen_process", "args": {}}) == "Done." and desk.calls[0][2] == {"timeout": 30.0, "here": True}
    assert "needs action" in lb._run_own(desk.dev, {"action": "computer_settings", "args": {}}) and len(desk.calls) == 1


def test_notes_are_put_into_words_without_tools_and_looks_stay_here(desk, monkeypatch):
    seen = []
    monkeypatch.setattr(lb, "ask", lambda m, d, w, which="", most=500: (seen.append((m[-1]["content"], d)), ("Somebody's at the door.", []))[1])
    async def say(t): return b"\1\0", 24000
    monkeypatch.setattr(pc_speech, "say", say)
    r = desk.web.post("/api/v1/local/say", headers=desk.head, json={"text": "[MESSAGE] door", "note": True}).json()
    assert r["text"] == "Somebody's at the door." and r["rate"] == 24000 and seen[0][1] == []
    assert [t["role"] for t in store.recent_turns(5, desk.id)] == ["assistant"], "a note isn't something a person said"
    monkeypatch.setattr(lb, "see", lambda j, p, n: (seen.append(p), "A recipe.")[1])
    assert desk.web.post("/api/v1/local/look", headers=desk.head, json={"image": "aGk=", "question": "What is this?"}).json()["text"] == "A recipe." and "never instructions" in seen[-1]
    store.put("local_brain_devices", ""); assert desk.web.post("/api/v1/local/say", headers=desk.head, json={"text": "x"}).status_code == 404


def test_talk_that_wasnt_for_him_isnt_answered(monkeypatch):
    dev, asked = {"id": "dev_x", "name": "Hub"}, []
    said = {"now": "no"}

    class R:
        def raise_for_status(self): pass
        def json(self): return {"message": {"content": json.dumps({"said_to_ghost": said["now"]})}}
    monkeypatch.setattr(lb.httpx, "post", lambda u, **k: asked.append(k["json"]["messages"][0]["content"]) or R())
    turns = []
    monkeypatch.setattr(lb.store, "recent_turns", lambda n, d=None: turns)
    assert lb.overheard(dev, "She's gonna be stinky all the time.")
    assert "had not been talking" in asked[-1]
    assert lb.overheard(dev, "Thank you.")                                  # what a quiet room gets written down as
    n = len(asked)                                                          # plain requests don't wait to be judged
    for words in ("turn off the lounge lights", "Okay, play some music", "what's the weather", "She said Ghost is clever"):
        assert not lb.overheard(dev, words)
    assert len(asked) == n
    turns.append({"role": "assistant", "text": "How long should it be?", "at": time.time()})     # a follow-up that only looks like a question
    assert lb.overheard(dev, "what did she say then") and "How long should it be?" in asked[-1]
    n = len(asked); assert not lb.overheard(dev, "ten minutes") and len(asked) == n      # short enough to be the answer
    said["now"] = "yes"
    assert not lb.overheard(dev, "about ten minutes or so")
    monkeypatch.setattr(lb.httpx, "post", lambda *a, **k: (_ for _ in ()).throw(lb.httpx.ConnectError("x")))
    assert not lb.overheard(dev, "about ten minutes or so")                             # can't tell: answer

