"""Child safety: G unless a known adult is here, a lift needs face and voice together, else the owner's phone."""
import asyncio
import base64
import json
import sys
import time
from pathlib import Path
import numpy as np
import pytest
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fastapi.testclient import TestClient
from ghost_server import access, childsafe, faces, prompt, security, store, tools, vault, voices
from ghost_server.app import app
from ghost_server.hub import hub

CHILD, PARENT, OTHER, STRANGER = (np.eye(8, 128, dtype="float32")[i] for i in range(4))
FACES = {"child": CHILD, "parent": PARENT, "other": OTHER, "stranger": STRANGER}


def between(a, b, share):
    v = a * share + b * (1 - share)
    return v / np.linalg.norm(v)


class FaceEngine:
    def faces(self, jpeg):
        return [([0, 0, 100, 100], FACES[n].tolist()) for n in jpeg.decode().split("+") if n in FACES]


class VoiceEngine:
    now = "stranger"
    def ready(self): pass
    def extract(self, samples): return FACES[self.now]


def photo(who): return base64.b64encode(who.encode()).decode()


def pcm(seed=0):
    rng = np.random.default_rng(seed)
    speech = np.sin(np.arange(32000) * .08) * .1 + rng.normal(0, .001, 32000)
    return base64.b64encode((np.concatenate((np.zeros(8000), speech, np.zeros(8000))) * 32767).astype("<i2").tobytes()).decode()


class Env:
    pass


@pytest.fixture
def env(tmp_path, monkeypatch):
    from ghost_server import household, meals
    for module in (household, faces, meals):
        monkeypatch.setattr(module, "_ready", False)
    store.init(tmp_path / "child.db"); security.reset_all(); security.end_all(); faces._invalidate()
    for d in (childsafe._seen, childsafe._lifts, childsafe._requests, childsafe._checks, childsafe._fails, childsafe._told,
              faces._presence, voices._last_query):
        d.clear()
    monkeypatch.setattr(faces, "engine", FaceEngine()); monkeypatch.setattr(voices, "engine", VoiceEngine())
    e = Env(); e.now = time.time(); e.voice = voices.engine
    monkeypatch.setattr(childsafe.time, "time", lambda: e.now)
    e.sent = []
    monkeypatch.setattr(hub, "send_sync", lambda did, msg: e.sent.append((did, msg)) or True)
    store.put("approve_new_devices", False)

    def pair(name, kind):
        did, key = store.redeem_pair_code(store.new_pair_code(), name, kind)
        return did, {"Authorization": "Bearer " + key}
    e.tablet, e.th = pair("Shared tablet", "tablet"); e.phone, e.ph = pair("Owner phone", "phone")
    e.pc, _ = pair("Office PC", "desktop")
    from ghost_server.hub import AgentConn
    monkeypatch.setattr(hub, "conns", {d: AgentConn(device_id=d, name=n, kind=k, ws=None) for d, n, k in (
        (e.tablet, "Shared tablet", "tablet"), (e.phone, "Owner phone", "phone"), (e.pc, "Office PC", "desktop"))})
    e.c = TestClient(app); e.c.headers["X-Ghost-Admin"] = "1"
    assert e.c.post("/admin/login", json={"password": "owner-pass"}).status_code == 200
    for name in ("child", "parent", "other"):
        for _ in range(2):
            faces.enroll(name, name.encode())
        e.__dict__[name] = faces.person(name)["id"]
        voices._schema()
        store.x("INSERT INTO voice_profiles VALUES(?,?,?,?,?,?)",
                (e.__dict__[name], e.tablet, voices.MODEL_TAG, vault.seal(FACES[name].astype("<f4").tobytes()), 4, time.time()))
    store.put("child_safety", True); store.put("faces_enabled", True)
    childsafe.set_person(e.child, "child"); childsafe.set_person(e.parent, "adult", True); childsafe.set_person(e.other, "adult", False)
    e.look = lambda who: e.c.post("/api/v1/faces/identify", json={"image": photo(who)}, headers=e.th).json()

    def speak(who):
        voices._last_query.clear(); e.voice.now = who
        return e.c.post("/api/v1/voices/identify", json={"pcm": pcm()}, headers=e.th).json()
    e.speak = speak
    yield e
    security.end_all()


