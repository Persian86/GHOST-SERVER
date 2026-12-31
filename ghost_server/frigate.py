"""Frigate: the camera recorder that does Guard mode's seeing (docs/FRIGATE.md).

Frigate runs beside Ghost Server on the AI PC and uses the graphics card. It watches the cameras
with a much better detector than Ghost's own (YOLOv9), knows when a car is parked rather than
arriving, recognises the family's faces (trained on Frigate's own page) and reads number plates.

Ghost keeps the parts only Ghost does: following a person from camera to camera, describing them,
deciding who's family, and telling the household. This module:
  · writes Frigate's camera setup from Ghost's own camera list (camera addresses stay on this PC:
    they go straight to Frigate's local API, never into the repository);
  · listens to Frigate's live events over its local websocket and hands them to Guard;
  · says which cameras Frigate is covering, so Guard's own detector stands down for those and
    takes over again by itself if Frigate stops.

Only Frigate's local, unauthenticated port (127.0.0.1:5000) is used: the docker setup publishes it
on this PC only. Frigate's own page for people is the logged-in one on port 8971.
"""
from __future__ import annotations

import json
import re
import threading
import time
from urllib.parse import unquote, urlsplit

from . import cameras, store

ENABLED = "frigate_enabled"
URL = "frigate_url"
PLATES = "frigate_plates"              # "Alex's car = ABC123" lines
MAP = "frigate_cameras"                # {frigate camera name: Ghost camera name}
EXCLUDE = "frigate_exclude"            # cameras Frigate never gets (comma-separated names); Guard watches them itself
NO_AUDIO = "frigate_no_audio"         # cameras whose microphone Frigate shouldn't listen to (comma-separated names)
DEFAULT_URL = "http://127.0.0.1:5000"
MODEL_PATH = "/config/model_cache/yolov9-s-320.onnx"
STALE = 180                            # no word from Frigate for this long: Guard watches by itself again
_PLATE = re.compile(r"^[A-Z0-9][A-Z0-9 -]{1,11}$")

_state = {"connected": False, "last": 0.0, "error": "", "zones": {}, "zones_at": 0.0}
_lock = threading.Lock()
_handlers: list = []                   # guard registers its event handler here


# ── settings ────────────────────────────────────────────────────────────────
def enabled() -> bool:
    return store.get(ENABLED) is True


def base_url() -> str:
    url = str(store.get(URL) or DEFAULT_URL).strip().rstrip("/")
    p = urlsplit(url)
    if p.scheme != "http" or not p.hostname or p.username or p.password or p.query or p.fragment:
        return DEFAULT_URL
    return url


def plates() -> dict[str, list[str]]:
    """{"Alex's car": ["ABC123"]} from the admin page's lines."""
    out: dict[str, list[str]] = {}
    for line in str(store.get(PLATES) or "").splitlines():
        name, _, plate = line.partition("=")
        name, plate = name.strip()[:40], re.sub(r"\s+", "", plate.strip().upper())
        if name and _PLATE.match(plate):
            out.setdefault(name, []).append(plate)
    return out


def save_plates(text: str) -> None:
    lines = [l.strip() for l in str(text or "").splitlines() if l.strip()][:20]
    for l in lines:
        name, _, plate = l.partition("=")
        if not name.strip() or not _PLATE.match(re.sub(r"\s+", "", plate.strip().upper())):
            raise ValueError(f"Couldn't read {l!r}: write it as  Name = PLATE  (e.g.  Alex's car = ABC123)")
    store.put(PLATES, "\n".join(lines))


def excluded() -> list[str]:
    return [n.strip() for n in str(store.get(EXCLUDE) or "").split(",") if n.strip()]


def save_excluded(text: str) -> None:
    store.put(EXCLUDE, ", ".join(n.strip()[:60] for n in str(text or "").split(",") if n.strip())[:500])


_now: dict = {"at": 0.0, "cams": []}


