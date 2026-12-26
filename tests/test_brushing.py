"""Toothbrush mode: a private link, one sticker for each morning and night, and songs cut to exactly two minutes."""
import datetime as dt
import shutil
import subprocess
import sys
from pathlib import Path
import numpy as np
import pytest
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fastapi import HTTPException
from fastapi.testclient import TestClient
from ghost_server import access, brushing, config, local_commands, security, store, tools
from ghost_server.app import app
from ghost_server.hub import hub

D = dt.date(2026, 6, 10)            # a Wednesday


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    store.init(tmp_path / "brush.db"); security.reset_all(); brushing._links.clear()
    class E: pass
    e = E(); e.now = 1_800_000_000.0; e.slot = (D, "night")
    monkeypatch.setattr(brushing.time, "time", lambda: e.now)
    monkeypatch.setattr(brushing, "slot", lambda now=None: e.slot)
    e.web = TestClient(app, base_url="https://testserver")
    return e


def brush(e, sticker="Star"):
    tok = brushing.issue()
    assert e.web.post(f"/brush/{tok}/start").status_code == 200
    e.now += 121
    return e.web.post(f"/brush/{tok}/done", json={"sticker": sticker})


def test_which_half_of_the_day():
    at = lambda h: brushing.slot(dt.datetime(2026, 6, 10, h, 30))
    assert at(7) == (D, "morning") and at(14) == (D, "morning") and at(19) == (D, "night")
    assert at(1) == (D - dt.timedelta(days=1), "night")          # after midnight is still last night


def test_streak_waits_for_today():
    whole = lambda *days: {((D - dt.timedelta(days=n)).isoformat(), h) for n in days for h in ("morning", "night")}
    assert brushing.streak(set(), D) == 0
    assert brushing.streak(whole(1, 2), D) == 2                   # today isn't over yet
    assert brushing.streak(whole(0, 1, 2), D) == 3
    assert brushing.streak(whole(2, 3), D) == 0
    assert brushing.streak(whole(1) | {(D.isoformat(), "morning")}, D) == 1


def test_the_link_is_the_permission(env):
    assert env.web.get("/brush/nope").status_code == 410 and env.web.get("/brush/nope/state").status_code == 410
    tok = brushing.issue()
    page = env.web.get(f"/brush/{tok}")
    assert page.status_code == 200 and "frame-ancestors 'none'" in page.headers["content-security-policy"]
    assert "http://" not in page.text.replace("http://www.w3.org", "") and "https://" not in page.text       # nothing from outside
    for name in brushing.ASSETS:
        assert env.web.get(f"/brush/assets/{name}").status_code == 200
    assert env.web.get("/brush/assets/index.html").status_code == 404
    env.now += brushing.LINK_FOR + 1
    assert env.web.get(f"/brush/{tok}/state").status_code == 410
    assert env.web.post("/api/v1/brushing").status_code == 401 and env.web.get("/admin/api/brushing").status_code == 401


def test_a_sticker_takes_the_whole_two_minutes(env):
    tok = brushing.issue()
    assert env.web.post(f"/brush/{tok}/done", json={"sticker": "Star"}).status_code == 409
    env.web.post(f"/brush/{tok}/start"); env.now += 40
    assert env.web.post(f"/brush/{tok}/done", json={"sticker": "Star"}).status_code == 409
    env.now += 81
    assert env.web.post(f"/brush/{tok}/done", json={"sticker": "<b>"}).status_code == 400
    r = env.web.post(f"/brush/{tok}/done", json={"sticker": "Star"}).json()
    assert (r["total"], r["this_week"], r["week"][2]) == (1, 1, {"morning": "", "night": "Star"}) and r["next"] == {"left": 5, "what": "a crown"}
    assert env.web.post(f"/brush/{tok}/done", json={"sticker": "Star"}).status_code == 409      # once for each brush
    assert brush(env, "Heart").json()["total"] == 1                                             # the same night again: a swap, not another
    assert env.web.post(f"/brush/{brushing.issue()}/done", content=b"x" * 900).status_code == 413
    assert env.web.post(f"/brush/{brushing.issue()}/done", content=b"[]").status_code == 400


