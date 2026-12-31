"""Ghost's mistakes: what's written down, what's sent, and that nothing changes until somebody says so."""
import json
import time

import pytest

from ghost_server import access, childsafe, learn, store, tools, vault
from test_childsafe import env, st  # noqa: F401


@pytest.fixture
def m(env, monkeypatch):  # noqa: F811
    store.put("child_safety", False); learn._last_said.clear()
    env.reply, env.asked = {"lessons": [], "problems": []}, None

    class Brain:
        def complete(self, messages, **kw):
            env.asked = messages[1]["content"]
            if env.reply == "down":
                raise RuntimeError("no credit")
            return (env.reply if isinstance(env.reply, str) else json.dumps(env.reply)), []
    monkeypatch.setattr("ghost_server.tools.brain.claude", lambda fast=False: Brain())
    env.say = lambda text, role="user", did=None: store.add_turn(did or env.tablet, role, text)
    env.ctx = tools.Ctx(env.tablet, "Shared tablet", "live")
    return env


@pytest.mark.parametrize("text", ["No, that's not what I asked", "that's wrong", "you opened the wrong page", "wrong light", "not what I meant",
                                  "it didn't work", "no I wanted the other one", "I didn't ask for that", "it's still not working"])
def test_a_correction_is_written_down_with_what_came_before(m, text):
    m.say("show me the map"); m.say("Here it is.", "assistant"); m.say(text)
    got = learn.mistakes()
    assert [g["kind"] for g in got] == ["corrected"] and got[0]["said"] == text
    assert got[0]["before"] == ["Person: show me the map", "Ghost: Here it is."]


@pytest.mark.parametrize("text", ["turn the lights off", "what's the weather tomorrow", "no thanks", "that's not far away then", "is it wrong to eat meat", "add milk to the list"])
def test_ordinary_talk_is_not(m, text):
    m.say(text); assert learn.mistakes() == []


def test_asking_the_same_again_counts_and_asking_later_does_not(m):
    m.say("open the garage camera please"); m.say("open the garage camera please")
    assert [g["kind"] for g in learn.mistakes()] == ["again"]
    learn.forget(); m.say("what is the weather today"); m.now += 300; m.say("what is the weather today")
    assert learn.mistakes() == []


def test_what_he_notices_joins_the_correction(m):
    m.say("no that's not what I asked")
    out = tools.run("own_mistakes", {"action": "note", "wanted": "the family map", "did": "show_page rooms"}, m.ctx)
    got = learn.mistakes()
    assert "Written down" in out and len(got) == 1 and got[0]["wanted"] == "the family map" and got[0]["did"] == "show_page rooms" and got[0]["said"]


def test_a_broken_tool_is_counted_not_repeated(m, monkeypatch):
    def bad(args, ctx): raise RuntimeError("boom")
    tools.load(); monkeypatch.setattr(tools.TOOLS["own_mistakes"], "handler", bad)
    for _ in range(3): tools.run("own_mistakes", {}, m.ctx)
    got = learn.mistakes(); assert len(got) == 1 and got[0]["times"] == 3 and got[0]["tool"] == "own_mistakes" and "boom" in got[0]["did"]


def test_nothing_from_a_child_or_when_unsure_or_switched_off(m):
    store.put("child_safety", True)
    m.look("child"); m.say("that's not what I asked"); assert learn.mistakes() == []
    assert "Nothing is written down" in tools.run("own_mistakes", {"action": "note", "wanted": "x"}, m.ctx)
    childsafe._seen.clear(); assert st(m)[0] == "G"; m.say("that's wrong"); assert learn.mistakes() == []
    store.put("child_safety", False); store.put("learn_mistakes", False)
    m.say("that's wrong"); assert learn.mistakes() == []


def test_it_is_kept_locked_and_without_numbers(m):
    m.say("no, that's not what I asked, call 0400 123 456 or a@b.com https://x.example/y")
    raw = store.q("SELECT body FROM mistakes")[0]["body"]
    assert b"asked" not in bytes(raw)
    said = learn.mistakes()[0]["said"]; assert "123" not in said and "a@b.com" not in said and "x.example" not in said


def test_nothing_is_sent_until_asked_and_nothing_changes_until_accepted(m):
    m.say("that's not what I asked"); assert m.asked is None
    m.reply = {"lessons": [{"title": "The map", "text": "'The map' means the family map.", "why": "Asked twice."}],
               "problems": [{"title": "Slow page", "what": "It took long.", "fix": "Load it sooner."}]}
    assert learn.review() == {"sent": 1, "lessons": 1, "problems": 1}
    assert "not what I asked" in m.asked and "Shared tablet" not in m.asked and m.tablet not in m.asked
    assert store.rules() == [] and learn.review()["sent"] == 0
    assert "Slow page" in learn.report() and "Load it sooner" in learn.report()
    for l in learn.lessons(): learn.answer(l["id"], True)
    assert [r["text"] for r in store.rules()] == ["'The map' means the family map."] and learn.report() == ""
    with pytest.raises(ValueError): learn.answer(learn.lessons()[0]["id"], True)


@pytest.mark.parametrize("reply", ["down", "sorry, no", "[1]", '{"lessons": "x", "problems": [3, {"title": 1}]}'])
def test_a_bad_answer_loses_nothing(m, reply):
    m.say("that's not what I asked"); m.reply = reply
    try: learn.review()
    except Exception: assert learn.mistakes(new_only=True)
    assert learn.lessons() == [] and learn.mistakes()


def test_only_the_admin_page_can_see_or_accept(m):
    from fastapi.testclient import TestClient
    from ghost_server.app import app
    m.say("that's not what I asked"); m.reply = "down"
    assert TestClient(app).get("/admin/api/mistakes").status_code == 401
    assert m.c.get("/admin/api/mistakes", headers=m.th).json()["mistakes"][0]["device"] == "tablet"
    r = m.c.post("/admin/api/mistakes", json={"review": True}); assert r.status_code == 502 and "credit" in r.json()["detail"]
    assert m.c.post("/admin/api/mistakes", json={"lesson": 99, "accept": True}).status_code == 409
    assert m.c.post("/admin/api/mistakes", json={"forget": True}).json()["mistakes"] == []


def test_old_ones_go(m):
    m.say("that's not what I asked"); learn.prune(time.time() + 61 * 86400); assert learn.mistakes() == []