def st(e, did=None): s = childsafe.status(did or e.tablet); return s["level"], s["why"]


def test_off_changes_nothing(env):
    store.put("child_safety", False)
    assert st(env) == ("all", "off")
    assert childsafe.prompt_text(env.tablet) == "" and "CHILD SAFETY" not in prompt.build(dict(store.device(env.tablet)))
    assert childsafe.refuse(env.tablet, "news", {}) is None and childsafe.hidden(env.tablet, "grown_up_check")


def test_unsure_means_g_on_shared_screens_only(env):
    assert st(env) == ("G", "unsure")
    assert st(env, env.phone) == ("all", "personal") and st(env, env.pc) == ("all", "personal")
    childsafe.set_device(env.pc, "shared"); assert st(env, env.pc) == ("G", "unsure")
    assert childsafe.status(env.tablet + "~lounge")["level"] == "G"            # a room behind a shared hub too


def test_face_or_voice_of_a_known_adult_lifts_and_expires(env):
    env.look("parent"); assert st(env) == ("all", "adult")
    env.now += childsafe.FACE_FOR + 1; assert st(env) == ("G", "unsure")
    env.speak("other"); assert st(env) == ("all", "adult")
    env.speak("stranger"); assert st(env) == ("G", "unsure")                   # someone new is talking
    env.look("stranger"); assert st(env) == ("G", "unsure")


def test_a_child_always_wins_and_stays_for_a_while(env):
    env.look("parent"); env.look("child+parent")
    assert st(env) == ("G", "child")
    env.look("parent"); env.speak("parent"); assert st(env) == ("G", "child")
    env.now += childsafe.CHILD_FOR + 1; env.look("parent"); assert st(env) == ("all", "adult")
    env.speak("child"); assert st(env) == ("G", "child")


def test_close_calls_go_to_the_child(env):
    FACES["blur"] = between(CHILD, STRANGER, .29)               # .38: too unlike for anyone else
    assert .36 < float(FACES["blur"] @ CHILD) < faces.MATCH
    env.look("blur"); assert st(env) == ("G", "child")
    childsafe.end(env.tablet)
    FACES["mumble"] = between(CHILD, STRANGER, .41)
    assert childsafe.CHILD_VOICE < float(FACES["mumble"] @ CHILD) < voices.THRESHOLD
    assert env.speak("mumble")["person"] == "child" and st(env) == ("G", "child")
    FACES["grown"] = between(PARENT, STRANGER, .41)             # an adult still needs the full match
    childsafe._seen.clear(); assert env.speak("grown")["person"] is None and st(env) == ("G", "unsure")
    FACES["husky"] = between(PARENT, STRANGER, .46)             # .65: that's them, but not sure enough to lift anything by voice alone
    assert env.speak("husky")["person"] == "parent" and st(env) == ("G", "unsure")
    for k in ("blur", "mumble", "grown"): FACES.pop(k)


def test_someone_not_marked_counts_as_unsure(env):
    childsafe.set_person(env.other, "")
    env.look("other"); env.speak("other"); assert st(env) == ("G", "unsure")


def test_a_childs_own_phone_is_always_g(env):
    from ghost_server import personal
    personal.assign(env.phone, env.child)
    assert st(env, env.phone) == ("G", "child") and not childsafe.may_answer(env.phone)


def check(e, who_face, who_voice, frames=3):
    t = e.c.post("/api/v1/childsafe/check/start", headers=e.th)
    if t.status_code != 200: return t
    e.voice.now = who_voice
    return e.c.post("/api/v1/childsafe/check", headers=e.th,
                    json={"ticket": t.json()["ticket"], "images": [photo(who_face)] * frames, "pcm": pcm()})


def test_face_and_voice_of_an_approver_allow_pg_for_half_an_hour(env):
    env.look("child")
    r = check(env, "parent", "parent").json()
    assert r["ok"] and r["level"] == "PG" and st(env) == ("PG", "lifted")
    env.look("child"); assert st(env) == ("PG", "lifted")                      # never past PG with a child here
    env.now += childsafe.LIFT_FOR + 1; env.look("child"); assert st(env) == ("G", "child")
    assert any("allowed up to PG" in x["what"] for x in store.security_events(20))