def camera_names() -> dict[str, str]:
    """{frigate camera: what Ghost calls it today}. The saved names are from the day the setup was sent; a camera renamed
    since must come through under its new name, or Guard doesn't know it and drops everything Frigate sees there."""
    saved = dict(store.get(MAP) or {})
    if saved and time.time() - _now["at"] > 60:
        _now["at"] = time.time()                       # first, so many events at once don't all ask Home Assistant
        try:
            _now["cams"] = cameras.all_cameras() or _now["cams"]
        except Exception:  # noqa: BLE001 — Home Assistant is away: the names it had last still hold
            pass
    cams = _now["cams"]
    return {f: next((c.name for c in cams if c.name == n), None) or next((c.name for c in cams if cameras.same(c, n)), n)
            for f, n in saved.items()}


# ── the camera setup Frigate runs from ──────────────────────────────────────
def slug(name: str) -> str:
    return re.sub(r"_+", "_", re.sub(r"[^a-z0-9]+", "_", name.lower())).strip("_") or "camera"


def for_frigate(url: str) -> str:
    """Frigate URL-encodes the camera password itself (escape_special_characters), so hand it the
    password plain: an already-encoded one (%21…) would be encoded twice and the camera says 401."""
    m = re.match(r"^(rtsps?://)([^:/@]+):([^@]*)@(.*)$", url)
    return f"{m.group(1)}{m.group(2)}:{unquote(m.group(3))}@{m.group(4)}" if m else url


def managed(cams: list | None = None) -> dict:
    """The parts of Frigate's config Ghost looks after. Everything else (zones, masks, motion
    settings, users) is Alex's, set on Frigate's page, and is kept when Ghost sends an update."""
    from . import camera_rtc
    cams = cams if cams is not None else cameras.all_cameras()
    cfg_cams, names = {}, {}
    from . import homewatch
    skip = excluded()
    # cameras without a microphone (or ones you'd rather didn't listen): "Camera A, Camera B"
    no_audio = [n.strip() for n in str(store.get(NO_AUDIO) or "").split(",") if n.strip()]
    for cam in cams:
        if any(cameras.same(cam, n) for n in skip):
            continue                                   # left out on purpose (an indoor or private camera)
        detect = camera_rtc.source(cam, "main") or camera_rtc.source(cam)
        if not detect or not detect.lower().startswith(("rtsp://", "rtsps://")):
            continue                                   # Frigate needs the camera's own video stream
        name = slug(cam.name)
        while name in names and names[name] != cam.name:
            name += "_2"
        names[name] = cam.name
        listen = not any(cameras.same(cam, n) for n in no_audio)
        cfg_cams[name] = {
            "ffmpeg": {"inputs": [{"path": for_frigate(detect), "roles": ["detect", "audio"] if listen else ["detect"]}]},
            "detect": {"enabled": True, "width": 1280, "height": 720, "fps": 5},
            # its microphone: smoke alarms and breaking glass (homewatch.py reads these)
            "audio": {"enabled": listen, **({"listen": homewatch.LISTEN} if listen else {})},
        }
    known = plates()
    return {
        "names": names,
        "config": {
            "mqtt": {"enabled": False},                   # Ghost listens on Frigate's own websocket
            "detectors": {"onnx": {"type": "onnx"}},      # the graphics card, via the -tensorrt image
            "model": {"model_type": "yolo-generic", "width": 320, "height": 320, "input_tensor": "nchw",
                      "input_dtype": "float", "path": MODEL_PATH, "labelmap_path": "/labelmap/coco-80.txt"},
            "ffmpeg": {"hwaccel_args": "preset-nvidia", "input_args": "preset-rtsp-generic"},
            "objects": {"track": ["person", "car", "motorcycle", "dog", "cat"],
                        "filters": {"person": {"min_score": 0.5, "threshold": 0.75},
                                    "car": {"min_score": 0.5, "threshold": 0.75},
                                    "dog": {"min_score": 0.5, "threshold": 0.7},
                                    "cat": {"min_score": 0.5, "threshold": 0.7}}},
            "record": {"enabled": False},
            "snapshots": {"enabled": True, "bounding_box": True, "retain": {"default": 7}},
            "face_recognition": {"enabled": True, "model_size": "large"},
            "lpr": {"enabled": True, **({"known_plates": known, "match_distance": 1} if known else {})},
            "cameras": cfg_cams,
        },
    }


