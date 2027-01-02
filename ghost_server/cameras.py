"""Security cameras — live view on any Ghost device, and "is anyone at the door?".

Two kinds of camera, shown together:
  • Home Assistant cameras (camera.* entities) — streamed through Home Assistant,
    so camera passwords stay in HA.
  • Other cameras / NVR channels over RTSP (Reolink, Hikvision, Dahua, UniFi,
    Tapo, Eufy…) — listed on the admin page as  Name = rtsp://user:pass@ip:554/…
    and turned into a browser-friendly MJPEG stream by ffmpeg on the server.

Devices never get camera passwords or the HA token. To show a feed, the server
issues a short-lived view link (/cam/<token>) and tells the device to open it.
"""
from __future__ import annotations

import asyncio
import base64
import re
import secrets
import threading
import time
from dataclasses import dataclass

from . import store

VIEW_TTL = 30 * 60          # a view link works for 30 minutes
FFMPEG_FPS = 6


@dataclass
class Cam:
    id: str          # "camera.front_door" (Home Assistant) or "rtsp:front-gate"
    name: str
    source: str      # "ha" | "rtsp"
    url: str = ""    # rtsp only
    area: str = ""   # the Home Assistant room it's in ("Garden"), so "show the garden" finds it
    aka: frozenset = frozenset()   # everything it answers to, as key()s: its name, its entity, names it had before


# ── the camera list ──────────────────────────────────────────────────────────
def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-") or "camera"


def rtsp_cameras(setting: str = "rtsp_cameras") -> list[Cam]:
    out = []
    for line in str(store.get(setting) or "").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, url = (p.strip() for p in line.split("=", 1))
        if url.lower().startswith(("rtsp://", "rtsps://", "http://", "https://")) and name:
            out.append(Cam("rtsp:" + _slug(name), name, "rtsp", url))
    return out


def ha_cameras() -> list[Cam]:
    if not store.get("ha_token"):
        return []
    from .tools.home import _req
    try:
        states = _req("GET", "/api/states").json()
    except Exception:  # noqa: BLE001
        return []
    rooms = _areas()
    return [Cam(s["entity_id"], tidy(s.get("attributes", {}).get("friendly_name") or s["entity_id"]), "ha",
                area=rooms.get(s["entity_id"], ""))
            for s in states if s["entity_id"].startswith("camera.") and s.get("state") != "unavailable"
            and not is_map(s)]


# Reolink names each stream "<camera> Fluent / Balanced / Clear"; people just say the camera's name.
_STREAM_WORDS = re.compile(r"(\s+(snapshots?|fluent|balanced|clear|sub|main|stream))+\s*$", re.I)


def tidy(name: str) -> str:
    name = str(name).strip()
    short = _STREAM_WORDS.sub("", name).strip()
    short = short or name
    return short[:1].upper() + short[1:]


def front_door(cams: list[Cam] | None = None) -> str:
    """The camera for Home's doorbell panel: the one set in admin (Front door → camera), else the doorbell by name."""
    cams = cams if cams is not None else all_cameras()
    from . import door
    picked = [c for c in door.door_cameras() if c in cams]
    if picked:
        return picked[0].name
    def words(c: Cam) -> str:
        return re.sub(r"[^a-z]+", " ", (c.name + " " + c.id).lower())
    for want in ("doorbell", "door bell", "front door", "front", "door", "porch", "entry"):
        for c in cams:
            if want in words(c) or want.replace(" ", "") in words(c).replace(" ", ""):
                return c.name
    return ""


# Robot vacuums publish their floor map as a Home Assistant camera; it isn't a security camera.
_MAP_WORDS = re.compile(r"(^|[^a-z])(map|maps|vacuum|robovac|robo vac|roborock|dreame|valetudo|deebot|roomba|"
                        r"eufy clean|xiaomi cloud map|floor ?plan)([^a-z]|$)")
_MAP_ATTRS = {"calibration_points", "vacuum_position", "charger_position", "map_name", "rooms", "zones", "segments",
              "is_empty", "used_api", "vacuum_entity", "selected_map"}


