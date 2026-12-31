"""Security Guard mode — Ghost watches every camera for people who aren't family.

    "Ghost, guard mode on"  ·  the Guard button on a phone or tablet  ·  automatically when everyone leaves
    ·  automatically overnight (the night guard: chosen hours, chosen cameras, while the family is home)

WHAT IT DOES
    Every camera is checked every couple of seconds. A cheap pixel comparison (the same
    one the camera watch uses) decides whether anything moved; only then does a local
    person detector (OpenCV's YOLOX) look for people. Each person found gets:

      • a face check against the household's face prints (faces.py) — family are skipped;
      • an appearance print (OpenCV's person re-identification model, clothes and build)
        so the same person can be followed from one camera to the next.

    A person seen twice in a row who isn't family becomes a "sighting": the household gets a
    notification with the picture (and Home Assistant's phone notifications, which reach the
    phones away from home). When that same person turns up on another camera, Ghost says so:
    "the same person is now at the Backyard camera — first seen at the Driveway 10:02 pm".

    The same detector also sees vehicles (car, motorbike, truck, bus). A vehicle that pulls up
    and stays still is reported once ("a car has pulled up at the Driveway camera: a white ute").
    Vehicles already parked (parking.py remembers where) and traffic driving past are not reported.

    Every guard alert sent to a phone says whether that phone is a Break-in controller, so the
    phone can offer a "Break-in response" button. The button only OPENS the Break-in screen:
    the person still reviews and confirms a plan there (breakin.py). Guard never starts it.

    Everything here runs on the AI PC. The optional one-line description ("a man in a dark
    hoodie") comes from the brain (Claude).

HONEST LIMITS
    Outdoor cameras often can't see a face clearly. A family member whose face isn't visible
    is reported as "someone I don't recognise" — better a false alarm than a missed stranger.
    When a face is later recognised, that person's track is marked family and goes quiet.
"""
from __future__ import annotations

import hashlib
import os
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import cameras, config, parking, store, watcher

# ── tuning ───────────────────────────────────────────────────────────────────
POLL_SECONDS = 2.0
FEED_FPS = 2                # live-video cameras: pictures a second decoded for guard mode
RECHECK_SECONDS = 20        # look for people now and then even without movement (someone standing still)
PERSON_SCORE = 0.62         # YOLOX person confidence (0.55 let shadows, bins and plants through at night)
MIN_PERSON_PX = 48          # ignore people shorter than this (far away, a few pixels)
SAME_PERSON = 0.60          # appearance-print cosine similarity for "the same person"
TRACK_FORGET = 15 * 60      # a track not seen for this long is closed
CONFIRM_HITS = 3            # frames a stranger must be seen in before an alert (no one-frame ghosts)
CONFIRM_SECONDS = 1.5       # …spread over at least this long, so a face has a few chances to be recognised
PERSON_MOVE = 0.20          # a real person moves: their box shifts by this much of its height (or grows/shrinks)
FAMILY_LOOK_SAME = 0.66     # appearance-print match to someone recognised by face earlier today (same clothes)
FAMILY_LOOK_KEEP = 12 * 3600
REALERT_SAME_CAMERA = 10 * 60
AUTO_CHECK_SECONDS = 60
VEHICLE_SCORE = 0.55        # YOLOX vehicle confidence
MIN_VEHICLE_PX = 40         # ignore vehicles shorter than this
VEHICLE_KINDS = {2: "car", 3: "motorbike", 5: "bus", 7: "truck"}     # COCO classes
VEHICLE_SAME = 0.30         # box overlap (IoU) for "the same vehicle" between looks
VEHICLE_STILL = 0.85        # overlap above this means it hasn't moved
VEHICLE_SETTLE = 8          # s a new vehicle must stand still before it's reported (traffic drives past)
VEHICLE_LEAVE = 4           # s after a parked vehicle moves off before it's believed: a flickering outline is back by then
VEHICLE_FORGET = 20 * 60    # a vehicle not seen for this long has gone
VEHICLE_PARKED = 30         # s a vehicle must stand still before its place is remembered (parking.py)

MODELS = {
    "people": ("object_detection_yolox_2022nov.onnx",
               "c5c2d13e59ae883e6af3b45daea64af4833a4951c92d116ec270d9ddbe998063", "object_detection_yolox/"),
    "reid": ("person_reid_youtu_2021nov.onnx",
             "0579683334d4b9440221606dcb461656dd0dc64143b18f48faedaced9b4f580d", "person_reid_youtureid/"),
}
ZOO = "https://github.com/opencv/opencv_zoo/raw/main/models/"


def _model_path(kind: str) -> Path:
    name, sha, folder = MODELS[kind]
    for d in (Path(os.environ.get("GHOST_MODELS", "/app/models")), config.DATA_DIR / "models"):
        p = d / name
        if p.exists() and p.stat().st_size > 1000:
            return p
    import httpx
    d = config.DATA_DIR / "models"
    d.mkdir(parents=True, exist_ok=True)
    data = httpx.get(ZOO + folder + name, follow_redirects=True, timeout=600).content
    if hashlib.sha256(data).hexdigest() != sha:
        raise RuntimeError(f"the downloaded model {name} failed its checksum")
    p = d / name
    p.write_bytes(data)
    return p


