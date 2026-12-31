"""New Year's Eve: the countdown opens by itself, once, on the right tablets, and stays silent in quiet mode."""
import datetime as dt
from types import SimpleNamespace as NS

import pytest
from fastapi.testclient import TestClient

from ghost_server import brushing, local_commands, newyear, quiet, security, speech, store, tools
from ghost_server.app import app
from ghost_server.hub import hub


@pytest.fixture
def env(tmp_path, monkeypatch):
    store.init(tmp_path / "n.db"); security.reset_all(); brushing._links.clear(); newyear._shown.clear()
    e = NS(now=dt.datetime(2026, 12, 31, 23, 56, tzinfo=quiet._tz()).timestamp(), calls=[], ok=True)
    monkeypatch.setattr(newyear.time, "time", lambda: e.now)
    rows = {i: {"id": i, "name": n, "kind": "tablet", "approved": 1, "revoked": 0} for i, n in (("k", "Kitchen tablet"), ("b", "Bedroom hub"), ("o", "Old tablet"))}
    monkeypatch.setattr(store, "devices", lambda: list(rows.values())); monkeypatch.setattr(store, "device", rows.get)
    monkeypatch.setattr(newyear, "can_show", lambda d: d in "kb")
    monkeypatch.setattr(hub, "call_sync", lambda d, name, args, timeout=8: (e.calls.append((d, name, args)), {"ok": e.ok})[1])
    e.web = TestClient(app, base_url="https://testserver")
    return e


def link(e): return brushing._links[e.calls[-1][2]["path"].split("/")[-1]]


def test_the_bedroom_hub_is_left_out_whatever_its_name(env, monkeypatch):
    from ghost_server import app_updates
    monkeypatch.setattr(newyear, "can_show", lambda d: True)
    store.put(app_updates.SEEN, {"o": {"package": "com.adam.ghosthub.bedroom"}, "k": {"package": "com.adam.ghosttablet"}})
    assert [d["id"] for d in newyear.screens()] == ["k"]


def test_midnight_and_the_year(env):
    assert newyear.midnight() - env.now == 240 and newyear.year() == 2027
    assert newyear.year(env.now + 600) == 2027                       # asked for again just after midnight


def test_it_opens_once_and_leaves_bedrooms_alone(env):
    env.ok = False; newyear.tick(); env.ok = True; newyear.tick(); newyear.tick()       # the first try failed
    assert [c[0] for c in env.calls] == ["k", "k"] and link(env).party == {"at": newyear.midnight(), "year": 2027, "sound": True}
    newyear._shown.clear(); store.put("newyear_screens", "bedroom HUB"); newyear.tick(); assert env.calls[-1][0] == "b"


@pytest.mark.parametrize("when", [(2026, 12, 31, 23, 50), (2026, 12, 30, 23, 56), (2027, 1, 1, 0, 0), (2026, 6, 1, 12, 0)])
def test_not_at_any_other_time(env, when):
    env.now = dt.datetime(*when, tzinfo=quiet._tz()).timestamp(); newyear.tick(); assert not env.calls


def test_off_and_quiet(env):
    store.put("newyear_auto", False); newyear.tick(); assert not env.calls
    store.put("newyear_auto", True); quiet.set_quiet("house", True); newyear.tick(); assert link(env).party["sound"] is False


def test_the_page(env, monkeypatch):
    newyear.tick(); at = env.calls[-1][2]["path"]
    assert "assets/newyear.js" in env.web.get(at).text and env.web.get("/brush/assets/newyear.js").status_code == 200
    s = env.web.get(at + "/state").json(); assert s["year"] == 2027 and 235 < s["left"] <= 240
    monkeypatch.setattr(speech, "make", lambda t: b"RIFF"); assert env.web.get(at + "/say").content == b"RIFF"
    monkeypatch.setattr(speech, "make", lambda t: 1 / 0); assert env.web.get(at + "/say").status_code == 503
    assert env.web.post(at + "/start").status_code == 400 and brushing.progress()["total"] == 0
    brush = "/brush/" + brushing.issue()
    assert "assets/newyear.js" not in env.web.get(brush).text and env.web.get(brush + "/say").status_code == 404


def test_asking_for_it(env):
    say = lambda t: local_commands.parse(t)
    assert say("start the new year countdown") == ("new_year_countdown", {"when": "midnight"})
    for t in ("do the new year's countdown now", "Hey Ghost, start the early New Year countdown", "countdown to midnight now"): assert say(t)[1] == {"when": "now"}, t
    ctx = tools.Ctx(device_id="k"); run = lambda **a: tools.run("new_year_countdown", a, ctx)
    assert "midnight" in run() and link(env).party["at"] == newyear.midnight()
    assert "One minute" in run(when="now") and link(env).party["at"] == env.now + newyear.SHORT + 4
    env.now = dt.datetime(2026, 6, 1, 12, tzinfo=quiet._tz()).timestamp(); assert "isn't today" in run()