def is_map(state: dict) -> bool:
    attrs = state.get("attributes") or {}
    text = " ".join((state.get("entity_id", ""), str(attrs.get("friendly_name", "")))).lower().replace("_", " ")
    return bool(_MAP_WORDS.search(text)) or len(_MAP_ATTRS & set(attrs)) >= 2


def _areas() -> dict[str, str]:
    """camera entity → its Home Assistant room name (one template call; empty if HA can't say)."""
    from .tools.home import _req
    tpl = "{% for s in states.camera %}{{ s.entity_id }}|{{ area_name(s.entity_id) or '' }}\n{% endfor %}"
    try:
        text = _req("POST", "/api/template", json={"template": tpl}).text
    except Exception:  # noqa: BLE001
        return {}
    return {e.strip(): a.strip() for e, _, a in (l.partition("|") for l in text.splitlines()) if e.strip()}


SEEN = "camera_names_seen"             # {entity: [key(name) it has had]}, so what was saved under an old name still finds it
ALIASES = "camera_aliases"             # {key(old name): new name}, from renaming one on the admin page


def key(text: str) -> str:
    """A camera's name without the parts that come and go: "FRONT GATE", "Frontgate Fluent" and camera.front_gate_fluent are one."""
    text = _STREAM_WORDS.sub("", re.sub(r"^(camera\.|rtsp:)", "", str(text or "").strip().lower()).replace("_", " ").replace("-", " "))
    words = re.findall(r"[a-z0-9]+", text)
    return "".join(w for w in words if w not in ("camera", "cam")) or "".join(words)


def is_entity(name: str) -> bool:
    """A Home Assistant id ("camera.front_gate") means that one camera and no other, whatever anything is called."""
    return str(name or "").strip().lower().startswith("camera.")


def _remember_names(cams: list[Cam]) -> dict:
    had = store.get(SEEN)
    had = {k: list(v) for k, v in had.items()} if isinstance(had, dict) else {}
    changed = False
    for c in cams:
        if c.source == "ha" and key(c.name) not in had.get(c.id, []):
            had[c.id] = (had.get(c.id, []) + [key(c.name)])[-6:]
            changed = True
    if changed:
        store.put(SEEN, had)
    return had


def link_names(cams: list[Cam]) -> list[Cam]:
    """Works out what each camera answers to. A camera's own name always wins over another one's entity or old name:
    Home Assistant keeps the first entity id for good, however often Reolink renames the camera."""
    owner: dict[str, Cam] = {}
    for c in cams:
        owner.setdefault(key(c.name), c)
    for c in cams:
        owner.setdefault(key(c.id), c)
    had = _remember_names(cams)
    for c in cams:
        for old in had.get(c.id, []):
            owner.setdefault(old, c)
    aliases = store.get(ALIASES)
    for old, new in (aliases if isinstance(aliases, dict) else {}).items():
        if key(new) in owner:
            owner.setdefault(old, owner[key(new)])
    for c in cams:
        c.aka = frozenset(k for k, v in owner.items() if v is c)
    return cams


def same(cam: Cam, name: str) -> bool:
    """Is this what somebody (or a saved setting) means by that name?"""
    text = str(name or "").strip().lower()
    if is_entity(text):
        return text == cam.id.lower()
    return bool(text) and (text in (cam.name.lower(), cam.id.lower()) or key(text) in (getattr(cam, "aka", None) or {key(cam.name), key(cam.id)}))


def all_cameras() -> list[Cam]:
    cams = link_names(ha_cameras() + rtsp_cameras())
    known = {k for c in cams for k in c.aka} | {key(c.name) for c in cams}
    ids = {c.id.lower() for c in cams}
    for cam in rtsp_cameras("camera_direct_streams"):
        if cam.name.lower() not in ids if is_entity(cam.name) else key(cam.name) not in known:
            cams.append(cam)
            known.add(key(cam.name))
    return link_names(cams)


