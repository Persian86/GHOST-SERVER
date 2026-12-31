"""
Visual ID: who is in front of a Ghost device.

A device (the kitchen tablet) notices a face itself, cheaply, and sends one small
photo here. The server finds the faces (OpenCV YuNet), turns each into a face print
(OpenCV SFace, 128 numbers), and compares it with the prints of the people the
household has set up. Everything stays on the NAS: photos are never kept, and
prints are only stored for people someone deliberately added. A face that matches
nobody is "a guest" and nothing about it is saved.

    POST /api/v1/faces/identify   {image}                       → who's there + a greeting
    POST /api/v1/faces/enroll     {name, image, admin_password}  → add a sample for a person
    admin page: list people, rename, set their calendar, delete (removes every print)
"""
from __future__ import annotations

import base64
import hashlib
import os
import threading
import time
from pathlib import Path

from . import config, store

MATCH = 0.40            # SFace cosine similarity; OpenCV's reference threshold is 0.363
NAMED = 0.363           # enough to call somebody by name, when nobody else at home comes close (child safety keeps to MATCH)
APART = 0.08            # how far ahead of the next person that has to be
STILL = 0.25            # someone recognised a moment ago is still them at a poor angle, down to this
STILL_FOR = 60          # seconds
SAME = 0.25             # pictures from one sitting: the same face turned well to the side still scores above this
MAX_PRINTS = 20         # samples kept per person (newest win)
GREET_EVERY = 3 * 3600  # don't re-greet the same person on the same device for 3 hours
PRESENCE_FOR = 300      # "in front of the tablet" for 5 minutes after being seen

