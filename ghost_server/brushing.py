"""Toothbrush mode: two minutes of brushing along with Ghost, on a tablet.

A tablet opens /brush/<token>, a page that lasts half an hour (like a camera view: the link is the permission).
Ghost brushes one corner of his mouth at a time while one of the household's own songs plays. Finishing earns a
sticker for that morning or night, and stickers unlock hats and brushes.

The songs are uploaded on the admin page and stay in Ghost's data folder: they are never part of this repo. Each
is cut to exactly two minutes on the way in. With no songs, the page plays its own tune.
"""
from __future__ import annotations

import datetime as dt
import json
import random
import re
import secrets
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response

from . import config, store
from .auth import _ip, admin_auth, device_auth

SECONDS = 120
LINK_FOR = 1800
RATE = 44100
MAX_SONG, MAX_SONGS = 15 * 1024 * 1024, 40
STATIC = Path(__file__).parent / "static" / "brush"
ASSETS = {"ghost.js": "text/javascript", "song.js": "text/javascript", "newyear.js": "text/javascript", "fredoka.woff2": "font/woff2",
          "FREDOKA-LICENSE.txt": "text/plain"}
STICKERS = ("Star", "Tooth", "Rainbow", "Planet", "Heart", "Rocket")
# what Ghost can wear and brush with → how many stickers it takes
HATS = {"none": 0, "party": 0, "bunny": 0, "beanie": 0, "crown": 6, "wizard": 20}
BRUSHES = {"mint": 0, "candy": 0, "rainbow": 0, "gold": 12, "galaxy": 30}
NAMES = {"crown": "a crown", "wizard": "a wizard hat", "gold": "a gold brush", "galaxy": "a galaxy brush"}
# Songs whose beat has been measured: times table → (seconds long, beats a minute, first beat, bars before it repeats)
KNOWN = {1: (211.4, 160.05, .369, 0), 2: (187.1, 136.03, .441, 0), 3: (151.0, 130.05, .19, 0), 4: (143.5, 158.59, .359, 0),
         5: (185.5, 160.52, .314, 0), 6: (132.5, 129.69, .145, 0), 7: (52.1, 121.48, .105, 26), 8: (57.3, 137.38, .198, 32),
         9: (122.7, 150.02, .168, 0), 10: (141.5, 114.94, .413, 0), 11: (140.9, 120.17, .356, 0), 12: (85.0, 138.04, .041, 48)}