def _merge(old: dict, new: dict) -> dict:
    out = dict(old)
    for k, v in new.items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def build(existing_yaml: str = "", cams: list | None = None) -> tuple[str, dict]:
    """→ (Frigate config YAML, {frigate camera: Ghost camera}). Keeps Alex's own settings."""
    import yaml
    try:
        old = yaml.safe_load(existing_yaml or "") or {}
    except yaml.YAMLError:
        old = {}
    if not isinstance(old, dict):
        old = {}
    m = managed(cams)
    if not m["names"]:
        raise ValueError("None of Ghost's cameras has a direct video address (rtsp://…). Add them on the "
                         "Cameras card first: Frigate reads the cameras' own streams.")
    previous = set(camera_names())
    cfg = _merge(old, m["config"])
    cfg["detectors"] = m["config"]["detectors"]         # only the graphics card (Frigate's starter file adds others)
    cfg["model"] = m["config"]["model"]
    for name in list((cfg.get("cameras") or {})):
        if name in previous and name not in m["names"]:
            del cfg["cameras"][name]                   # a camera Ghost set up earlier that's gone now
    if "lpr" in cfg and not plates():
        cfg["lpr"].pop("known_plates", None)
    return yaml.safe_dump(cfg, sort_keys=False, allow_unicode=True), m["names"]


def _http():
    import httpx
    return httpx.Client(base_url=base_url(), timeout=20)


def push() -> dict:
    """Send the camera setup to Frigate and restart it. Returns {cameras: [...]}."""
    with _http() as c:
        r = c.get("/api/config/raw")
        existing = r.json() if r.status_code == 200 else ""
        text, names = build(existing if isinstance(existing, str) else "")
        r = c.post("/api/config/save", params={"save_option": "restart"}, content=text.encode(),
                   headers={"Content-Type": "text/plain"})
        try:
            body = r.json()
        except ValueError:
            body = {}
        if r.status_code != 200 or body.get("success") is False:
            raise ValueError("Frigate didn't accept the setup: " + str(body.get("message") or r.status_code)[:300])
    store.put(MAP, names)
    store.add_security_event(f"Camera setup sent to Frigate ({len(names)} cameras)", level="ok")
    return {"cameras": sorted(names.values())}


def snapshot(event_id: str, crop: bool = False) -> bytes:
    if not re.fullmatch(r"[0-9.]+-[a-z0-9]+", event_id or ""):
        return b""
    try:
        with _http() as c:
            r = c.get(f"/api/events/{event_id}/snapshot.jpg",
                      params={"crop": 1} if crop else {"bbox": 1})
            return r.content if r.status_code == 200 and r.content[:2] == b"\xff\xd8" else b""
    except Exception:  # noqa: BLE001
        return b""


def latest(cam, like: bytes = b"") -> bytes:
    """Frigate's newest picture of this camera, or b"". It's sharper than Home Assistant's. Frigate may have squeezed it to
    16:9, which spoils faces, so it gets the shape of [like] back."""
    if not healthy() or not (name := next((n for n, shown in camera_names().items() if cameras.same(cam, shown)), "")):
        return b""
    try:
        import io

        from PIL import Image
        with _http() as c:
            r = c.get(f"/api/{name}/latest.jpg", params={"quality": 90}, timeout=3)
        if r.status_code != 200 or r.content[:2] != b"\xff\xd8":
            return b""
        if not like:
            return r.content
        w, h = Image.open(io.BytesIO(like)).size
        im = Image.open(io.BytesIO(r.content)).convert("RGB")
        if abs(im.width / im.height - w / h) < .02:
            return r.content
        out = io.BytesIO()
        im.resize((round(im.height * w / h), im.height)).save(out, "JPEG", quality=92)
        return out.getvalue()
    except Exception:  # noqa: BLE001
        return b""