# ── the eyes: people + appearance prints (tests swap `engine` for a stand-in) ─
class Engine:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._det = self._reid = None
        self._grid = None

    def _load(self):
        import cv2
        import numpy as np
        if self._det is None:
            self._det = cv2.dnn.readNet(str(_model_path("people")))
            self._reid = cv2.dnn.readNet(str(_model_path("reid")))
            g, s = [], []
            for st in (8, 16, 32):
                n = 640 // st
                yv, xv = np.meshgrid(np.arange(n), np.arange(n), indexing="ij")
                g.append(np.stack((xv, yv), 2).reshape(-1, 2))
                s.append(np.full((n * n, 1), st))
            self._grid = (np.concatenate(g).astype(np.float32), np.concatenate(s).astype(np.float32))

    def people(self, jpeg: bytes) -> list[dict]:
        """[{box: [x, y, w, h], score, emb: [768 floats, unit length], crop: jpeg bytes}]"""
        return self.detect(jpeg)["people"]

    def detect(self, jpeg: bytes) -> dict:
        """One detector pass → {"people": [as people()], "vehicles": [{box, score, kind, crop}]}"""
        import cv2
        import numpy as np
        img = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            return {"people": [], "vehicles": []}
        with self._lock:
            self._load()
            h, w = img.shape[:2]
            r = min(640 / h, 640 / w)
            pad = np.full((640, 640, 3), 114, np.uint8)
            pad[:int(h * r), :int(w * r)] = cv2.resize(img, (int(w * r), int(h * r)))
            self._det.setInput(cv2.dnn.blobFromImage(pad, 1.0, (640, 640), swapRB=False))
            o = self._det.forward()[0]
            grid, stride = self._grid
            xy = (o[:, :2] + grid) * stride
            wh = np.exp(o[:, 2:4]) * stride
            all_boxes = np.concatenate([xy - wh / 2, wh], 1) / r

            def pick(score, threshold, limit):
                keep = score > threshold
                boxes, scores, rows = all_boxes[keep], score[keep], np.flatnonzero(keep)
                if not len(rows):
                    return []
                idx = cv2.dnn.NMSBoxes(boxes.tolist(), scores.tolist(), threshold, 0.45)
                found = []
                for i in np.array(idx).flatten()[:limit]:
                    x, y, bw, bh = [int(v) for v in boxes[i]]
                    x, y = max(0, x), max(0, y)
                    bw, bh = min(bw, w - x), min(bh, h - y)
                    found.append((x, y, bw, bh, float(scores[i]), int(rows[i])))
                return found

            def jpg(crop) -> bytes:
                ok, enc = cv2.imencode(".jpg", crop, [cv2.IMWRITE_JPEG_QUALITY, 85])
                return enc.tobytes() if ok else b""

            people = []
            for x, y, bw, bh, sc, _ in pick(o[:, 4] * o[:, 5], PERSON_SCORE, 8):   # objectness × person (class 0)
                if bh < MIN_PERSON_PX or bw < 8:
                    continue
                crop = img[y:y + bh, x:x + bw]
                blob = cv2.dnn.blobFromImage(crop, 1 / 255.0, (128, 256), swapRB=True)
                blob = (blob - np.array([0.485, 0.456, 0.406]).reshape(1, 3, 1, 1)) / \
                    np.array([0.229, 0.224, 0.225]).reshape(1, 3, 1, 1)
                self._reid.setInput(blob.astype(np.float32))
                v = self._reid.forward().flatten()
                v = v / (np.linalg.norm(v) or 1.0)
                people.append({"box": [x, y, bw, bh], "score": sc, "emb": v.tolist(), "crop": jpg(crop)})

            classes = list(VEHICLE_KINDS)
            vcls = o[:, [5 + c for c in classes]]               # the vehicle columns, best one per box
            vehicles = []
            for x, y, bw, bh, sc, row in pick(o[:, 4] * vcls.max(1), VEHICLE_SCORE, 12):
                if bh < MIN_VEHICLE_PX or bw < MIN_VEHICLE_PX or bw * bh < 0.004 * w * h:
                    continue
                vehicles.append({"box": [x, y, bw, bh], "score": sc,
                                 "kind": VEHICLE_KINDS[classes[int(vcls[row].argmax())]],
                                 "crop": jpg(img[y:y + bh, x:x + bw])})
            return {"people": people, "vehicles": vehicles}


engine = Engine()


def _cos(a: list[float], b: list[float]) -> float:
    return float(sum(x * y for x, y in zip(a, b)))


def family_name(crop: bytes) -> str:
    """The household member whose face is in this person picture, or ''."""
    try:
        from . import faces
        for _box, feat in faces.engine.faces(crop)[:2]:
            m = faces.match(feat)
            if m:
                return m[0]
    except Exception:  # noqa: BLE001 — no face models / no prints: nobody is "family" by face
        pass
    return ""


# ── who's been seen ──────────────────────────────────────────────────────────
@dataclass
class Track:
    id: int
    emb: list[float]
    first_seen: float
    last_seen: float
    first_cam: str
    last_cam: str
    hits: int = 1
    family: str = ""
    alerted_at: dict = field(default_factory=dict)      # camera → when we last told the household
    route: list = field(default_factory=list)           # [(time, camera)]
    description: str = ""
    first_box: dict = field(default_factory=dict)       # camera → where they were first seen there
    moving: bool = False                                # seen moving (statues, bins and shadows never do)

    def blend(self, emb: list[float]) -> None:
        m = [0.8 * a + 0.2 * b for a, b in zip(self.emb, emb)]
        n = sum(x * x for x in m) ** 0.5 or 1.0
        self.emb = [x / n for x in m]


class Tracks:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.items: list[Track] = []
        self._next = 1

    def clear(self) -> None:
        with self._lock:
            self.items.clear()

    def see(self, cam: str, emb: list[float], now: float) -> tuple[Track, bool, bool]:
        """The track this person belongs to → (track, is_new, moved_camera)."""
        with self._lock:
            self.items = [t for t in self.items if now - t.last_seen < TRACK_FORGET]
            best, score = None, SAME_PERSON
            for t in self.items:
                s = _cos(t.emb, emb)
                if s >= score:
                    best, score = t, s
            if best is None:
                t = Track(self._next, list(emb), now, now, cam, cam, route=[(now, cam)])
                self._next += 1
                self.items.append(t)
                return t, True, False
            moved = best.last_cam != cam
            best.blend(emb)
            best.last_seen, best.hits = now, best.hits + 1
            if moved:
                best.route.append((now, cam))
                best.last_cam = cam
            return best, False, moved


