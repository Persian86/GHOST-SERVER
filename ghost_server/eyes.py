"""Camera pictures described on this PC: a small free model (Qwen3-VL in Ollama) on the graphics card Frigate uses.

Off until it's ticked on the admin page (docs/LOCAL_EYES.md). When on, it's asked first about the front door, in daylight only.
At night, and for what Guard sees, Gemini is asked. If either can't answer, the next one is: this PC, Gemini, Claude. It never
hears conversations and has no part in the child-safety checks.
"""
from __future__ import annotations

import base64
import io
import json
import re
import threading
import time
from pathlib import Path

import httpx

from . import store

URL = "http://127.0.0.1:11434"           # this PC only
SIDE = 1280                              # longest side of a picture: more detail costs memory and seconds
WAIT = 12.0                              # somebody's at the door: longer than this and Gemini is asked
REST = 120.0                             # after a failure, how long until it's asked again
last = {"by": "", "seconds": 0.0, "error": "", "at": 0.0}
_rest_until = 0.0
_one = threading.Lock()                  # one picture at a time: the card is shared


_NOBODY = re.compile(r"\b(can't|cannot|can not|don't|do not) see (any|a person|somebody|someone)|\b(nobody|no ?one|no people|no person|no adults?)\b", re.I)


class Busy(RuntimeError):
    """It's looking at another picture. Nothing is wrong with it."""


def on() -> bool:
    return bool(store.get("local_eyes"))


_sun = {"at": -1e9, "up": True}


def daytime() -> bool:
    """Is it properly light outside? From Home Assistant's sun; without it, 7 am to 6 pm."""
    if time.monotonic() - _sun["at"] > 300:
        try:
            from .tools.home import _req
            s = _req("GET", "/api/states/sun.sun").json()
            high = (s.get("attributes") or {}).get("elevation")
            _sun["up"] = float(high) > 3 if high is not None else s["state"] == "above_horizon"       # 3°: about 20 minutes from dark
        except Exception:  # noqa: BLE001
            from .quiet import _local
            _sun["up"] = 7 <= _local().hour < 18
        _sun["at"] = time.monotonic()
    return _sun["up"]


def everything() -> bool:
    """Every camera, day and night, and never Gemini: Claude is asked when the model here can't say."""
    return on() and bool(store.get("local_eyes_all"))


def needed() -> bool:
    """Has it anything to look at? If Gemini has every outside camera it isn't loaded, and the card's memory is free for hearing."""
    return on() and (everything() or store.get("local_eyes_door") is not False)


def its_turn() -> bool:
    """The small model sees poorly in the dark, so Gemini has the nights unless it's been given everything."""
    return needed() and (everything() or bool(store.get("local_eyes_night")) or daytime())


def model() -> str:
    return str(store.get("local_eyes_model") or "").strip() or "qwen3-vl:4b-instruct"


def shrink(jpeg: bytes) -> bytes:
    from PIL import Image
    im = Image.open(io.BytesIO(jpeg))
    if max(im.size) <= SIDE:
        return jpeg
    im = im.convert("RGB")
    im.thumbnail((SIDE, SIDE))
    out = io.BytesIO()
    im.save(out, "JPEG", quality=88)
    return out.getvalue()


def ask_local(jpeg: bytes, prompt: str, max_tokens: int, as_json: bool = False, wait: float = 0) -> str:
    began, wait = time.monotonic(), wait or WAIT
    if not _one.acquire(timeout=wait / 2):
        raise Busy("it's busy with another picture")
    try:
        r = httpx.post(URL + "/api/chat", timeout=max(1.0, wait - (time.monotonic() - began)), json={
            "model": model(), "stream": False, "keep_alive": -1, **({"format": "json"} if as_json else {}),
            "messages": [{"role": "user", "content": prompt, "images": [base64.b64encode(shrink(jpeg)).decode()]}],
            "options": {"num_ctx": 4096, "num_predict": max_tokens, "temperature": 0.1}})
        r.raise_for_status()
        text = str((r.json().get("message") or {}).get("content") or "").strip()
    finally:
        _one.release()
    if not text:
        raise RuntimeError("it said nothing")
    return text


def _why(e: Exception) -> str:
    if isinstance(e, httpx.ConnectError):
        return "It isn't running on the AI PC."
    if isinstance(e, httpx.TimeoutException):
        return f"It took longer than {WAIT:.0f} seconds."
    if isinstance(e, httpx.HTTPStatusError):
        return f"{model()} hasn't been downloaded." if e.response.status_code == 404 else f"It answered with error {e.response.status_code}."
    return f"It couldn't look: {str(e)[:80] or type(e).__name__}."