def test_stickers_unlock_things(env):
    tok = brushing.issue()
    assert env.web.post(f"/brush/{tok}/look", json={"hat": "crown", "brush": "mint"}).status_code == 400
    for n in range(6):
        env.slot = (D - dt.timedelta(days=3 - n // 2), ("morning", "night")[n % 2]); last = brush(env).json()
    assert last["won"] == ["a crown"] and last["streak"] == 3 and last["hats"]["crown"] == 0 and last["hats"]["wizard"] == 14
    assert env.web.post(f"/brush/{tok}/look", json={"hat": "crown", "brush": "mint"}).status_code == 200
    env.slot = (D, "morning")
    assert brushing.progress()["hat"] == "crown" and "6 altogether" in brushing.spoken() and "Not brushed yet this morning" in brushing.spoken()


def test_songs_are_dealt_like_cards(env):
    brushing.schema(); brushing.folder().mkdir()
    assert brushing.deal() is None                                 # none yet: the page plays its own tune
    for n in range(5):
        store.x("INSERT INTO brush_songs VALUES(?,?,?,?)", (f"{n:012x}", f"Song {n}", 120, 0)); (brushing.folder() / f"{n:012x}.mp3").write_bytes(b"x")
    got = [brushing.deal()["id"] for _ in range(15)]
    assert all(len(set(got[i:i + 5])) == 5 for i in (0, 5, 10)) and all(a != b for a, b in zip(got, got[1:]))
    tok = brushing.issue()
    assert env.web.get(f"/brush/{tok}/song/{got[0]}").content == b"x" and env.web.get(f"/brush/{tok}/song/..%2Fbrush.db").status_code == 404
    brushing.remove_song(got[0])
    assert len(brushing.songs()) == 4 and not (brushing.folder() / f"{got[0]}.mp3").exists()
    brushing.remove_song("../brush.db"); assert store.get("brush_pile")


def test_titles():
    assert brushing._title("site-7-times-table-tech-mix-457841.mp3") == ("7 times table, tech mix", 7)
    assert brushing._title("9_times_table_307746.mp3") == ("9 times table", 9)
    assert brushing._title("../../Happy song.mp3") == ("Happy song", 0)


def test_songs_fit_two_minutes():
    n = brushing.SECONDS * brushing.RATE
    short = brushing.fit(np.ones((50 * brushing.RATE, 2), "float32"), 120, 24)       # starts again at 48 s, over its tail
    assert len(short) == n and short[10 * brushing.RATE, 0] == 1 and short[int(49 * brushing.RATE), 0] == 2 and abs(short[-1, 0]) < 1e-3
    long = brushing.fit(np.ones((200 * brushing.RATE, 2), "float32"))
    assert len(long) == n and long[60 * brushing.RATE, 0] == 1 and abs(long[-1, 0]) < 1e-3


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
def test_adding_a_song(env, tmp_path):
    src = tmp_path / "a.mp3"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=440:duration=20", str(src)], check=True)
    r = brushing.add_song(src.read_bytes(), "3 times table loud mix.mp3")
    assert r["title"] == "3 times table, loud mix" and not r["beat"]                   # not the recording we know
    out = brushing.folder() / f"{r['id']}.mp3"
    long = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(out)], capture_output=True).stdout)
    assert 119.9 < long < 120.2
    assert brushing.add_song(src.read_bytes(), "3 times table loud mix.mp3")["id"] == r["id"] and len(brushing.songs()) == 1
    for bad in (b"<html>", b"", b"ID3 but not music"):
        with pytest.raises(ValueError): brushing.add_song(bad, "x.mp3")


def test_said_out_loud():
    for t in ("Hey Ghost, toothbrush mode", "toothbrush time", "start the toothbrush timer", "Brush my teeth", "time to brush my teeth",
              "it's time to brush our teeth please", "start a two minute toothbrush timer", "help me brush my teeth"):
        assert local_commands.parse(t) == ("toothbrush_mode", {}), t
    for t in ("buy a toothbrush", "why should I brush my teeth", "remind me to brush my teeth", "turn off toothbrush mode", "set a two minute timer"):
        assert (local_commands.parse(t) or ("",))[0] != "toothbrush_mode", t


def test_it_opens_on_the_right_tablet(env, monkeypatch):
    class Conn:
        def __init__(self, *caps): self.capabilities = [{"name": c} for c in caps]
    rows = {k: {"id": k, "name": k.title(), "kind": "tablet"} for k in ("kitchen", "bedroom", "old")}
    monkeypatch.setattr(store, "device", lambda i: rows.get(i)); monkeypatch.setattr(store, "devices", lambda: list(rows.values()))
    monkeypatch.setattr(hub, "conns", {"kitchen": Conn("open_brushing"), "bedroom": Conn("open_brushing"), "old": Conn()})
    monkeypatch.setattr(hub, "is_online", lambda i: i in hub.conns)
    sent = []
    monkeypatch.setattr(hub, "call_sync", lambda d, t, a, timeout=0: sent.append((d, t, a)) or {"ok": True})
    tools.load(); run = tools.TOOLS["toothbrush_mode"].handler
    assert "Kitchen" in run({}, tools.Ctx("kitchen")) and sent[-1][0] == "kitchen" and sent[-1][2]["path"].startswith("/brush/")
    assert run({}, tools.Ctx("phone")) == "Which screen? Kitchen or Bedroom." and len(sent) == 1
    assert "needs an update" in run({"screen": "old"}, tools.Ctx("phone"))
    del hub.conns["bedroom"]
    assert "Kitchen" in run({}, tools.Ctx("phone~lounge")) and len(sent) == 2
    assert "No stickers yet" in run({"action": "progress"}, tools.Ctx("phone"))


def test_a_childs_own_tablet_may_brush(monkeypatch):
    monkeypatch.setattr(access, "limited", lambda did: True)
    access.check_route("kid", "POST", "/api/v1/brushing")
    with pytest.raises(PermissionError): access.check_route("kid", "GET", "/api/v1/cameras")
