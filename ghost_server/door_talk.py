"""Talking through the doorbell: hold-to-talk from a screen, Ghost speaking a message, the doorbell's own quick
replies, and hearing the person outside.

A Reolink doorbell is spoken to the way Reolink's app does it (reolink_talk.py), which also works behind a Home Hub.
Any other goes through the private camera relay (go2rtc), the same one that carries the live video. The
relay fetches the sound from Ghost at a one-use address only this machine can open, paced as it is spoken, and passes
it to the doorbell's speaker. Nothing said is kept.
"""
from __future__ import annotations

import asyncio
import re
import secrets
import struct
import subprocess
import threading
import time
from urllib.parse import urlsplit

import httpx

from . import camera_rtc, reolink_talk, store

MOST_SECONDS = 20
MAX_BYTES = 2_000_000                 # 20 s of 48 kHz mono, with room
RATE, STEP = 8000, 160                # what doorbell speakers take: G.711 A-law, 20 ms at a time
TAIL = RATE * 3 // 5                  # silence after the words, so the doorbell doesn't clip the last one
_lock = threading.Lock()
_sounds: dict[str, tuple[float, bytes]] = {}


class DoorError(Exception):
    """Words to show the person, never a camera address."""


def door_camera():
    from .tools.security import _door_cam
    return _door_cam()


def ready(cam) -> bool:
    """Can sound be sent to this camera at all? Only the relay's own camera link carries it."""
    return bool(cam and store.get("camera_webrtc_enabled") is True and camera_rtc.source(cam))


def _convert(sound: bytes, rate: int, kind: str) -> bytes:
    """Any short recording as plain sound, levelled so it can be heard outside."""
    if not sound or len(sound) > MAX_BYTES:
        raise DoorError("That recording is empty or too long.")
    try:
        r = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "wav", "-i", "pipe:0", "-t", str(MOST_SECONDS), "-vn",
                            "-af", "highpass=f=120,dynaudnorm=f=150:g=5", "-ac", "1", "-ar", str(rate), "-f", kind, "pipe:1"],
                           input=sound, capture_output=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        raise DoorError("Ghost Server couldn't prepare that sound.") from None
    if r.returncode or len(r.stdout) < rate // 5 * (2 if kind == "s16le" else 1):
        raise DoorError("That was too short to send. Hold the button while you talk.")
    return r.stdout


def to_alaw(sound: bytes) -> bytes:
    return _convert(sound, RATE, "alaw")


def wav_header(size: int) -> bytes:
    return (b"RIFF" + struct.pack("<I", 36 + size) + b"WAVEfmt " + struct.pack("<IHHIIHH", 16, 6, 1, RATE, RATE, 1, 8)
            + b"data" + struct.pack("<I", size))


def _keep(sound: bytes) -> str:
    tok, now = secrets.token_urlsafe(24), time.time()
    with _lock:
        for k in [k for k, (until, _) in _sounds.items() if until < now]:
            del _sounds[k]
        _sounds[tok] = (now + 30, sound)
    return tok


def take(tok: str) -> bytes | None:
    """The sound behind an address, once."""
    with _lock:
        until, sound = _sounds.pop(tok, (0, b""))
    return sound if until > time.time() else None


async def spoken(sound: bytes):
    """The sound at the speed it was said: the relay passes it on as it arrives."""
    sound += b"\xd5" * TAIL                                     # A-law silence
    yield wav_header(len(sound))
    start = time.monotonic()
    for n, i in enumerate(range(0, len(sound), STEP)):
        ahead = start + n * STEP / RATE - time.monotonic() - .06
        if ahead > 0:
            await asyncio.sleep(ahead)
        yield sound[i:i + STEP]


def _here() -> str:
    """Where the relay finds Ghost: they share this machine."""
    import os
    if (urlsplit(camera_rtc.relay_url()).hostname or "") not in ("127.0.0.1", "localhost", "::1"):
        raise DoorError("Talking at the door needs the camera relay on the same machine as Ghost Server.")
    return f"http://127.0.0.1:{int(os.environ.get('GHOST_PORT') or 8780)}"