tracks = Tracks()


_family_looks: list[tuple[list[float], str, float]] = []     # (appearance print, name, when) — today's clothes
_looks_lock = threading.Lock()


def remember_family_look(emb: list[float], name: str, now: float) -> None:
    """Someone recognised by face: remember what they're wearing, so they're family from behind too."""
    with _looks_lock:
        _family_looks[:] = [x for x in _family_looks if now - x[2] < FAMILY_LOOK_KEEP][-40:]
        if not any(n == name and _cos(e, emb) > 0.92 for e, n, _ in _family_looks):
            _family_looks.append((list(emb), name, now))


def family_by_look(emb: list[float], now: float) -> str:
    with _looks_lock:
        best, score = "", FAMILY_LOOK_SAME
        for e, n, at in _family_looks:
            if now - at < FAMILY_LOOK_KEEP:
                c = _cos(e, emb)
                if c >= score:
                    best, score = n, c
        return best


def _shifted(a: list, b: list) -> bool:
    """Has a person's box moved (walking) or changed size (coming closer / going away)?"""
    if not a or not b:
        return False
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    h = max(ah, bh, 1)
    dx = abs((ax + aw / 2) - (bx + bw / 2))
    dy = abs((ay + ah / 2) - (by + bh / 2))
    return (dx * dx + dy * dy) ** 0.5 >= PERSON_MOVE * h or abs(ah - bh) >= PERSON_MOVE * h


def _iou(a: list, b: list) -> float:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    ix = max(0, min(ax + aw, bx + bw) - max(ax, bx))
    iy = max(0, min(ay + ah, by + bh) - max(ay, by))
    inter = ix * iy
    union = aw * ah + bw * bh - inter
    return inter / union if union > 0 else 0.0


@dataclass
class Vehicle:
    id: int
    cam: str
    kind: str
    box: list
    first_seen: float
    last_seen: float
    still_since: float                  # when it last moved; parked once this is VEHICLE_SETTLE old
    hits: int = 1
    baseline: bool = False              # already there when Guard started looking at this camera
    trip: parking.Trip | None = None    # what it has done: drove in, or was already standing there
    reported: bool = False
    description: str = ""


class Vehicles:
    """Vehicles per camera. Only one that arrives, then stands still, is news."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.items: list[Vehicle] = []
        self.looked: set[str] = set()   # cameras that have had their first look since Guard started
        self._next = 1

    def clear(self) -> None:
        with self._lock:
            self.items.clear()
            self.looked.clear()
            self._next = 1

    def see(self, cam: str, found: list[dict], now: float) -> list[tuple[Vehicle, dict]]:
        """Match this look's vehicles to known ones → the (vehicle, detection) pairs now worth reporting."""
        with self._lock:
            first_look = cam not in self.looked
            self.looked.add(cam)
            self.items = [v for v in self.items if now - v.last_seen < VEHICLE_FORGET]
            mine = [v for v in self.items if v.cam == cam]
            used: set[int] = set()
            news = []
            for d in found:
                best, best_iou = None, VEHICLE_SAME
                for v in mine:
                    if v.id in used:
                        continue
                    o = _iou(v.box, d["box"])
                    if o >= best_iou:
                        best, best_iou = v, o
                if best is None:
                    best = Vehicle(self._next, cam, d.get("kind", "vehicle"), list(d["box"]), now, now, now,
                                   baseline=first_look, trip=parking.Trip("eye:" + cam, d["box"], now, any(
                                       v.id in used and parking.overlap(v.box, d["box"]) >= parking.SAME for v in mine)))
                    self._next += 1
                    self.items.append(best)
                else:
                    if best_iou < VEHICLE_STILL:           # still moving (pulling in, or driving past)
                        best.still_since = now
                    best.box, best.last_seen, best.hits = list(d["box"]), now, best.hits + 1
                    best.trip.see(d["box"], now)
                used.add(best.id)
                if not best.baseline and not best.reported and best.trip.arrived(now, VEHICLE_SETTLE):
                    best.reported = True
                    news.append((best, d))
                if best.trip.standing(now, VEHICLE_PARKED):
                    best.trip.park(now)
            for v in mine:
                place = v.trip.going and v.trip.going[0]
                if place and v.trip.drove_off(now, VEHICLE_LEAVE, any(o is not v and o.last_seen == now and
                                              parking.overlap(o.box, place) >= parking.SAME for o in mine)):
                    news.append((v, {"left": True}))
            return news


vehicles = Vehicles()


# ── settings & state ─────────────────────────────────────────────────────────
DEFAULTS = {"auto_away": True, "cameras": [], "describe": True, "ha_notify": [],
            "night": False, "night_start": "23:00", "night_end": "06:00", "night_cameras": [],
            "vehicles": True, "vehicle_cameras": [], "leaving": True}
_HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def settings() -> dict:
    s = store.get("guard_settings") or {}
    if not isinstance(s, dict):
        s = {}
    return {**DEFAULTS, **{k: v for k, v in s.items() if k in DEFAULTS}}


def _names(values) -> list[str]:
    return [str(c)[:80] for c in (values or [])][:32]


def save_settings(changes: dict) -> dict:
    s = settings()
    for key in ("auto_away", "describe", "night", "vehicles", "leaving"):
        if key in changes:
            s[key] = bool(changes[key])
    for key in ("cameras", "night_cameras", "vehicle_cameras"):
        if key in changes:
            s[key] = _names(changes[key])
    for key in ("night_start", "night_end"):
        if key in changes:
            value = str(changes[key] or "").strip()
            if len(value) == 4 and value[1] == ":":
                value = "0" + value                        # 6:00 → 06:00
            if not _HHMM.match(value):
                raise ValueError(f"{key.replace('_', ' ')} must be a time like 23:00")
            s[key] = value
    if s["night_start"] == s["night_end"]:
        raise ValueError("The night guard's start and end times can't be the same")
    if "ha_notify" in changes:
        s["ha_notify"] = [str(c)[:80] for c in (changes["ha_notify"] or []) if str(c).startswith("mobile_app_")][:8]
    store.put("guard_settings", s)
    return s