SCHEMA = """CREATE TABLE IF NOT EXISTS brushed(day TEXT NOT NULL,half TEXT NOT NULL,sticker TEXT NOT NULL,at REAL NOT NULL,
 PRIMARY KEY(day,half));
CREATE TABLE IF NOT EXISTS brush_songs(id TEXT PRIMARY KEY,title TEXT NOT NULL,bpm REAL NOT NULL,first REAL NOT NULL);"""
CSP = ("default-src 'none'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; font-src 'self'; "
       "img-src 'self' data:; connect-src 'self'; media-src 'self' blob:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
router = APIRouter()
_lock = threading.RLock()
_preparing = threading.Lock()          # one song at a time: decoding is the heavy part


@dataclass
class Link:
    until: float
    started: float = 0.0
    party: dict | None = None         # {"at", "year", "sound"}: a New Year countdown (newyear.py), not brushing


_links: dict[str, Link] = {}


def schema() -> None:
    store._con().executescript(SCHEMA)


def folder() -> Path:
    return config.DATA_DIR / "brush-songs"


# ── the link ─────────────────────────────────────────────────────────────────
def issue(party: dict | None = None, until: float = 0) -> str:
    now, tok = time.time(), secrets.token_urlsafe(18)
    with _lock:
        for k in [k for k, v in _links.items() if v.until <= now]:
            _links.pop(k)
        _links[tok] = Link(until or now + LINK_FOR, party=party)
    return tok


def _link(tok: str) -> Link:
    with _lock:
        v = _links.get(tok)
    if v is None or v.until <= time.time():
        raise HTTPException(410, "This page has closed. Open Toothbrush mode again.")
    return v


# ── stickers ─────────────────────────────────────────────────────────────────
def slot(now: dt.datetime | None = None) -> tuple[dt.date, str]:
    """The day and half a brush counts for: before 3 am is still last night, and night starts at 3 pm."""
    if now is None:
        from .quiet import _local
        now = _local()
    if now.hour < 3:
        return now.date() - dt.timedelta(days=1), "night"
    return now.date(), "morning" if now.hour < 15 else "night"


def streak(done: set[tuple[str, str]], day: dt.date) -> int:
    """Whole days in a row, morning and night. Today counts once both are done, and doesn't break it before then."""
    whole = lambda d: {(d.isoformat(), "morning"), (d.isoformat(), "night")} <= done
    n, d = 0, day if whole(day) else day - dt.timedelta(days=1)
    while whole(d):
        n, d = n + 1, d - dt.timedelta(days=1)
    return n


def progress() -> dict:
    schema()
    rows = {(r["day"], r["half"]): r["sticker"] for r in store.q("SELECT day,half,sticker FROM brushed")}
    day, half = slot()
    monday = day - dt.timedelta(days=day.weekday())
    total = len(rows)
    week = [{h: rows.get(((monday + dt.timedelta(days=i)).isoformat(), h), "") for h in ("morning", "night")} for i in range(7)]
    ahead = sorted((need, k) for k, need in {**HATS, **BRUSHES}.items() if need > total)
    look = store.get("brush_look") or {}
    hat, brush = look.get("hat"), look.get("brush")
    return {"total": total, "week": week, "today": day.weekday(), "half": half, "done": (day.isoformat(), half) in rows,
            "streak": streak(set(rows), day), "this_week": sum(bool(v) for d in week for v in d.values()),
            "next": {"left": ahead[0][0] - total, "what": NAMES[ahead[0][1]]} if ahead else None,
            "hats": {k: max(0, n - total) for k, n in HATS.items()}, "brushes": {k: max(0, n - total) for k, n in BRUSHES.items()},
            "hat": hat if hat in HATS and HATS[hat] <= total else "party",
            "brush": brush if brush in BRUSHES and BRUSHES[brush] <= total else "mint"}


def finish(tok: str, sticker: str) -> dict:
    """One sticker for each morning and night, and only for brushing the whole two minutes."""
    ln = _link(tok)
    if sticker not in STICKERS:
        raise HTTPException(400, "Choose one of the stickers")
    before = progress()
    with _lock:
        if not ln.started or time.time() - ln.started < SECONDS - 5:
            raise HTTPException(409, "Brush for the whole two minutes first")
        ln.started = 0.0
    day, half = slot()
    store.x("INSERT INTO brushed VALUES(?,?,?,?) ON CONFLICT(day,half) DO UPDATE SET sticker=excluded.sticker",
            (day.isoformat(), half, sticker, time.time()))
    after = progress()
    won = [k for k, n in {**HATS, **BRUSHES}.items() if before["total"] < n <= after["total"]]
    return {**after, "won": [NAMES[k] for k in won]}


def spoken() -> str:
    p = progress()
    if not p["total"]:
        return "No stickers yet. The first one comes from brushing for the whole two minutes in Toothbrush mode."
    s = f"{p['this_week']} sticker{'' if p['this_week'] == 1 else 's'} this week and {p['total']} altogether."
    if p["streak"]:
        s += f" {p['streak']} whole day{'' if p['streak'] == 1 else 's'} in a row, morning and night."
    s += f" {'Already brushed' if p['done'] else 'Not brushed yet'} this {p['half']}."
    return s + (f" {p['next']['left']} more for {p['next']['what']}." if p["next"] else "")


# ── songs ────────────────────────────────────────────────────────────────────
def songs() -> list[dict]:
    schema()
    return [dict(r) for r in store.q("SELECT id,title,bpm,first FROM brush_songs") if (folder() / f"{r['id']}.mp3").is_file()]


def deal() -> dict | None:
    """A random song, from a shuffled pile: every one gets a turn before any comes round again."""
    have = {s["id"]: s for s in songs()}
    if not have:
        return None
    with _lock:
        saved = store.get("brush_pile") or {}
        pile, last = [i for i in saved.get("pile", []) if i in have], saved.get("last")
        if not pile:
            pile = random.sample(sorted(have), len(have))
            if len(pile) > 1 and pile[0] == last:
                pile.append(pile.pop(0))
        pick = pile.pop(0)
        store.put("brush_pile", {"pile": pile, "last": pick})
    return have[pick]


def _title(name: str) -> tuple[str, int]:
    stem = re.sub(r"[_\-\s]+", " ", Path(name).stem).strip()
    m = re.search(r"\b(\d{1,2}) times tables?\b(.*)", stem, re.I)
    if m:
        mix = re.sub(r"\s*\b\d{4,}\b.*$", "", m[2]).strip().lower()          # the download site's number
        return f"{int(m[1])} times table" + (f", {mix}" if mix else ""), int(m[1])
    return re.sub(r"\s*\b\d{5,}\b\s*$", "", stem)[:60] or "Song", 0


def fit(y: np.ndarray, bpm: float = 0, bars: int = 0) -> np.ndarray:
    """Exactly two minutes: a short song starts again on the bar over its own tail, a long one fades out."""
    n = SECONDS * RATE
    out = np.zeros((n, 2), "float32")
    step = round(bars * 4 * 60 / bpm * RATE) if bars and bpm else len(y)
    at = 0
    while at < n:
        m = min(len(y), n - at)
        out[at:at + m] += y[:m]
        at += max(step, RATE)
        if len(y) >= n:
            break
    fade = int(3 * RATE)
    out[-fade:] *= (np.cos(np.linspace(0, np.pi, fade)) * .5 + .5)[:, None].astype("float32")
    return out


def _ffmpeg(args: list[str]) -> subprocess.CompletedProcess:
    r = subprocess.run(["ffmpeg", "-hide_banner", "-nostdin", *args], capture_output=True, timeout=180)
    if r.returncode:
        raise ValueError("That file couldn't be read as music")
    return r


def add_song(data: bytes, name: str) -> dict:
    if not (data[:3] == b"ID3" or (len(data) > 2 and data[0] == 0xFF and data[1] & 0xE0 == 0xE0)):
        raise ValueError("Choose an MP3 file")
    title, table = _title(name)
    with _preparing, tempfile.TemporaryDirectory() as tmp:
        have = {s["title"]: s["id"] for s in songs()}
        if len(have) >= MAX_SONGS and title not in have:
            raise ValueError(f"That's the most songs it can hold ({MAX_SONGS})")
        src, raw, out = Path(tmp) / "in.mp3", Path(tmp) / "cut.f32", Path(tmp) / "out.mp3"
        src.write_bytes(data)
        # -f mp3 on the way in: the bytes decide nothing about which reader ffmpeg uses
        pcm = _ffmpeg(["-v", "error", "-f", "mp3", "-i", str(src), "-t", "240", "-vn", "-ac", "2", "-ar", str(RATE), "-f", "f32le", "-"]).stdout
        y = np.frombuffer(pcm[:len(pcm) // 8 * 8], "<f4").reshape(-1, 2)
        if len(y) < 10 * RATE:
            raise ValueError("That song is too short")
        known = KNOWN.get(table)
        if known and abs(known[0] - len(y) / RATE) > 1:
            known = None                                   # another recording: its beat isn't known
        bpm, first, bars = known[1:] if known else (120.0, 0.0, 0)
        cut = fit(y, bpm, bars)
        cut.tofile(raw)
        read = ["-f", "f32le", "-ar", str(RATE), "-ac", "2", "-i", str(raw)]
        heard = re.findall(r"I:\s+(-?[\d.]+) LUFS", _ffmpeg([*read, "-af", "ebur128", "-f", "null", "-"]).stderr.decode("utf-8", "replace"))
        gain = -16 - float(heard[-1]) if heard else 0
        peak = float(np.abs(cut).max()) or 1
        gain = max(-30.0, min(gain, 20 * np.log10(.95 / peak)))
        _ffmpeg(["-v", "error", "-y", *read, "-af", f"volume={gain:.2f}dB", "-map_metadata", "-1", "-b:a", "128k", str(out)])
        sid = have.get(title) or secrets.token_hex(6)
        folder().mkdir(parents=True, exist_ok=True)
        part = folder() / f"{sid}.part"
        part.write_bytes(out.read_bytes())
        part.replace(folder() / f"{sid}.mp3")
    store.x("INSERT INTO brush_songs VALUES(?,?,?,?) ON CONFLICT(id) DO UPDATE SET title=excluded.title,bpm=excluded.bpm,first=excluded.first",
            (sid, title, bpm, first))
    return {"id": sid, "title": title, "beat": bool(known)}


def remove_song(sid: str) -> None:
    schema()
    if store.q("SELECT id FROM brush_songs WHERE id=?", (sid,)):
        store.x("DELETE FROM brush_songs WHERE id=?", (sid,))
        (folder() / f"{sid}.mp3").unlink(missing_ok=True)


# ── routes ───────────────────────────────────────────────────────────────────
@router.post("/api/v1/brushing")
def brushing_open(dev: dict = Depends(device_auth)):
    """A link to brush along with Ghost, for a tablet's Toothbrush tile."""
    return {"path": "/brush/" + issue(), "title": "Toothbrush mode"}


@router.get("/brush/assets/{name}")
def brush_asset(name: str):
    if name not in ASSETS:
        raise HTTPException(404, "not found")
    return FileResponse(STATIC / name, media_type=ASSETS[name],
                        headers={"Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff"})


@router.get("/brush/{tok}", response_class=HTMLResponse)
def brush_page(tok: str):
    head = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "Content-Security-Policy": CSP}
    try:
        ln = _link(tok)
    except HTTPException as e:
        return HTMLResponse("<body style='background:#050818;color:#b9c8e6;font:22px sans-serif;padding:40px'>" + str(e.detail) + "</body>",
                            410, headers=head)
    page = (STATIC / "index.html").read_text(encoding="utf-8")
    if ln.party:
        page = page.replace("<!--party-->", '<script src="assets/newyear.js"></script>').replace("<title>Toothbrush mode", "<title>New Year")
    return HTMLResponse(page, headers=head)


@router.get("/brush/{tok}/state")
def brush_state(tok: str):
    ln = _link(tok)
    if ln.party:
        return JSONResponse({"left": ln.party["at"] - time.time(), "year": ln.party["year"], "sound": ln.party["sound"]},
                            headers={"Cache-Control": "no-store"})
    return JSONResponse({**progress(), "song": deal()}, headers={"Cache-Control": "no-store"})


@router.get("/brush/{tok}/say")
def brush_say(tok: str):
    """Ghost's own voice for midnight."""
    from . import speech
    if not _link(tok).party:
        raise HTTPException(404, "not found")
    try:
        return Response(speech.make("Happy New Year, everyone!"), media_type="audio/wav", headers={"Cache-Control": "no-store"})
    except Exception as e:  # noqa: BLE001 — the fireworks don't need it
        raise HTTPException(503, "No voice right now") from e


@router.get("/brush/{tok}/song/{sid}")
def brush_song(tok: str, sid: str):
    _link(tok)
    path = folder() / f"{sid}.mp3"
    if not re.fullmatch(r"[0-9a-f]{12}", sid) or not path.is_file():
        raise HTTPException(404, "no such song")
    return FileResponse(path, media_type="audio/mpeg", headers={"Cache-Control": "private, max-age=86400", "X-Content-Type-Options": "nosniff"})


@router.post("/brush/{tok}/start")
def brush_start(tok: str):
    ln = _link(tok)
    if ln.party:
        raise HTTPException(400, "Not a toothbrush page")
    with _lock:
        ln.started = time.time()
        ln.until = max(ln.until, ln.started + LINK_FOR)
    return {"ok": True}


async def _small(request: Request) -> dict:
    raw = b""
    async for chunk in request.stream():
        raw += chunk
        if len(raw) > 500:
            raise HTTPException(413, "too long")
    try:
        body = json.loads(raw)
    except ValueError:
        body = None
    if not isinstance(body, dict):
        raise HTTPException(400, "bad request")
    return body


@router.post("/brush/{tok}/look")
async def brush_look(tok: str, request: Request):
    _link(tok)
    body, total = await _small(request), progress()["total"]
    hat, brush = str(body.get("hat")), str(body.get("brush"))
    if HATS.get(hat, 10**6) > total or BRUSHES.get(brush, 10**6) > total:
        raise HTTPException(400, "Not unlocked yet")
    store.put("brush_look", {"hat": hat, "brush": brush})
    return {"ok": True}


@router.post("/brush/{tok}/done")
async def brush_done(tok: str, request: Request):
    _link(tok)
    return finish(tok, str((await _small(request)).get("sticker")))


@router.get("/admin/api/brushing")
def brushing_admin(_: bool = Depends(admin_auth)):
    p = progress()
    return {"songs": sorted(({"id": s["id"], "title": s["title"]} for s in songs()),
                            key=lambda s: [int(x) if x.isdigit() else x for x in re.split(r"(\d+)", s["title"].lower())]),
            "total": p["total"], "this_week": p["this_week"], "streak": p["streak"]}


@router.post("/admin/api/brushing/song")
async def brushing_admin_song(request: Request, name: str = "song.mp3", _: bool = Depends(admin_auth)):
    import asyncio
    from . import security
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_SONG:
            raise HTTPException(413, "That song is too big (15 MB at most)")
        chunks.append(chunk)
    try:
        got = await asyncio.to_thread(add_song, b"".join(chunks), name[:200])
    except (ValueError, subprocess.TimeoutExpired) as e:
        raise HTTPException(400, str(e) if isinstance(e, ValueError) else "That song took too long to prepare")
    security.log(f"Toothbrush song added: {got['title']}", _ip(request))
    return got


@router.post("/admin/api/brushing")
def brushing_admin_set(body: dict, _: bool = Depends(admin_auth)):
    """{remove: song id}"""
    remove_song(str(body.get("remove") or ""))
    return brushing_admin(True)