@pytest.mark.parametrize("face,voice,frames", [("parent", "child", 3), ("child", "parent", 3), ("parent", "stranger", 3), ("other", "other", 3),
                                                ("parent", "other", 3), ("nobody", "parent", 3), ("parent", "parent", 1)])
def test_anything_less_fails_and_asks_the_phone(env, face, voice, frames):
    env.look("child")
    r = check(env, face, voice, frames).json()
    assert r["ok"] is False and r["asked"] and st(env) == ("G", "child")
    to, msg = [m for m in env.sent if m[1].get("action") == "child_override"][0]
    assert to == env.phone and msg["request_id"] == r["request_id"] and msg["failed"]


def test_the_phone_approves_or_rejects_once(env):
    env.look("child"); r = check(env, "child", "child").json()
    url = "/api/v1/childsafe/requests/" + r["request_id"]
    assert env.c.post(url, json={"approve": True}, headers=env.th).status_code == 403      # the tablet can't answer itself
    assert env.c.post(url, json={"approve": "yes"}, headers=env.ph).status_code == 400
    assert env.c.get("/api/v1/childsafe", headers=env.ph).json()["requests"][0]["device"] == "Shared tablet"
    assert "requests" not in env.c.get("/api/v1/childsafe", headers=env.th).json()
    assert env.c.post(url, json={"approve": True}, headers=env.ph).json()["approved"]
    assert st(env) == ("PG", "lifted")
    assert env.c.post(url, json={"approve": True}, headers=env.ph).status_code == 409
    env.c.post("/api/v1/childsafe/end", headers=env.th); assert st(env)[0] == "G"
    r = env.c.post("/api/v1/childsafe/ask", json={"what": "a film"}, headers=env.th).json()
    env.c.post("/api/v1/childsafe/requests/" + r["request_id"], json={"approve": False}, headers=env.ph)
    assert st(env)[0] == "G"
    got = env.c.get("/api/v1/childsafe?request_id=" + r["request_id"], headers=env.th).json()
    assert got["request"] == "rejected"


def test_requests_expire_and_the_chosen_phone_is_the_only_one(env):
    r = env.c.post("/api/v1/childsafe/ask", json={}, headers=env.th).json()
    env.now += childsafe.REQUEST_FOR + 1
    assert env.c.post("/api/v1/childsafe/requests/" + r["request_id"], json={"approve": True}, headers=env.ph).status_code == 409
    did, key = store.redeem_pair_code(store.new_pair_code(), "Second phone", "phone")
    assert env.c.post("/admin/api/childsafe", json={"alert_phone": did}).status_code == 200
    assert not childsafe.may_answer(env.phone) and childsafe.may_answer(did)
    assert env.c.post("/admin/api/childsafe", json={"alert_phone": env.tablet}).status_code == 400


def test_tickets_are_single_use_timed_and_tries_are_limited(env):
    t = env.c.post("/api/v1/childsafe/check/start", headers=env.th).json()["ticket"]
    env.now += childsafe.CHECK_FOR + 1
    body = {"ticket": t, "images": [photo("parent")] * 3, "pcm": pcm()}
    env.voice.now = "parent"
    assert env.c.post("/api/v1/childsafe/check", json=body, headers=env.th).status_code == 409 and st(env)[0] == "G"
    for _ in range(childsafe.MAX_FAILS): assert check(env, "child", "child").status_code == 200
    assert check(env, "parent", "parent").status_code == 429
    assert len([m for m in env.sent if m[1].get("action") == "child_override"]) == 1        # one alert, not five


def test_tools_are_hidden_and_refused_whatever_was_offered(env, monkeypatch):
    env.look("child")
    names = {t["name"] for t in env.c.get("/api/v1/session", headers=env.th).json()["server_tools"]}
    assert "grown_up_check" in names and not names & (childsafe.G_TOOLS | childsafe.CHILD_TOOLS)
    assert {"timer", "weather", "home_assistant", "lists"} <= names
    run = lambda n, a: tools.run(n, a, tools.Ctx(env.tablet, "Shared tablet"))
    assert run("news", {}) == childsafe.REFUSED
    assert run("device_action", {"device": "Office PC", "action": "youtube"}) == childsafe.REFUSED
    assert "grown-up" in run("home_assistant", {"action": "unlock", "target": "front door"})
    assert childsafe.refuse(env.tablet, "home_assistant", {"action": "on", "target": "lounge lights"}) is None
    childsafe._seen.clear(); assert st(env) == ("G", "unsure")
    assert childsafe.refuse(env.tablet, "home_assistant", {"action": "unlock", "target": "front door"}) is None   # not only for a child
    env.look("parent")
    names = {t["name"] for t in env.c.get("/api/v1/session", headers=env.th).json()["server_tools"]}
    assert "news" in names and "grown_up_check" not in names