def _minutes(hhmm: str) -> int:
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


def in_night(now: float | None = None, s: dict | None = None) -> bool:
    """Is it inside the night guard's hours (local time; 23:00 → 06:00 runs across midnight)?"""
    s = s or settings()
    t = time.localtime(now if now is not None else time.time())
    m, a, b = t.tm_hour * 60 + t.tm_min, _minutes(s["night_start"]), _minutes(s["night_end"])
    return a <= m < b if a < b else (m >= a or m < b)


_state_lock = threading.Lock()
_stop = threading.Event()
_threads: list[threading.Thread] = []
_status: dict = {"on": False, "since": 0.0, "by": "", "auto": False, "reason": "", "cameras": [], "errors": {},
                 "sightings": 0}


def state() -> dict:
    with _state_lock:
        out = {k: (dict(v) if isinstance(v, dict) else list(v) if isinstance(v, list) else v) for k, v in _status.items()}
    out["people"] = [{"id": t.id, "family": t.family, "first_seen": t.first_seen, "last_seen": t.last_seen,
                      "route": [c for _, c in t.route], "description": t.description}
                     for t in tracks.items if not t.family and t.alerted_at]
    out["vehicles"] = [{"id": v.id, "camera": v.cam, "kind": v.kind, "first_seen": v.first_seen,
                        "last_seen": v.last_seen, "description": v.description}
                       for v in vehicles.items if v.reported]
    return out


def _pick(cams: list[cameras.Cam], names: list[str]) -> list[cameras.Cam]:
    return [c for c in cams if any(cameras.same(c, n) for n in names)] if names else cams


def _cams(reason: str = "") -> list[cameras.Cam]:
    s = settings()
    cams = [c for c in cameras.all_cameras() if "map" not in (c.name + " " + c.id).lower()]
    if reason == "night" and s["night_cameras"]:
        return _pick(cams, s["night_cameras"])
    return _pick(cams, s["cameras"])


def start(by: str = "", auto: bool = False, reason: str = "") -> dict:
    """Turn Guard mode on (idempotent). reason: manual | away | night. Returns the state."""
    reason = reason or ("away" if auto else "manual")
    global _stop
    if not auto:
        store.put(SNOOZE, None)                      # on by hand: any earlier "leave it off" is over
    with _state_lock:
        if _status["on"]:
            return dict(_status)
        cams = _cams(reason)
        _stop = threading.Event()                 # this run's own flag: threads of an earlier run stay stopped
        tracks.clear()
        vehicles.clear()
        with _fg_lock:                                # people start afresh; cars that are here already aren't news
            for eid in [k for k, e in _fg.items() if not e.get("trip")]:
                _fg.pop(eid)
            for e in _fg.values():
                e["alerted"] = e["alerted"] or e["trip"].standing(time.time(), VEHICLE_SETTLE)
        _status.update(on=True, since=time.time(), by=by, auto=auto, reason=reason, cameras=[c.name for c in cams],
                       errors={}, sightings=0, sources={})
        store.put("guard_on", {"by": by, "auto": auto, "reason": reason, "since": _status["since"]})
        _threads.clear()
        for c in cams:
            t = threading.Thread(target=_watch, args=(c, _stop), daemon=True, name=f"guard-{c.id}")
            _threads.append(t)
            t.start()
    from . import modes
    modes.broadcast()                                    # Ghost puts on the guard's cap
    n = f"{len(cams)} camera{'s' if len(cams) != 1 else ''}"
    if reason == "night":
        _announce(f"Night guard is on until {settings()['night_end']}. I'm watching {n}.", quiet=True)
    else:
        _announce(f"Guard mode is on. I'm watching {n} and I'll tell you about anyone I don't recognise.", quiet=auto)
    return state()


SNOOZE = "guard_snooze"      # turned off by hand: the automatic rule that was on stays off until things change


def stop(by: str = "", announce: bool = True, manual: bool = True) -> dict:
    """manual: someone turned it off (voice, app, admin page). The automatic rules then leave it off until
    their situation changes: the night guard until the next night, "everyone left" until someone's home."""
    with _state_lock:
        was = _status["on"]
        why = _status.get("reason") or ""
        if manual:
            store.put(SNOOZE, {"at": time.time(), "want": ""})
        _stop.set()
        _status.update(on=False, auto=False, reason="")
        store.put("guard_on", None)
    from . import modes
    modes.broadcast()
    if was and announce:
        n = _status.get("sightings", 0)
        later = (" I won't turn the night guard back on until tomorrow night." if manual and why == "night" else
                 " I'll leave it off until someone's been home and everyone leaves again." if manual and why == "away" else "")
        _announce("Guard mode is off." + (f" I reported {n} sighting{'s' if n != 1 else ''} while it was on." if n else
                                          " Nobody I didn't recognise came by.") + later, quiet=True)
    return state()


def restore() -> None:
    """After a restart: Guard comes back on if it was on."""
    saved = store.get("guard_on")
    if isinstance(saved, dict):
        start(saved.get("by", ""), bool(saved.get("auto")), str(saved.get("reason") or ""))


# ── telling the household ────────────────────────────────────────────────────
def _devices() -> list[str]:
    from .hub import hub
    return [d["id"] for d in store.devices() if d["kind"] in ("phone", "tablet", "desktop", "agent")
            and hub.is_online(d["id"])]


def breakin_controllers() -> set[str]:
    """Phones allowed to start a Break-in response (empty while Break-in mode is off)."""
    try:
        from . import breakin
        s = breakin.settings()
        return set(s.get("initiators") or []) if s.get("enabled") else set()
    except Exception:  # noqa: BLE001
        return set()