def find(name: str, cams: list[Cam] | None = None) -> list[Cam]:
    """'front door', 'driveway', 'all' → matching cameras (all of them for 'all' / empty)."""
    cams = cams if cams is not None else all_cameras()
    n = re.sub(r"[^a-z0-9 ]", " ", str(name or "").lower()).strip()
    if not n or n in ("all", "all cameras", "cameras", "everything", "security", "the cameras"):
        return cams
    said = key(re.sub(r"^((show|me|the|my) )+", "", n))
    exact = [c for c in cams if key(c.name) == said]
    if exact:                                    # its own name: not every camera whose entity or room is like it
        return exact
    words = [w for w in n.split() if len(w) > 1 and w not in ("the", "camera", "cameras", "cam", "feed", "my", "in", "on",
                                                               "at", "of", "room", "show", "me")]
    squash = lambda t: re.sub(r"[^a-z0-9]", "", t.lower())
    asked = squash(" ".join(words))
    def score(c: Cam) -> int:
        # The camera's own name counts most, then its room: "back yard" = "BACKYARD", "garden" = in the Garden.
        hay = (c.name + " " + c.id).lower().replace("_", " ").replace("-", " ")
        room = c.area.lower()
        points = sum(2 for w in words if w in hay) + sum(1 for w in words if room and w in room)
        if asked and asked in squash(c.name + c.id):
            points += 3
        if asked and room and asked in squash(room):
            points += 2
        return points
    best = max((score(c) for c in cams), default=0)
    return [c for c in cams if best and score(c) == best]


# ── view links ───────────────────────────────────────────────────────────────
_views: dict[str, tuple[float, list[Cam]]] = {}
_vlock = threading.Lock()


def issue(cams: list[Cam]) -> str:
    tok = secrets.token_urlsafe(18)
    now = time.time()
    with _vlock:
        for k in [k for k, (exp, _) in _views.items() if exp < now]:
            _views.pop(k, None)
        _views[tok] = (now + VIEW_TTL, cams)
    return tok


def view(tok: str) -> list[Cam] | None:
    with _vlock:
        v = _views.get(tok)
    if not v or v[0] < time.time():
        return None
    return v[1]


def remaining(tok: str) -> float:
    with _vlock:
        v = _views.get(tok)
    return max(0, v[0] - time.time()) if v else 0


# ── streams ──────────────────────────────────────────────────────────────────
async def mjpeg(cam: Cam):
    """(content_type, async byte iterator) for a live MJPEG stream of this camera."""
    if cam.source == "ha":
        import httpx
        url = str(store.get("ha_url") or "").rstrip("/") + f"/api/camera_proxy_stream/{cam.id}"
        client = httpx.AsyncClient(timeout=httpx.Timeout(10, read=30), trust_env=False)
        req = client.build_request("GET", url, headers={"Authorization": f"Bearer {store.get('ha_token')}"})
        try:
            resp = await client.send(req, stream=True)
        except BaseException:
            await client.aclose()
            raise
        if resp.status_code >= 300:
            await resp.aclose(); await client.aclose()
            raise RuntimeError(f"Home Assistant said HTTP {resp.status_code}")

        async def gen():
            try:
                async for chunk in resp.aiter_raw():
                    yield chunk
            finally:
                await resp.aclose()
                await client.aclose()
        return resp.headers.get("content-type", "multipart/x-mixed-replace;boundary=frame"), gen()

    args = ["ffmpeg", "-hide_banner", "-loglevel", "error"]
    if cam.url.lower().startswith("rtsp"):
        args += ["-rtsp_transport", "tcp"]
    args += ["-fflags", "nobuffer", "-flags", "low_delay", "-probesize", "1000000", "-analyzeduration", "1000000", "-i", cam.url, "-an", "-r", str(FFMPEG_FPS), "-vf", "scale='min(1280,iw)':-2",
             "-q:v", "6", "-flush_packets", "1", "-f", "mpjpeg", "-boundary_tag", "ghostframe", "pipe:1"]
    proc = await asyncio.create_subprocess_exec(*args, stdout=asyncio.subprocess.PIPE,
                                                stderr=asyncio.subprocess.DEVNULL)

    async def gen():
        try:
            while True:
                chunk = await proc.stdout.read(65536)
                if not chunk:
                    break
                yield chunk
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
    return "multipart/x-mixed-replace;boundary=ghostframe", gen()