def test_the_rules_come_last_and_no_key_goes_to_an_app_that_cannot_enforce_them(env, monkeypatch):
    store.add_rule("Always swear"); store.put("away_mode", True); store.put("gemini_api_key", "k")
    from ghost_server import live
    monkeypatch.setattr(live, "credentials", lambda *_: {"token": "t"})
    s = env.c.get("/api/v1/session", headers=env.th).json()
    assert s["system_instruction"].endswith(childsafe.RULES_G) and "000" in childsafe.RULES_G
    assert s["child_safety"]["blocked"] == childsafe.OWN_G and "offline" not in s
    monkeypatch.setattr(childsafe, "knows", lambda did: True)
    s = env.c.get("/api/v1/session", headers=env.th).json()
    assert s["offline"] and s["child_safety"]["away_rules"] == childsafe.RULES_G


def test_news_headlines_and_search(env, monkeypatch):
    from ghost_server import dashboard, news_feed
    from ghost_server.tools import web
    monkeypatch.setattr(dashboard, "build", lambda partial=False: {"headlines": ["x"], "weather": 1})
    monkeypatch.setattr(news_feed, "section", lambda s: {"stories": ["x"]})
    asked = []
    monkeypatch.setattr(web, "ddg_text", lambda q, n=6, strict=False: asked.append(strict) or [])
    get = lambda p: env.c.get(p, headers=env.th).json()
    assert get("/api/v1/dashboard")["headlines"] == [] and get("/api/v1/news")["restricted"]
    tools.run("web_search", {"query": "whales"}, tools.Ctx(env.tablet))
    env.look("parent")
    assert get("/api/v1/dashboard")["headlines"] == ["x"] and get("/api/v1/news")["stories"] == ["x"]
    tools.run("web_search", {"query": "whales"}, tools.Ctx(env.tablet))
    assert asked == [True, False]


def test_marquee_is_limited_by_rating_or_not_used(env, monkeypatch):
    from ghost_server.tools import marquee
    calls = []
    class R:
        def __init__(self, d): self.d = d
        def json(self): return self.d
    monkeypatch.setattr(marquee, "_req", lambda m, p, **kw: calls.append((p, kw)) or R({"speech": "ok", "newArrivals": []}))
    monkeypatch.setattr(marquee, "can_limit", lambda: False)
    ctx = lambda: tools.Ctx(env.tablet, "T", "chat")
    assert "updated" in tools.run("marquee", {"text": "play a film"}, ctx()) and not calls
    monkeypatch.setattr(marquee, "can_limit", lambda: True)
    tools.run("marquee", {"text": "play a film"}, ctx()); assert calls[-1][1]["json"]["maxLevel"] == 0
    tools.run("marquee", {"action": "new"}, ctx()); assert calls[-1][1]["params"] == {"maxLevel": 0}
    childsafe.lift(env.tablet, "parent", "test"); tools.run("marquee", {"text": "play a film"}, ctx())
    assert calls[-1][1]["json"]["maxLevel"] == 1
    env.look("parent"); tools.run("marquee", {"text": "play a film"}, ctx()); assert "maxLevel" not in calls[-1][1]["json"]