def _announce(text: str, quiet: bool = False, extra: dict | None = None) -> None:
    from .hub import hub
    msg = {"type": "notify" if quiet else "say", "from": "Ghost guard", "title": "Ghost guard", "text": text,
           "at": time.time(), **(extra or {})}
    ctrl = breakin_controllers() if msg.get("guard") else set()
    for d in _devices():
        try:
            # A sighting tells each phone whether it may offer the "Break-in response" button.
            # The button only opens the Break-in screen; that screen still needs a reviewed, confirmed plan.
            hub.send_sync(d, {**msg, "breakin": d in ctrl} if msg.get("guard") else msg)
        except Exception:  # noqa: BLE001
            pass


def _ha_notify(title: str, text: str) -> None:
    """Home Assistant's phone notifications reach the phones away from home."""
    try:
        from .tracking import _ha
        services = settings()["ha_notify"]
        if not services:                       # not chosen: every phone with the Home Assistant app
            for dom in _ha("GET", "/api/services").json():
                if dom.get("domain") == "notify":
                    services = sorted(k for k in dom.get("services", {}) if k.startswith("mobile_app_"))[:8]
        for svc in services:
            _ha("POST", f"/api/services/notify/{svc}", json={"title": title, "message": text,
                                                              "data": {"tag": "ghost-guard", "priority": "high"}})
    except Exception:  # noqa: BLE001
        pass


PERSON_PROMPT = ("Describe the person in this security-camera picture in at most 12 words "
                 "(clothing, build, anything they carry). No names, no guesses about who it is. "
                 "Reply with the description only.")
VEHICLE_PROMPT = ("Describe the vehicle in this security-camera picture in at most 8 words "
                  "(colour and type, e.g. 'a white ute' or 'a dark hatchback'). No guesses about whose it is. "
                  "Reply with the description only.")


# no examples: the small model on this PC tends to repeat them
VEHICLE_SIMPLE = ("Describe the vehicle in this security-camera picture in at most 8 words: its colour and its type. "
                  "Reply with the description only.")


def describe(jpeg: bytes, prompt: str = PERSON_PROMPT) -> str:
    """One short line about the person ('a man in a dark hoodie carrying a bag') or vehicle, or ''."""
    if not settings()["describe"]:
        return ""
    try:
        from . import eyes
        text = eyes.look(jpeg, prompt, 60, simple=VEHICLE_SIMPLE if prompt == VEHICLE_PROMPT else "")
        return " ".join((text or "").split())[:120].rstrip(".")
    except Exception:  # noqa: BLE001
        return ""


def _when(t: float) -> str:
    return time.strftime("%I:%M %p", time.localtime(t)).lstrip("0")


def report(t: Track, cam: cameras.Cam, frame: bytes, crop: bytes, moved: bool, now: float) -> None:
    if not t.description:
        t.description = describe(crop or frame)
    who = t.description or "someone I don't recognise"
    if moved and len(t.route) > 1:
        text = (f"The same person is now at the {cam.name} camera — first seen at the {t.first_cam} "
                f"camera at {_when(t.first_seen)}. {who[0].upper() + who[1:]}.")
    else:
        text = f"Someone I don't recognise is at the {cam.name} camera: {who}."
    t.alerted_at[cam.id] = now
    _alert(cam, frame, text, "guard_sighting", {"track": t.id, "route": [c for _, c in t.route]})


def report_vehicle(v: Vehicle, cam: cameras.Cam, frame: bytes, crop: bytes, plate: str = "") -> None:
    if not v.description:
        v.description = describe(crop or frame, VEHICLE_PROMPT)
    what = v.description or f"a {v.kind}"
    text = f"A vehicle has pulled up at the {cam.name} camera: {what}." + (f" Number plate {plate}." if plate else "")
    _alert(cam, frame, text, "guard_vehicle", {"vehicle": v.id, "kind": v.kind})


def report_leaving(cam: cameras.Cam, frame: bytes, kind: str, whose: str = "", plate: str = "") -> None:
    """A parked car is driving off while Guard is on. Said at once (no waiting for a description), and through Do Not Disturb."""
    what = whose or f"A {'vehicle' if kind not in ('car', 'truck', 'bus', 'motorcycle', 'motorbike') else kind} that was parked"
    text = f"{what} is leaving the {cam.name} camera." + (f" Number plate {plate}." if plate else "") + " If that isn't one of you, check now."
    _alert(cam, frame, text, "guard_vehicle", {"kind": kind, "left": True}, urgent=True)


def _alert(cam: cameras.Cam, frame: bytes, text: str, event: str, data: dict, urgent: bool = False) -> None:
    """Tell the household about one guard sighting: picture, event log, phones, tablets' live view."""
    picture = watcher.save_picture(cam.name, frame, "", prefix="guard")
    with _state_lock:
        _status["sightings"] = _status.get("sightings", 0) + 1
    store.add_event("", event, {"camera": cam.name, "text": text, "picture": picture, **data})
    live_path = "/cam/" + cameras.issue([cam])
    _announce(text, extra={"camera": cam.name, "picture": picture, "urgent": urgent, "guard": True,
                           "live": live_path, **data})
    _ha_notify("Ghost guard", text)
    from .hub import hub
    for d in _devices():
        row = store.device(d)
        caps = {c.get("name") for c in hub.conns[d].capabilities} if d in hub.conns else set()
        if row and row["kind"] == "tablet" and "open_camera_view" in caps:
            try:
                hub.call_sync(d, "open_camera_view", {"path": live_path, "title": cam.name}, timeout=8)
            except Exception:  # noqa: BLE001
                pass


def _watch_vehicles(cam: cameras.Cam) -> bool:
    s = settings()
    if not s["vehicles"]:
        return False
    return not s["vehicle_cameras"] or bool(_pick([cam], s["vehicle_cameras"]))