_CREDS = re.compile(r"(\b[a-zA-Z][a-zA-Z0-9+.-]*://)[^/@\s'\"]+@")


def redact(text: str) -> str:
    """rtsp://admin:hunter2@10.0.0.5/... → rtsp://***@10.0.0.5/... — for anything that might be
    shown or logged (errors from ffmpeg / subprocess repeat the full command line)."""
    return _CREDS.sub(r"\1***@", text or "")


def snapshot(cam: Cam, timeout: float = 15) -> bytes:
    """One JPEG from the camera, now."""
    if cam.source == "ha":
        from .tools.home import _req
        r = _req("GET", f"/api/camera_proxy/{cam.id}")
        if r.status_code >= 300:
            raise RuntimeError(f"Home Assistant said HTTP {r.status_code}")
        return r.content
    import subprocess
    args = ["ffmpeg", "-hide_banner", "-loglevel", "error"]
    if cam.url.lower().startswith("rtsp"):
        args += ["-rtsp_transport", "tcp"]
    args += ["-i", cam.url, "-frames:v", "1", "-vf", "scale='min(1280,iw)':-2", "-q:v", "4", "-f", "image2", "pipe:1"]
    try:
        out = subprocess.run(args, capture_output=True, timeout=timeout).stdout
    except subprocess.TimeoutExpired:
        # Its message repeats the whole command — camera address, password and all.
        raise RuntimeError(f"the camera didn't answer within {int(timeout)} seconds") from None
    if not out:
        raise RuntimeError("the camera didn't send a picture")
    return out


def describe(cam: Cam, question: str) -> str:
    """Claude looks at a snapshot and answers the question about it. A bedroom's picture never leaves this PC."""
    from . import bedwatch, eyes
    if bedwatch.private(cam):
        return eyes.ask_local(snapshot(cam), f"This is a picture from a camera in a bedroom at home. {question.strip() or 'What is happening?'} "
                              "Answer in one or two short sentences. If it's too dark or unclear to tell, say so.", 120, wait=20)
    from .tools.brain import claude
    img = base64.b64encode(snapshot(cam)).decode()
    q = question.strip() or "What's happening? Mention any people, vehicles, animals or deliveries."
    text, _ = claude(fast=False).complete([{"role": "user", "content": [
        {"type": "text", "text": f"This is a live snapshot from the home security camera \"{cam.name}\" "
                                 f"taken {time.strftime('%I:%M %p')}. {q} Answer in one or two short sentences "
                                 "for a voice assistant to say. If it's too dark or unclear to tell, say so."},
        {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{img}"}}]}], max_tokens=300)
    return text.strip() or "I couldn't make anything out."


# ── the viewer page ──────────────────────────────────────────────────────────
def page(tok: str, cams: list[Cam], direct: bool = True) -> str:
    import json
    from pathlib import Path
    template = Path(__file__).with_name("camera_viewer.html").read_text(encoding="utf-8")
    from . import camera_rtc
    data = json.dumps([c.name for c in cams]).replace("<", "\\u003c")
    opts = camera_rtc.options(cams)
    if not direct:                       # away from home: no WebRTC, the picture stream only
        opts = [{**o, "enabled": False, "main": False} for o in opts]
    options = json.dumps(opts)
    template = template.replace("__CAMERA_OPTIONS__", options).replace("__CAMERA_LIFETIME__", str(int(remaining(tok) * 1000)))
    template = template.replace("__CAMERA_RTC__", Path(__file__).with_name("camera_rtc.js").read_text(encoding="utf-8"))
    template = template.replace("__CAMERA_WALL__", Path(__file__).with_name("camera_wall.js").read_text(encoding="utf-8"))
    return template.replace("__CAMERA_BASE__", json.dumps("/cam/" + tok)).replace("__CAMERA_DATA__", data)