def play(cam, sound: bytes, client_factory=None) -> float:
    """Send A-law sound to the doorbell. Returns how many seconds it will take to say."""
    if not ready(cam):
        raise DoorError("Ghost can't talk through this doorbell yet: it needs a direct stream link on the admin page (Cameras).")
    url = camera_rtc.source(cam)
    try:
        base, here = camera_rtc.relay_url(), _here()
    except camera_rtc.CameraRTCError as e:
        raise DoorError(str(e)) from None
    name = camera_rtc.stream_name(url)
    tok = _keep(sound)
    try:
        with (client_factory or httpx.Client)(timeout=httpx.Timeout(20, connect=3), trust_env=False, follow_redirects=False) as c:
            if c.get(base + "/api/streams", params={"src": name}).status_code == 404:
                if c.patch(base + "/api/streams", params={"name": name, "src": url}).status_code >= 300:
                    raise DoorError("The camera relay couldn't reach the doorbell.")
            r = c.post(base + "/api/streams", params={"dst": name, "src": f"{here}/door-sound/{tok}"})
    except DoorError:
        raise
    except Exception:                                           # noqa: BLE001 — errors here can carry the camera's password
        raise DoorError("The camera relay didn't answer. Check that go2rtc is running.") from None
    if r.status_code >= 300:
        take(tok)
        raise DoorError("The doorbell didn't accept the sound. It may not allow talking over its RTSP link.")
    return round((len(sound) + TAIL) / RATE, 1)


def send(cam, sound: bytes) -> float:
    """A short recording, said at the door. Returns how many seconds it takes."""
    where = reolink_talk.target(camera_rtc.source(cam) or "") if ready(cam) else None
    if where:
        _convert(sound, RATE, "alaw")                           # too short, too long, not sound: say so before anything is opened
        try:
            return reolink_talk.play(where, lambda rate: _convert(sound, rate, "s16le"))
        except reolink_talk.TalkError as e:
            try:                                                # a doorbell linked directly may still take it the ordinary way
                return play(cam, to_alaw(sound))
            except DoorError:
                raise DoorError(str(e)) from None
    return play(cam, to_alaw(sound))


def say(text: str) -> float:
    """Ghost's own voice at the door."""
    from . import speech
    text = " ".join(str(text or "").split())[:300]
    if not text:
        raise DoorError("What should I say at the door?")
    cam = door_camera()
    if not ready(cam):
        play(cam, b"")                                          # says why it can't
    try:
        sound = speech.make(text)
    except Exception:                                           # noqa: BLE001
        raise DoorError("Ghost's voice isn't available right now.") from None
    return send(cam, sound)


# ── the doorbell's own quick replies (Reolink, through Home Assistant) ───────
def _reply_select() -> dict | None:
    """The "play quick reply" list. Never the "auto quick reply" one: that is a setting."""
    from .tools.home import _states
    cam = door_camera()
    found = [s for s in _states() if re.search(r"^select\..*quick_reply", s["entity_id"]) and "auto" not in s["entity_id"]]
    near = re.sub(r"[^a-z0-9]", "", cam.name.lower()) if cam else ""
    found.sort(key=lambda s: near not in re.sub(r"[^a-z0-9]", "", s["entity_id"]))
    return found[0] if found else None


def replies() -> list[str]:
    try:
        s = _reply_select()
    except Exception:                                           # noqa: BLE001 — no Home Assistant: no quick replies
        return []
    options = (s or {}).get("attributes", {}).get("options") or []
    return [str(o) for o in options if str(o).lower() not in ("off", "none", "unknown")][:6]


def reply(option: str) -> None:
    from .tools.home import _req
    s = _reply_select()
    if not s or option not in (s.get("attributes") or {}).get("options", []):
        raise DoorError("The doorbell doesn't have that quick reply.")
    _req("POST", "/api/services/select/select_option", json={"entity_id": s["entity_id"], "option": option}).raise_for_status()


def status() -> dict:
    cam = door_camera()
    return {"camera": cam.name if cam else "", "talk": ready(cam), "hear": ready(cam), "replies": replies() if cam else []}


# ── hearing them ─────────────────────────────────────────────────────────────
async def listen(cam, most: float):
    """The doorbell's microphone as 16 kHz, 16-bit, mono sound, until the link ends or the listener goes."""
    url = camera_rtc.source(cam) if ready(cam) else None
    if not url:
        raise DoorError("This camera has no direct stream link, so Ghost can't hear it.")

    async def gen():
        # Started here, not before: if the listener has already gone this never runs, and nothing is left listening.
        proc = await asyncio.create_subprocess_exec(
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-rtsp_transport", "tcp", "-fflags", "nobuffer", "-flags", "low_delay",
            "-i", url, "-vn", "-ac", "1", "-ar", "16000", "-f", "s16le", "-flush_packets", "1", "pipe:1",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        end = time.monotonic() + most
        try:
            while time.monotonic() < end:
                chunk = await asyncio.wait_for(proc.stdout.read(3200), 20)
                if not chunk:
                    break
                yield chunk
        except asyncio.TimeoutError:
            pass
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
    return gen()