MODELS = {
    "detector": ("face_detection_yunet_2023mar.onnx",
                 "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4"),
    "recognizer": ("face_recognition_sface_2021dec.onnx",
                   "0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79"),
}
ZOO = "https://github.com/opencv/opencv_zoo/raw/main/models/"
ZOO_DIRS = {"detector": "face_detection_yunet/", "recognizer": "face_recognition_sface/"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS people (
    id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE COLLATE NOCASE,
    calendar TEXT DEFAULT '', created_at REAL);
CREATE TABLE IF NOT EXISTS face_prints (
    id INTEGER PRIMARY KEY AUTOINCREMENT, person_id INTEGER, emb BLOB, created_at REAL);
"""


# ─────────────────────────────────────────────────────────────────────────────
#  The face engine (OpenCV). Tests swap `engine` for a stand-in.
# ─────────────────────────────────────────────────────────────────────────────
def _model_path(kind: str) -> Path:
    name, sha = MODELS[kind]
    for d in (Path(os.environ.get("GHOST_MODELS", "/app/models")), config.DATA_DIR / "models"):
        p = d / name
        if p.exists() and p.stat().st_size > 1000:
            return p
    # Not baked into the image: fetch it once into the data folder and check it
    import httpx
    d = config.DATA_DIR / "models"
    d.mkdir(parents=True, exist_ok=True)
    data = httpx.get(ZOO + ZOO_DIRS[kind] + name, follow_redirects=True, timeout=120).content
    if hashlib.sha256(data).hexdigest() != sha:
        raise RuntimeError(f"the downloaded face model {name} failed its checksum")
    p = d / name
    p.write_bytes(data)
    return p


class Engine:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._det = self._rec = None

    def _load(self):
        if self._rec is None:
            import cv2
            self._det = cv2.FaceDetectorYN.create(str(_model_path("detector")), "", (320, 320), 0.8, 0.3, 50)
            self._rec = cv2.FaceRecognizerSF.create(str(_model_path("recognizer")), "")

    def faces(self, jpeg: bytes) -> list[tuple[list[int], list[float]]]:
        """[(box [x, y, w, h], unit-length face print)] for every face in the photo, biggest first."""
        import cv2
        import numpy as np
        img = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            raise ValueError("that isn't a photo I can read")
        scale = min(1.0, 960 / max(img.shape[:2]))
        if scale < 1:
            img = cv2.resize(img, None, fx=scale, fy=scale)
        out = []
        with self._lock:
            self._load()
            self._det.setInputSize((img.shape[1], img.shape[0]))
            _, found = self._det.detect(img)
            for f in (found if found is not None else []):
                feat = self._rec.feature(self._rec.alignCrop(img, f)).flatten().astype("float32")
                feat /= (float(np.linalg.norm(feat)) or 1.0)
                box = [int(v / scale) for v in f[:4]]
                out.append((box, feat.tolist()))
        out.sort(key=lambda b: -(b[0][2] * b[0][3]))
        return out


engine = Engine()


# ─────────────────────────────────────────────────────────────────────────────
#  People and their prints
# ─────────────────────────────────────────────────────────────────────────────
_ready: bool | str = False         # the database the tables were made in: a restore switches it
_cache: dict | None = None          # {"ids": [person ids], "names": {...}, "mat": ndarray}
_presence: dict[str, dict] = {}      # device id → {"names", "guests", "at"}
_greeted: dict[tuple[str, str], float] = {}
_voices: dict[str, tuple[str, float]] = {}      # device id → (name, when) of the last voice that was matched
VOICE_FOR = 120         # a matched voice says who is talking for two minutes


def _schema() -> None:
    global _ready
    if _ready != str(store._db_path):
        store._con().executescript(SCHEMA)
        _ready = str(store._db_path)


def _invalidate() -> None:
    global _cache
    _cache = None


def _prints():
    global _cache
    import numpy as np
    from . import vault
    _schema()
    if _cache is None:
        rows = []
        for r in store.q("SELECT f.id, f.person_id, f.emb, p.name FROM face_prints f JOIN people p ON p.id = f.person_id"):
            emb = vault.unseal(r["emb"])
            if emb is None:
                continue                        # locked on another machine: this person needs adding again
            if not vault.sealed(r["emb"]):      # from before prints were locked
                store.x("UPDATE face_prints SET emb = ? WHERE id = ?", (vault.seal(emb), r["id"]))
            rows.append({"person_id": r["person_id"], "name": r["name"], "emb": emb})
        _cache = {"ids": [r["person_id"] for r in rows], "names": {r["person_id"]: r["name"] for r in rows},
                  "mat": np.array([np.frombuffer(r["emb"], dtype="float32") for r in rows]) if rows else None}
    return _cache


def people() -> list[dict]:
    _schema()
    rows = store.q("SELECT p.id, p.name, p.calendar, p.created_at, COUNT(f.id) AS samples FROM people p "
                   "LEFT JOIN face_prints f ON f.person_id = p.id GROUP BY p.id ORDER BY p.name")
    from . import voices
    voice_samples = {}
    for p in voices.profiles():
        voice_samples[p["person_id"]] = voice_samples.get(p["person_id"], 0) + p["samples"]
    return [{**dict(r), "voice_samples": voice_samples.get(r["id"], 0)} for r in rows]


def person(name: str) -> dict | None:
    _schema()
    rows = store.q("SELECT * FROM people WHERE name = ?", (name.strip(),))
    return dict(rows[0]) if rows else None


def edit_person(pid: int, name: str | None = None, calendar: str | None = None) -> None:
    _schema()
    if name and name.strip():
        store.x("UPDATE people SET name = ? WHERE id = ?", (name.strip()[:40], pid))
    if calendar is not None:
        store.x("UPDATE people SET calendar = ? WHERE id = ?", (calendar.strip()[:500], pid))
    _invalidate()


def delete_person(pid: int) -> None:
    _schema()
    store.x("DELETE FROM face_prints WHERE person_id = ?", (pid,))
    store.x("DELETE FROM people WHERE id = ?", (pid,))
    _invalidate()


    from . import voices
    voices.delete(pid)
    from . import personal
    personal.remove(pid)
    from . import childsafe
    childsafe.forget_person(pid)


def _decode(image: str | bytes) -> bytes:
    if isinstance(image, bytes):
        return image
    s = str(image or "")
    if s.startswith("data:"):
        s = s.split(",", 1)[-1]
    try:
        return base64.b64decode(s, validate=False)
    except Exception as e:
        raise ValueError("the photo wasn't valid base64") from e


def enroll(name: str, image: str | bytes, session: list | None = None) -> dict:
    """[session]: the prints already taken in this sitting; every picture in one has to be of the same person."""
    name = " ".join(str(name or "").split())[:40]
    if not name:
        return {"ok": False, "error": "Give the person a name first"}
    found = engine.faces(_decode(image))
    if not found:
        return {"ok": False, "error": "I couldn't see a face. Look straight at the camera in good light."}
    import numpy as np
    if session and max(float(np.dot(found[0][1], x)) for x in session) < SAME:
        return {"ok": False, "error": "That looked like someone else. Only the person being added should be in the picture."}
    _schema()
    p = person(name)
    if p is None:
        store.x("INSERT INTO people (name, created_at) VALUES (?, ?)", (name, time.time()))
        p = person(name)
    from . import vault
    store.x("INSERT INTO face_prints (person_id, emb, created_at) VALUES (?, ?, ?)",
            (p["id"], vault.seal(np.array(found[0][1], dtype="float32").tobytes()), time.time()))
    extra = store.q("SELECT id FROM face_prints WHERE person_id = ? ORDER BY id DESC LIMIT -1 OFFSET ?",
                    (p["id"], MAX_PRINTS))
    for r in extra:
        store.x("DELETE FROM face_prints WHERE id = ?", (r["id"],))
    _invalidate()
    if session is not None:
        session.append(found[0][1])
    n = store.q("SELECT COUNT(*) AS n FROM face_prints WHERE person_id = ?", (p["id"],))[0]["n"]
    return {"ok": True, "person": p["name"], "samples": n, "faces_in_photo": len(found)}


def scores(feat) -> dict[int, float]:
    """How alike this face is to each person: {person id: -1 to 1}."""
    import numpy as np
    c = _prints()
    best: dict[int, float] = {}
    if c["mat"] is None:
        return best
    for pid, s in zip(c["ids"], (c["mat"] @ np.asarray(feat, dtype="float32")).tolist()):
        best[pid] = max(best.get(pid, -1.0), s)
    return best


def match(feat) -> tuple[str, float] | None:
    best = scores(feat)
    if not best:
        return None
    pid, score = max(best.items(), key=lambda kv: kv[1])
    return (_prints()["names"][pid], round(score, 3)) if score >= MATCH else None


def name_for(feat, lately: tuple[str, ...] = ()) -> tuple[str, float] | None:
    """Who to call this face. A little easier than [match], which decides what somebody may do: here a clear
    lead over everyone else counts, and so does being the person who was recognised a moment ago ([lately])."""
    best = sorted(((s, pid) for pid, s in scores(feat).items()), reverse=True)
    if not best:
        return None
    (score, pid), second = best[0], best[1][0] if len(best) > 1 else -1.0
    name = _prints()["names"][pid]
    if score >= MATCH or (score >= NAMED and score - second >= APART) or (score >= STILL and name in lately):
        return name, round(score, 3)
    return None


def identify(image: str | bytes, device: dict) -> dict:
    found = engine.faces(_decode(image))
    before = _presence.get(device["id"]) or {}
    sure = {n: t for n, t in (before.get("sure") or {}).items() if time.time() - t < STILL_FOR}
    seen, guests, closest = [], 0, 0.0
    for box, feat in found[:6]:
        m = name_for(feat, tuple(sure))
        closest = max([closest, *scores(feat).values()])
        if m and m[0] not in [s["name"] for s in seen]:
            seen.append({"name": m[0], "score": m[1], "box": box})
        elif not m:
            guests += 1
    from . import childsafe
    if found and childsafe.on():
        childsafe.saw(device["id"], [scores(feat) for _, feat in found[:6]])
    now = time.time()
    if found:
        # Only a proper match keeps a name going, or one good look would last all day.
        sure.update({s["name"]: now for s in seen if s["score"] >= NAMED})
        _presence[device["id"]] = {"names": [s["name"] for s in seen], "guests": guests, "at": now, "sure": sure,
                                   "closest": round(closest, 2),
                                   "device": device.get("name", "")}
    out = {"people": seen, "guests": guests, "faces": len(found)}
    if seen:
        who = seen[0]["name"]
        key = (device["id"], who.lower())
        if now - _greeted.get(key, 0) > GREET_EVERY:
            _greeted[key] = now
            out["greet"] = f"{_part_of_day()}, {who.split()[0]}"
        out["for"] = who
    return out


def names_in(jpeg: bytes) -> list[str]:
    """Who is in this picture, and nothing else: an old picture mustn't count as somebody being here now."""
    return list(dict.fromkeys(m[0] for _, feat in engine.faces(jpeg)[:6] if (m := name_for(feat))))


def _part_of_day() -> str:
    from .quiet import _local
    h = _local().hour
    return "Good morning" if 4 <= h < 12 else "Good afternoon" if h < 18 else "Good evening"


def here(device_id: str, within: float = PRESENCE_FOR) -> dict | None:
    p = _presence.get(device_id)
    return p if p and time.time() - p["at"] < within else None


def presence_text(device_id: str) -> str:
    """For the system prompt: who the camera on this device sees right now."""
    p = here(device_id)
    if not p:
        return ""
    if p["names"]:
        names = " and ".join(p["names"])
        extra = f", plus {p['guests']} person you don't recognise" if p["guests"] else ""
        return (f"[WHO IS HERE]\nThis device's camera recognises {names}{extra}. Address them by name "
                f"naturally (not in every sentence). Recognition can be wrong; if they say otherwise, believe them. " + ASKED)
    return ("[WHO IS HERE]\nThis device's camera sees someone but hasn't matched the face yet. Don't share anything "
            "personal about the household. " + ASKED)


ASKED = ("If they ask who they are, who you're talking to or whether you know them, ALWAYS call who_is_here: it scans their face "
         "there and then. Never use look for that and never say the picture is blurry, because a picture can't tell you who "
         "somebody is. You do have a memory: what you know about the household is in these instructions.")


def ready() -> bool:
    """Is there anybody Visual ID could recognise?"""
    return bool(store.get("faces_enabled")) and bool(_prints()["ids"])


def heard_voice(device_id: str, name: str) -> None:
    _voices[str(device_id).split("~", 1)[0]] = (name, time.time())


def scan(device_id: str) -> None:
    """Have the tablet take a careful look now, unless it has just recognised somebody. Its answer arrives through identify()."""
    from .hub import hub
    p = here(device_id, 4)
    c = hub.conns.get(device_id)
    if (p and p["names"]) or c is None or "scan_face" not in {x.get("name") for x in c.capabilities}:
        return
    got = hub.call_sync(device_id, "scan_face", {}, timeout=7)
    p = _presence.get(device_id)
    if "no face" in str(got.get("result") or "") and p and time.time() - p["at"] > 20:
        _presence.pop(device_id, None)          # whoever that was has gone


def who_now(device_id: str) -> str:
    """In words, for "who am I?" and "do you know who I am?"."""
    p = here(device_id)
    name, at = _voices.get(device_id, ("", 0.0))
    voice = name if time.time() - at < VOICE_FOR else ""
    if voice and not (p and p["names"]):
        return f"The voice sounds like {voice}. The camera hasn't matched the face, so say it's by their voice and that you think it's them."
    if not _prints()["ids"]:
        return "Nobody has been set up in Visual ID yet, so faces can't be recognised."
    if not p:
        return ("Visual ID looked just now and didn't find a face. Ask them to stand in front of the tablet, facing it, and ask again. "
                "Don't say a picture was blurry.")
    if p["names"]:
        more = f", with {p['guests']} other face not recognised" if p["guests"] else ""
        return f"In front of this device now: {' and '.join(p['names'])}{more}."
    near = p.get("closest", 0) >= STILL
    return ("The camera sees a face but can't match it to anyone set up in Visual ID"
            + (", though it was close. Coming nearer, facing the tablet and turning a light on should do it."
               if near else ". If they are set up, scanning again in Settings, Visual ID, in the room's usual light, will help."))


def last_seen() -> list[dict]:
    out = []
    for did, p in _presence.items():
        for n in p["names"]:
            out.append({"name": n, "device": p["device"], "at": p["at"]})
    best: dict[str, dict] = {}
    for e in out:
        if e["name"] not in best or e["at"] > best[e["name"]]["at"]:
            best[e["name"]] = e
    return sorted(best.values(), key=lambda e: -e["at"])