def consider(cam: cameras.Cam, frame: bytes, now: float | None = None) -> list[Track]:
    """Look for people in one frame; report strangers. Returns the tracks touched (for tests)."""
    now = now or time.time()
    touched = []
    found = engine.detect(frame)
    if _watch_vehicles(cam):
        for v, d in vehicles.see(cam.name, found.get("vehicles", []), now):
            if d.get("left"):
                report_leaving(cam, frame, v.kind)
            else:
                report_vehicle(v, cam, frame, d.get("crop", b""))
    for p in found.get("people", []):
        t, new, moved = tracks.see(cam.name, p["emb"], now)
        touched.append(t)
        box = p.get("box") or []
        first = t.first_box.setdefault(cam.id, list(box))
        if moved or _shifted(first, box):
            t.moving = True
        if not t.family:
            name = (family_name(p["crop"]) if p.get("crop") else "") or family_by_look(p["emb"], now)
            if name:
                t.family = name                       # family from now on: no more reports about this track
        if t.family:
            if p.get("crop") and family_name(p["crop"]) == t.family:
                remember_family_look(p["emb"], t.family, now)
            continue
        # A stranger is only news once they've been seen several times over a second or two (time for a
        # face to be recognised), and moving: shadows, bins, plants and coats on chairs don't walk.
        if t.hits < CONFIRM_HITS or now - t.first_seen < CONFIRM_SECONDS or not t.moving:
            continue
        if not t.alerted_at:                                          # first time: a stranger
            report(t, cam, frame, p.get("crop", b""), False, now)
        elif moved:                                                   # the same stranger, another camera
            report(t, cam, frame, p.get("crop", b""), True, now)
        elif now - t.alerted_at.get(cam.id, 0) > REALERT_SAME_CAMERA:  # still hanging around
            report(t, cam, frame, p.get("crop", b""), False, now)
    return touched


class Feed:
    """Latest frame from a camera's direct live video (one ffmpeg per camera, FEED_FPS pictures a second).

    Asking Home Assistant for a snapshot of every camera every 2 s goes through the Reolink hub, which hands
    out about one picture a second for the whole house — so guard mode got old or no pictures. The direct
    stream is the same live video the tablets show, and doesn't queue behind the other cameras."""

    def __init__(self, url: str, opener=None, stop: threading.Event | None = None):
        self.url, self.frame, self.at, self.proc = url, b"", 0.0, None
        self.stop = stop or _stop
        self._opener = opener or self._ffmpeg
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None

    def _ffmpeg(self):
        import subprocess
        return subprocess.Popen(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-rtsp_transport", "tcp", "-i", self.url, "-an",
             "-vf", f"fps={FEED_FPS},scale='min(1280,iw)':-2", "-q:v", "5", "-f", "image2pipe", "-c:v", "mjpeg",
             "pipe:1"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)     # stderr would repeat the address and password

    def _run(self) -> None:
        from .camera_live import Jpegs
        while not self.stop.is_set():
            try:
                self.proc = self._opener()
                parse = Jpegs()
                while not self.stop.is_set():
                    chunk = self.proc.stdout.read1(65536) if hasattr(self.proc.stdout, "read1") else self.proc.stdout.read(65536)
                    if not chunk:
                        break
                    for f in parse.feed(chunk):
                        with self._lock:
                            self.frame, self.at = f, time.time()
            except Exception:  # noqa: BLE001
                pass
            finally:
                self.close()
            self.stop.wait(5)                               # the stream dropped: try again shortly

    def start(self) -> "Feed":
        self._thread = threading.Thread(target=self._run, daemon=True, name="guard-feed")
        self._thread.start()
        return self

    def latest(self, max_age: float = 10) -> bytes:
        with self._lock:
            if self.frame and time.time() - self.at <= max_age:
                return self.frame
        raise RuntimeError("no live picture from the camera in the last 10 seconds")

    def close(self) -> None:
        p, self.proc = self.proc, None
        if p:
            try:
                p.kill()
            except Exception:  # noqa: BLE001
                pass


def _direct_url(cam: cameras.Cam) -> str:
    try:
        from . import camera_rtc
        return camera_rtc.source(cam) or ""
    except Exception:  # noqa: BLE001
        return ""


def _frigate_covers(cam: cameras.Cam) -> bool:
    try:
        from . import frigate
        return frigate.covers(cam)
    except Exception:  # noqa: BLE001
        return False


def _source(cam: cameras.Cam, how: str) -> None:
    with _state_lock:
        _status.setdefault("sources", {})[cam.name] = how


def _watch(cam: cameras.Cam, stop: threading.Event | None = None) -> None:
    """Watch one camera. While Frigate is watching it, Guard's own detector stands down; if Frigate
    stops answering, Guard goes back to watching by itself."""
    stop = stop or _stop
    while True:
        if _frigate_covers(cam):
            if stop.is_set():
                return
            _source(cam, "Frigate")
            stop.wait(5)
            continue
        url = _direct_url(cam)
        mine = threading.Event()                       # this feed's own off switch
        feed = Feed(url, stop=mine).start() if url else None
        _source(cam, "live video" if feed else "snapshots")
        try:
            _watch_loop(cam, feed, None, 0.0, 0, stop)
        finally:
            mine.set()
            if feed:
                feed.close()
        if stop.is_set() or not _frigate_covers(cam):
            return                                     # Guard is off (or the loop ended): done


