"""What Ghost remembers of a conversation, for how long, and where."""
import sqlite3
import time

from ghost_server import access, childsafe, chat, prompt, recall, store
from test_childsafe import env, st  # noqa: F401

HEAD = "[EARLIER ON THIS DEVICE"


def ask(e, did=None):
    return prompt.build(dict(store.device(did or e.tablet)), earlier=True)


def test_it_carries_on_for_a_day_and_then_forgets(env):  # noqa: F811
    store.put("child_safety", False)
    store.add_turn(env.tablet, "user", "plan a trip to the beach"); store.add_turn(env.tablet, "assistant", "Saturday looks sunny.")
    text = ask(env); assert HEAD in text and "plan a trip to the beach" in text and "Saturday looks sunny." in text and text.index("plan a trip") < text.index("Saturday looks")
    assert HEAD not in prompt.build(dict(store.device(env.tablet)))
    env.now += 23.5 * 3600; assert "beach" in ask(env)
    env.now += 3600; assert HEAD not in ask(env)
    assert len(store.recent_turns(5, env.tablet)) == 2                    # forgotten, not deleted


def test_each_line_goes_on_its_own(env):  # noqa: F811
    store.put("child_safety", False); device = dict(store.device(env.tablet)); t = time.time()
    store.add_turn(env.tablet, "user", "old one"); store.x("UPDATE turns SET at=?", (t - 20 * 3600,)); store.add_turn(env.tablet, "user", "new one")
    assert len(recall.turns(device)) == 2
    assert [x["text"] for x in recall.turns(device, now=t + 5 * 3600)] == ["new one"]


def test_another_devices_talk_is_never_repeated(env):  # noqa: F811
    store.put("child_safety", False); store.add_turn(env.phone, "user", "a private thing")
    assert "a private thing" in ask(env, env.phone) and "a private thing" not in ask(env)


def test_a_grown_ups_talk_is_not_carried_on_with_a_child(env):  # noqa: F811
    env.look("parent"); env.speak("parent"); assert st(env)[0] == "all"
    store.add_turn(env.tablet, "user", "what is a good scary film"); assert "scary film" in ask(env)
    env.now += 60; env.look("child"); env.speak("child"); assert st(env)[0] == "G" and "scary film" not in ask(env)
    store.add_turn(env.tablet, "assistant", "a late grown-up line"); assert "late grown-up" not in ask(env)      # saved after the child came in
    env.now += recall.LAG + 1; env.look("child")
    store.add_turn(env.tablet, "user", "tell me about otters"); text = ask(env)
    assert "otters" in text and "scary film" not in text and text.index(HEAD) < text.index("CHILD SAFETY")


def test_lines_from_before_this_existed_stay_out_at_g(env):  # noqa: F811
    store.x("INSERT INTO turns(device_id,role,text,at) VALUES(?,?,?,?)", (env.tablet, "user", "older line", time.time()))
    env.look("child"); assert "older line" not in ask(env)


def test_off_restricted_and_long(env, monkeypatch):  # noqa: F811
    store.put("child_safety", False); store.add_turn(env.tablet, "user", "hello there")
    store.put("recall_hours", 0); assert HEAD not in ask(env)
    store.put("recall_hours", "nonsense"); assert "hello there" in ask(env); store.put("recall_hours", 24)
    with monkeypatch.context() as m:
        m.setattr(access, "limited", lambda did: True); assert recall.turns(dict(store.device(env.tablet))) == []
    for n in range(80): store.add_turn(env.tablet, "user", f"line {n} " + "x" * 400)
    text = recall.prompt_text(dict(store.device(env.tablet))); assert len(text) < recall.LETTERS + 1200 and "line 79" in text and "line 3 " not in text


def test_notes_from_the_app_are_not_conversation(env):  # noqa: F811
    store.put("child_safety", False); store.add_turn(env.tablet, "user", "[CAMERA ON]"); assert HEAD not in ask(env)


def test_the_apps_get_it_with_each_conversation(env):  # noqa: F811
    store.put("child_safety", False); store.add_turn(env.tablet, "user", "remember the red car")
    r = env.c.get("/api/v1/session", headers=env.th); assert r.status_code == 200 and "remember the red car" in r.json()["system_instruction"]


def test_an_older_database_gets_the_new_column(tmp_path):
    p = tmp_path / "old.db"; con = sqlite3.connect(p)
    con.execute("CREATE TABLE turns(id INTEGER PRIMARY KEY AUTOINCREMENT, device_id TEXT, role TEXT, text TEXT, at REAL)")
    con.execute("INSERT INTO turns(device_id,role,text,at) VALUES('d','user','kept',1)"); con.commit(); con.close()
    store.init(p); assert store.recent_turns(5)[0]["text"] == "kept" and store.recent_turns(5)[0]["level"] == ""