def zones(frigate_camera: str) -> list[str]:
    """Zones drawn for this camera on Frigate's page (cached for 5 minutes)."""
    now = time.time()
    if now - _state["zones_at"] > 300:
        try:
            with _http() as c:
                cfg = c.get("/api/config").json()
            _state["zones"] = {n: list((v.get("zones") or {}).keys()) for n, v in (cfg.get("cameras") or {}).items()}
        except Exception:  # noqa: BLE001
            pass
        _state["zones_at"] = now
    return _state["zones"].get(frigate_camera, [])


# ── live events ─────────────────────────────────────────────────────────────
def healthy(now: float | None = None) -> bool:
    now = now or time.time()
    return enabled() and _state["connected"] and now - _state["last"] < STALE


def covers(cam) -> bool:
    """Is Frigate watching this camera for Guard right now?"""
    return healthy() and any(cameras.same(cam, n) for n in camera_names().values())


def on_event(handler) -> None:
    if handler not in _handlers:
        _handlers.append(handler)


def handle(message: dict) -> None:
    """One websocket message from Frigate: {"topic": "events", "payload": "<json>"}."""
    with _lock:
        _state["last"] = time.time()
    if message.get("topic") != "events":
        return
    payload = message.get("payload")
    try:
        ev = json.loads(payload) if isinstance(payload, str) else payload
    except ValueError:
        return
    if not isinstance(ev, dict) or not isinstance(ev.get("after"), dict):
        return
    cam = camera_names().get(str(ev["after"].get("camera") or ""))
    if not cam:
        return
    for h in list(_handlers):
        try:
            h(ev, cam)
        except Exception:  # noqa: BLE001 — one bad event never stops the listener
            pass


def _listen() -> None:
    from websockets.sync.client import connect
    wait = 5
    while True:
        if not enabled():
            _state["connected"] = False
            time.sleep(15)
            continue
        url = "ws" + base_url()[4:] + "/ws"
        try:
            with connect(url, open_timeout=10, max_size=4 * 1024 * 1024) as ws:
                _state.update(connected=True, error="", last=time.time())
                wait = 5
                while enabled():
                    try:
                        raw = ws.recv(timeout=30)
                    except TimeoutError:
                        continue
                    try:
                        handle(json.loads(raw))
                    except ValueError:
                        continue
        except Exception as e:  # noqa: BLE001
            _state["error"] = f"{type(e).__name__}: {str(e)[:120]}"
        _state["connected"] = False
        time.sleep(wait)
        wait = min(60, wait * 2)


def status() -> dict:
    return {"enabled": enabled(), "connected": healthy(), "error": "" if healthy() else _state["error"],
            "url": base_url(), "cameras": sorted(camera_names().values()), "plates": str(store.get(PLATES) or ""),
            "excluded": ", ".join(excluded()), "no_audio": str(store.get(NO_AUDIO) or "")}


def frames() -> dict[str, float]:
    """{camera: pictures a second Frigate is getting from it}. 0 = it's set up but nothing arrives."""
    try:
        with _http() as c:
            got = c.get("/api/stats").json().get("cameras") or {}
        return {shown: round(float((got.get(name) or {}).get("camera_fps") or 0), 1) for name, shown in camera_names().items()}
    except Exception:  # noqa: BLE001 — Frigate isn't answering: status() says so
        return {}


def save_no_audio(text: str) -> None:
    store.put(NO_AUDIO, ", ".join(n.strip()[:60] for n in str(text or "").split(",") if n.strip())[:500])


def boot() -> None:
    threading.Thread(target=_listen, daemon=True, name="frigate-events").start()