def _watch_loop(cam, feed, background, last_look, fails, stop: threading.Event | None = None) -> None:
    stop = stop or _stop
    while not stop.is_set():
        if _frigate_covers(cam):
            return                                     # Frigate has it now
        try:
            frame = feed.latest() if feed else cameras.snapshot(cam, timeout=12)
            cur = watcher.tiny(frame)
            fails = 0
            now = time.time()
            busy = background is None or watcher.changed_fraction(background, cur) >= watcher.CHANGE_THRESHOLD
            if busy or now - last_look >= RECHECK_SECONDS:
                last_look = now
                consider(cam, frame, now)
            background = cur if background is None else watcher.blend(background, cur, 0.04 if busy else 0.15)
            with _state_lock:
                _status["errors"].pop(cam.name, None)
        except Exception as e:  # noqa: BLE001
            fails += 1
            with _state_lock:
                _status["errors"][cam.name] = cameras.redact(str(e))[:160]
        stop.wait(POLL_SECONDS if fails == 0 else min(60, POLL_SECONDS * (fails + 1)))


# ── Frigate: its detections, faces and number plates (ghost_server/frigate.py) ─
FACE_WAIT = 3.0             # give Frigate's face recognition this long before calling someone a stranger
VEHICLE_LABELS = ("car", "motorcycle", "truck", "bus")
_fg: dict[str, dict] = {}   # Frigate tracked object id → what Guard knows about it
_fg_lock = threading.Lock()


def _xywh(box) -> list:
    """Frigate's [x1, y1, x2, y2] → [x, y, w, h]."""
    try:
        x1, y1, x2, y2 = (float(v) for v in box)
        return [x1, y1, max(1.0, x2 - x1), max(1.0, y2 - y1)]
    except (TypeError, ValueError):
        return []


def on_frigate(ev: dict, cam_name: str, now: float | None = None, background: bool = True) -> None:
    """One Frigate event (new / update / end) about a camera Guard is watching."""
    now = now or time.time()
    a = ev.get("after") or {}
    eid, label = str(a.get("id") or ""), str(a.get("label") or "")
    # Cars are followed all the time, so Guard knows which ones were already there when it starts. People only on guard.
    guarded = bool(_status["on"]) and cam_name in (_status.get("cameras") or [])
    if not guarded and label not in VEHICLE_LABELS:
        return
    if not eid or a.get("false_positive") or (label != "person" and label not in VEHICLE_LABELS):
        return
    sub = a.get("sub_label")
    name = str((sub[0] if isinstance(sub, (list, tuple)) and sub else sub) or "")
    box = _xywh(a.get("box"))
    with _fg_lock:
        e = _fg.get(eid)
        if e is None:
            e = _fg[eid] = {"id": eid, "cam": cam_name, "fcam": str(a.get("camera") or ""), "label": label,
                            "first_box": box, "start": float(a.get("start_time") or now), "alerted": False,
                            "family": "", "moved": False, "ended": False, "remembered": False}
            if label in VEHICLE_LABELS and box:
                taken = any(o["id"] != eid and o.get("trip") and not o["ended"] and o["cam"] == cam_name
                            and o["trip"].standing(now, VEHICLE_SETTLE) and parking.overlap(o["trip"].box, box) >= parking.SAME
                            for o in _fg.values())
                e["trip"] = parking.Trip(cam_name, box, now, taken)
        e.update(box=box, zones=list(a.get("entered_zones") or []), stationary=bool(a.get("stationary")),
                 plate=str(a.get("recognized_license_plate") or "")[:16], seen=now)
        if name:
            e["family"] = name[:40]                    # a face (or plate) Frigate knows: family
        if label == "person" and _shifted(e["first_box"], box):
            e["moved"] = True
        if e.get("trip") and box:
            e["trip"].see(box, now)
        if ev.get("type") == "end":
            e["ended"] = True
    frigate_tick(now, background)


def _in_zone(e: dict) -> bool:
    """If Alex drew zones for this camera on Frigate's page, only things inside them count."""
    try:
        from . import frigate
        drawn = frigate.zones(e["fcam"])
    except Exception:  # noqa: BLE001
        drawn = []
    return not drawn or bool(e.get("zones"))


def frigate_tick(now: float | None = None, background: bool = True) -> None:
    """Decide which Frigate sightings are news. Runs on every event and once a second."""
    now = now or time.time()
    due = []
    with _fg_lock:
        for eid, e in list(_fg.items()):
            # Frigate says nothing about a parked car for hours
            if now - e.get("seen", now) > (12 * 3600 if e.get("trip") else 3600) or (
                    e["ended"] and not (e.get("trip") and e["trip"].going) and (e["alerted"] or now - e["seen"] > 60)):
                _fg.pop(eid, None)
                continue
            trip = e.get("trip")
            if trip and trip.going:
                place = trip.going[0]
                held = any(o is not e and o.get("trip") and not o["ended"] and o["cam"] == e["cam"]
                           and parking.overlap(o["trip"].box, place) >= parking.SAME for o in _fg.values())
                gone_at = trip.going[1]
                if trip.drove_off(now, VEHICLE_LEAVE, held):
                    cam = _cam(e["cam"])
                    if cam and _watch_vehicles(cam):
                        if _status["on"] and e["cam"] in (_status.get("cameras") or []):
                            due.append(("left", e))
                        elif settings()["leaving"] and _pick([cam], settings()["cameras"]):
                            e["gone_at"] = gone_at
                            due.append(("left_off_guard", e))
            here = trip and not e["ended"] and trip.arrived(now, 0 if e["stationary"] else VEHICLE_SETTLE)
            if trip and not e["ended"] and (here or trip.standing(now, VEHICLE_PARKED)):
                trip.park(now)
            if e["alerted"]:
                continue
            if e["label"] == "person":
                if e["family"]:
                    if not e["remembered"]:
                        e["remembered"] = True
                        due.append(("family", e))
                    continue
                if e["moved"] and now - e["start"] >= FACE_WAIT and _in_zone(e):
                    e["alerted"] = True
                    due.append(("person", e))
            elif here:                                 # it drove in and stopped. Traffic going past never does
                if not _status["on"] or e["cam"] not in (_status.get("cameras") or []):
                    e["alerted"] = True                # came while Guard was off: not news when it starts
                    continue
                cam = _cam(e["cam"])
                if cam and not e["family"] and _watch_vehicles(cam) and _in_zone(e):
                    e["alerted"] = True
                    due.append(("vehicle", e))
    for kind, e in due:
        if background:
            threading.Thread(target=_frigate_report, args=(kind, e, now), daemon=True, name="guard-frigate").start()
        else:
            _frigate_report(kind, e, now)