def cloud(jpeg: bytes, prompt: str, max_tokens: int, fast: bool, gemini_first: bool) -> str:
    from . import spare
    from .tools.brain import claude
    messages = [{"role": "user", "content": [{"type": "text", "text": prompt}, {"type": "image_url", "image_url": {
        "url": "data:image/jpeg;base64," + base64.b64encode(jpeg).decode()}}]}]
    if gemini_first and spare.ready():
        try:
            return spare.ask(messages, True, max_tokens)
        except Exception:  # noqa: BLE001 — Claude is next
            pass
    return claude(fast=fast).complete(messages, max_tokens=max_tokens)[0]


def look(jpeg: bytes, prompt: str, max_tokens: int, fast: bool = True, simple: str = "", good=None, here: bool = True) -> str:
    """What the picture shows. [simple] is the wording for the small model, [good] says whether its answer can be used.
    [here]: False for pictures that go to Gemini unless everything stays here."""
    global _rest_until
    if (here or everything()) and its_turn() and time.monotonic() >= _rest_until:
        began = time.monotonic()
        try:
            text = ask_local(jpeg, simple or prompt, max_tokens, as_json=good is not None)
            last.update(by="local", seconds=round(time.monotonic() - began, 1), error="", at=time.time())
            if good(text) if good else not _NOBODY.search(text):
                return text                       # a detector saw somebody, so "nobody" means it missed them: ask the next one
        except Busy:
            pass                                  # Gemini takes this one; the next can come here again
        except Exception as e:  # noqa: BLE001
            _rest_until = time.monotonic() + REST
            last.update(by="", error=_why(e), at=time.time())
    return cloud(jpeg, prompt, max_tokens, fast, gemini_first=on() and not everything())


def usable(text: str) -> bool:
    """The door watch's JSON: complete, and not claiming danger. That's worth a second opinion before anyone is alarmed."""
    try:
        d = json.loads(text)
    except ValueError:
        return False
    return isinstance(d, dict) and isinstance(d.get("alert"), bool) and not d.get("urgent") and (not d["alert"] or bool(str(d.get("summary") or "").strip()))


def warm() -> bool:
    """Load the model, so the first visitor isn't kept waiting. Also how it's noticed that it's back."""
    global _rest_until
    try:
        httpx.post(URL + "/api/generate", timeout=240, json={"model": model(), "keep_alive": -1, "options": {"num_ctx": 4096}}).raise_for_status()
        _rest_until = 0.0
        last["error"] = ""
        return True
    except Exception as e:  # noqa: BLE001
        last["error"] = _why(e)
        return False


def unload() -> None:
    """Give the card's memory back."""
    last["error"] = ""
    try:
        httpx.post(URL + "/api/generate", timeout=30, json={"model": model(), "keep_alive": 0})
    except Exception:  # noqa: BLE001 — it isn't running, so nothing is loaded
        pass


async def loop(every: float = 300) -> None:
    import asyncio
    loaded = True                                 # it may be, from before a restart
    while True:
        if needed():
            await asyncio.to_thread(warm)
            loaded = True
        elif loaded:
            await asyncio.to_thread(unload)
            loaded = False
        await asyncio.sleep(every)


def compare(n: int = 3) -> list[dict]:
    """The latest front-door pictures, described by the model here and by Gemini or Claude: is it good enough?"""
    from . import cameras, door
    cams, pics = door.door_cameras(), []
    cam = cams[0] if cams else cameras.Cam("door", "Front door", "ha")
    for h in door.history(12):
        try:
            f = store.file(str(h.get("picture") or "").rsplit("/", 1)[-1])
            pics.append((h["at"], Path(f["path"]).read_bytes(), h["picture"]))
        except Exception:  # noqa: BLE001 — cleared out since
            continue
        if len(pics) == n:
            break
    if not pics:
        if not cams:
            raise RuntimeError("There's no front-door camera to look through.")
        pics = [(time.time(), cameras.snapshot(cam, timeout=12), "")]
    warm()                                        # loading it isn't part of how long it takes
    rows = []
    for at, jpeg, link in pics:
        row, (prompt, simple) = {"at": at, "picture": link}, door.visitor_prompts(jpeg, cam)
        for who, call in (("here", lambda: ask_local(jpeg, simple, 80)), ("cloud", lambda: cloud(jpeg, prompt, 80, True, True))):
            began = time.monotonic()
            try:
                row[who] = " ".join(call().split())[:240]
            except Exception as e:  # noqa: BLE001
                row[who] = _why(e) if who == "here" else "No answer."
            row[who + "_seconds"] = round(time.monotonic() - began, 1)
        try:
            from . import faces
            row["names"] = faces.names_in(jpeg) if store.get("faces_enabled") else []
        except Exception:  # noqa: BLE001
            row["names"] = []
        rows.append(row)
    return rows