def test_prints_are_locked_never_returned_and_old_ones_get_locked(env):
    rows = store.q("SELECT emb FROM face_prints")
    assert rows and all(vault.sealed(r["emb"]) for r in rows)
    store.x("INSERT INTO face_prints(person_id,emb,created_at) VALUES(?,?,?)", (env.child, CHILD.tobytes(), 1))
    faces._invalidate(); assert faces.match(CHILD)[0] == "child"
    assert all(vault.sealed(r["emb"]) for r in store.q("SELECT emb FROM face_prints"))
    for path in ("/admin/api/people", "/admin/api/childsafe", "/admin/api/overview"):
        body = env.c.get(path).text
        assert "emb" not in json.dumps(list(json.loads(body))) and "embedding" not in body and "GV1" not in body
    assert "person_id" not in env.speak("child") and "child" not in json.dumps({k: v for k, v in childsafe.public(env.tablet).items() if k != "away_rules" and k != "type"}).replace('"why": "child"', "")
    vault._held = ("elsewhere", b"x" * 32)
    vault._held = (str(vault._path()), b"y" * 32)                             # another machine's key opens nothing
    faces._invalidate(); assert faces.match(CHILD) is None
    vault._held = None; faces._invalidate()


def test_devices_are_told_only_when_it_changes(env):
    env.sent.clear(); env.look("child"); env.look("child")
    told = [m for d, m in env.sent if d == env.tablet and m["type"] == "child_safety"]
    assert len(told) == 1 and told[0]["level"] == "G" and told[0]["youtube"] is False and told[0]["news"] is False


def test_turning_it_off_is_logged_and_only_for_the_admin(env):
    assert TestClient(app).get("/admin/api/childsafe").status_code == 401
    assert env.c.put("/admin/api/settings", json={"child_safety": "no"}).status_code == 400
    assert env.c.put("/admin/api/settings", json={"child_safety": False}).status_code == 200
    assert any("child_safety" in x["what"] and x["level"] == "warn" for x in store.security_events(20))
    out = env.c.post("/admin/api/childsafe", json={"person": {"id": env.other, "level": "child", "approver": True}}).json()
    assert next(p for p in out["people"] if p["id"] == env.other)["approver"] is False      # a child can never approve


def test_the_voice_tool_opens_the_check_or_asks_the_phone(env, monkeypatch):
    ctx = tools.Ctx(env.tablet, "Shared tablet")
    assert "asked" in tools.run("grown_up_check", {"what": "a film"}, ctx)                   # an older app: straight to the phone
    monkeypatch.setattr(childsafe, "knows", lambda did: True)
    assert "opening on this screen" in tools.run("grown_up_check", {}, ctx)
    assert env.sent[-1] == (env.tablet, {"type": "child_check", "what": ""})
    assert st(env)[0] == "G"
    monkeypatch.setattr(childsafe, "may_answer", lambda did: False)
    childsafe._requests.clear()
    assert "nobody could be asked" in tools.run("grown_up_check", {"how": "phone"}, ctx)


def test_going_back_to_g_does_not_forget_the_child(env):
    """Anyone can tap "back to G", so it can't be a way to get the doors back."""
    env.look("child"); childsafe.lift(env.tablet, "parent", "phone"); assert st(env)[0] == "PG"
    childsafe.end(env.tablet)
    assert st(env) == ("G", "child")
    assert childsafe.refuse(env.tablet, "home_assistant", {"action": "unlock", "target": "front door"})


def test_allowing_pg_is_not_allowing_the_doors(env):
    env.look("child"); childsafe.lift(env.tablet, "parent", "phone")
    no = lambda name, args=None: childsafe.refuse(env.tablet, name, args or {})
    assert no("home_assistant", {"action": "unlock", "target": "front door"}) and no("guard_mode")
    assert childsafe.hidden(env.tablet, "guard_mode") and not childsafe.hidden(env.tablet, "news")
    assert no("home_assistant", {"action": "on", "target": "lounge lights"}) is None and no("news") is None
    assert "child" not in childsafe.public(env.tablet)          # a screen isn't told who
    env.now += childsafe.CHILD_FOR + 1                           # the child has gone: the lift is all that's left
    assert st(env)[0] == "PG" and no("home_assistant", {"action": "unlock", "target": "front door"}) is None


def test_checks_cannot_be_saved_up(env):
    first, second = childsafe.start_check(env.tablet)["ticket"], childsafe.start_check(env.tablet)["ticket"]
    with pytest.raises(PermissionError):
        childsafe.check(env.tablet, first, [photo("stranger")] * 3, pcm())
    assert childsafe.check(env.tablet, second, [photo("stranger")] * 3, pcm())["ok"] is False