_cams_cache: dict = {"at": 0.0, "list": []}


def _cam(name: str) -> cameras.Cam | None:
    if time.time() - _cams_cache["at"] > 60:
        _cams_cache.update(at=time.time(), list=cameras.all_cameras())
    cams = _cams_cache["list"]
    return next((c for c in cams if c.name == name), None) or next((c for c in cams if cameras.same(c, name)), None)


def _frigate_report(kind: str, e: dict, now: float) -> None:
    from . import frigate
    cam = _cam(e["cam"])
    if not cam:
        return
    if kind == "left_off_guard":                       # Guard is off: only news when none of the family left with it
        from . import carwatch
        carwatch.follow(cam, frigate.snapshot(e["id"]), e["label"], e["family"], e.get("plate", ""), e["trip"].since, e["gone_at"])
        return
    if kind == "left":
        report_leaving(cam, frigate.snapshot(e["id"]), e["label"], e["family"], e.get("plate", ""))
        return
    frame, crop = frigate.snapshot(e["id"]), frigate.snapshot(e["id"], crop=True)
    if kind == "vehicle":
        v = Vehicle(0, cam.name, e["label"], e.get("box") or [], e["start"], now, now, reported=True)
        report_vehicle(v, cam, frame or crop, crop, e.get("plate", ""))
        return
    emb = []
    if crop:
        try:
            people = engine.people(crop)
            if people:
                emb = max(people, key=lambda p: p["box"][2] * p["box"][3])["emb"]
        except Exception:  # noqa: BLE001
            emb = []
    if kind == "family":                               # recognised by face: remember today's clothes
        if emb:
            remember_family_look(emb, e["family"], now)
        return
    if not emb:                                        # can't follow them between cameras, but still report
        t = Track(0, [], now, now, cam.name, cam.name, route=[(now, cam.name)])
        report(t, cam, frame or crop, crop, False, now)
        return
    t, _, moved = tracks.see(cam.name, emb, now)
    if not t.family:
        t.family = family_by_look(emb, now)
    if t.family:
        return
    if not t.alerted_at or moved or now - t.alerted_at.get(cam.id, 0) > REALERT_SAME_CAMERA:
        report(t, cam, frame or crop, crop, moved and bool(t.alerted_at), now)


def _frigate_ticker() -> None:
    while True:
        try:
            if _fg:
                frigate_tick()
        except Exception:  # noqa: BLE001
            pass
        time.sleep(1)


# ── on by itself when everyone leaves ────────────────────────────────────────
def everyone_away(states: list[dict] | None = None) -> bool | None:
    """True when every Home Assistant person is away, False when anyone's home, None if unknown."""
    try:
        from . import tracking
        ppl = tracking.people(states)
    except Exception:  # noqa: BLE001
        return None
    known = [p for p in ppl if p.get("state") not in ("unknown", "unavailable", None)]
    if not known:
        return None
    return all(p.get("state") != "home" for p in known)


def auto_tick(states: list[dict] | None = None, now: float | None = None) -> str:
    """One check of the automatic rules: 'everyone left' and the night guard's hours.

    Everyone away wins (every guard camera); otherwise inside the night hours the night guard runs
    (its own cameras, so indoor cameras can stay off while the family sleeps). A guard someone turned
    on by hand is never changed or switched off here. Returns 'on', 'off', 'switch' or '' (nothing)."""
    s = settings()
    on, auto, reason = _status["on"], _status.get("auto"), _status.get("reason") or ("away" if _status.get("auto") else "")
    if on and not auto:
        return ""
    away = everyone_away(states) if s["auto_away"] else False
    if away is None:                                   # locations unknown right now
        if on and reason == "away":
            return ""                                  # keep guarding until we know someone's back
        away = False
    want = "away" if away else "night" if s["night"] and in_night(now, s) else ""
    snooze = store.get(SNOOZE)
    if isinstance(snooze, dict) and not on:
        if not want:
            store.put(SNOOZE, None)                    # that situation is over: the rules apply again
        elif snooze.get("want") in ("", None) or snooze.get("want") == want:
            if snooze.get("want") != want:
                store.put(SNOOZE, {**snooze, "want": want})
            return ""                                  # turned off by hand: stay off
        else:
            store.put(SNOOZE, None)                    # something new (night guard → everyone left): act on it
    if on and want == reason:
        return ""
    if not want:
        if on:
            stop("Someone came home" if reason == "away" else "Night guard finished", manual=False)
            return "off"
        return ""
    if on:
        stop("Switching guard", announce=False, manual=False)          # e.g. home at 1am: from every camera to the night cameras
    start("Everyone left home" if want == "away" else "Night guard", auto=True, reason=want)
    if want == "away":
        _ha_notify("Ghost guard", "Everyone's left home, so Guard mode is on.")
    return "switch" if on else "on"


def _auto_loop() -> None:
    while True:
        try:
            auto_tick()
            from . import carwatch
            carwatch.tick()
        except Exception:  # noqa: BLE001
            pass
        time.sleep(AUTO_CHECK_SECONDS)


def boot() -> None:
    try:
        from . import frigate
        frigate.on_event(on_frigate)
        frigate.boot()
        threading.Thread(target=_frigate_ticker, daemon=True, name="guard-frigate-tick").start()
    except Exception:  # noqa: BLE001
        pass
    restore()
    threading.Thread(target=_auto_loop, daemon=True, name="guard-auto").start()
