"""Speaking through a Reolink doorbell the way Reolink's own app does.

A Home Hub or recorder doesn't pass speech on over RTSP, so go2rtc has nowhere to send it. The app uses Reolink's own
connection (port 9000) with the hub's normal user name and password, which are already in the camera's direct link.

The connection is reolink-aio's. The talk part (the frame layout, the ADPCM coding and its tables) follows that project's
pull request 219. MIT License, Copyright (c) 2023 starkillerOG: see third_party/reolink-aio-LICENSE.txt.
"""
from __future__ import annotations

import asyncio
import re
import struct
import threading
import time
from concurrent.futures import Future
from typing import Callable
from urllib.parse import unquote, urlsplit
from xml.etree import ElementTree

STEPS = (7, 8, 9, 10, 11, 12, 13, 14, 16, 17, 19, 21, 23, 25, 28, 31, 34, 37, 41, 45, 50, 55, 60, 66, 73, 80, 88, 97, 107, 118, 130, 143, 157, 173, 190,
         209, 230, 253, 279, 307, 337, 371, 408, 449, 494, 544, 598, 658, 724, 796, 876, 963, 1060, 1166, 1282, 1411, 1552, 1707, 1878, 2066, 2272,
         2499, 2749, 3024, 3327, 3660, 4026, 4428, 4871, 5358, 5894, 6484, 7132, 7845, 8630, 9493, 10442, 11487, 12635, 13899, 15289, 16818, 18500,
         20350, 22385, 24623, 27086, 29794, 32767)
MOVES = (-1, -1, -1, -1, 2, 4, 6, 8)
LEAD = .25              # seconds kept waiting in the doorbell, so a hiccup isn't heard
PLAY_OUT = 1.5          # it runs about a second behind; closing sooner cuts off the last word
START_WAIT = 15
EXTENSION = '<?xml version="1.0" encoding="UTF-8" ?>\n<Extension version="1.1">\n<binaryData>1</binaryData>\n<channelId>{}</channelId>\n</Extension>\n'
CONFIG = ('<?xml version="1.0" encoding="UTF-8" ?>\n<body>\n<TalkConfig version="1.1">\n<channelId>{channel}</channelId>\n<duplex>{duplex}</duplex>\n'
          "<audioStreamMode>{mode}</audioStreamMode>\n<audioConfig>\n<audioType>adpcm</audioType>\n<sampleRate>{rate}</sampleRate>\n"
          "<samplePrecision>16</samplePrecision>\n<lengthPerEncoder>{length}</lengthPerEncoder>\n<soundTrack>mono</soundTrack>\n</audioConfig>\n"
          "</TalkConfig>\n</body>\n")
_one = threading.Lock()
last = {"at": 0.0, "sent": 0, "taken": 0, "error": ""}       # how the latest go went, for the front-door check


class TalkError(Exception):
    """Words to show the person, never an address."""


def target(url: str) -> tuple[str, str, str, int] | None:
    """(host, user, password, channel) from a Reolink RTSP link, or None if it isn't one."""
    try:
        p = urlsplit(url or "")
        m = re.search(r"/(?:h26[45])?preview_(\d+)_(?:main|sub|ext|autotrack)", p.path, re.I)
        if p.scheme.lower() not in ("rtsp", "rtsps") or not m or not p.hostname or not p.username:
            return None
        return p.hostname, unquote(p.username), unquote(p.password or ""), max(0, int(m[1]) - 1)
    except ValueError:
        return None


class Coder:
    """16-bit sound → the 4-bit blocks (DVI-4) the doorbell plays."""

    def __init__(self, length: int) -> None:
        self.samples, self._at = length + 1, 0

    def block(self, pcm: bytes) -> bytes:
        pcm = pcm[:self.samples * 2].ljust(self.samples * 2, b"\0")
        s = struct.unpack(f"<{self.samples}h", pcm)
        guess, at, out, high = s[0], self._at, bytearray(struct.pack("<hBB", s[0], self._at, 0)), None
        for v in s[1:]:
            step, code, diff = STEPS[at], 0, v - guess
            if diff < 0:
                code, diff = 8, -diff
            moved = step >> 3
            for bit, part in ((4, step), (2, step >> 1), (1, step >> 2)):
                if diff >= part:
                    code |= bit
                    diff -= part
                    moved += part
            guess = max(-32768, min(32767, guess - moved if code & 8 else guess + moved))
            at = max(0, min(88, at + MOVES[code & 7]))
            if high is None:
                high = code
            else:
                out.append(high << 4 | code)
                high = None
        self._at = at
        return bytes(out)


def frame(block: bytes) -> bytes:
    size = len(block) + 4
    f = b"01wb" + struct.pack("<HHHH", size, size, 0x0100, 2) + block
    return f + b"\0" * (-len(f) % 8)


def ability(xml: str) -> dict | None:
    """The sound this doorbell takes, or None if it has no speaker Ghost can use."""
    root = ElementTree.fromstring(xml)
    modes = [m.text for m in root.iter("audioStreamMode") if m.text]
    for a in root.iter("audioConfig"):
        if a.findtext("audioType") == "adpcm":
            rate, length = int(a.findtext("sampleRate") or 16000), int(a.findtext("lengthPerEncoder") or 1024)
            if 8000 <= rate <= 48000 and 2 <= length <= 8192 and length % 2 == 0:
                return {"duplex": root.findtext(".//duplex") or "FDX", "rate": rate, "length": length,
                        "mode": "followVideoStream" if "followVideoStream" in modes or not modes else modes[0]}
    return None


async def _speak(where: tuple[str, str, str, int], sound: Callable[[int], bytes], started: Future, port: int) -> None:
    from reolink_aio.api import Host
    from reolink_aio.baichuan.util import HEADER_MAGIC
    from reolink_aio.enums import ConnectionEnum
    from reolink_aio.exceptions import ApiError
    host, user, password, channel = where
    api = Host(host, user, password, bc_port=port, bc_connection=ConnectionEnum.tcp)
    bc, talking = api.baichuan, False
    usual = bc._push_callback

    def pushed(cmd_id, *rest):
        if cmd_id == 202:                      # "got that piece"
            last["taken"] += 1
        else:
            usual(cmd_id, *rest)
    bc._push_callback = pushed
    try:
        await bc.login()
        kind = ability(await bc.send(cmd_id=10, channel=channel))
        if not kind:
            raise TalkError("This doorbell doesn't offer a speaker Ghost can use.")
        pcm = await asyncio.to_thread(sound, kind["rate"])
        if started.cancelled():                                     # they've been told it didn't work: don't say it late
            return
        body = CONFIG.format(channel=channel, **kind)
        try:
            await bc.send(cmd_id=201, channel=channel, body=body)
        except ApiError as e:
            if e.rspCode not in (421, 422):
                raise
            await bc.send(cmd_id=11, channel=channel)               # left open by an earlier go
            try:
                await bc.send(cmd_id=201, channel=channel, body=body)
            except ApiError as again:
                raise TalkError("Somebody is already talking through the doorbell, perhaps in the Reolink app.") from again
        talking = True
        coder = Coder(kind["length"])
        size, lasts = coder.samples * 2, coder.samples / kind["rate"]
        if not started.set_running_or_notify_cancel():
            return
        started.set_result(round(len(pcm) / 2 / kind["rate"], 1))
        bc._mess_id = (bc._mess_id + 1) % 16777216
        ident = (bc._mess_id << 8) + channel + 1
        begun = time.monotonic()
        for n, i in enumerate(range(0, len(pcm), size)):
            wait = begun + n * lasts - LEAD - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            ext, piece = bc._aes_encrypt(EXTENSION.format(channel).encode()), frame(coder.block(pcm[i:i + size]))
            head = bytes.fromhex(HEADER_MAGIC) + struct.pack("<III", 202, len(ext) + len(piece), ident) + bytes.fromhex("00001464") + struct.pack("<I", len(ext))
            await bc._connection.send_without_wait(head + ext + piece, 202)
            last["sent"] += 1
        await asyncio.sleep(max(0, begun + (n + 1) * lasts + PLAY_OUT - time.monotonic()))
    finally:
        try:
            async with asyncio.timeout(6):
                if talking:
                    await bc.send(cmd_id=11, channel=channel)
                await bc.logout()
        except Exception:  # noqa: BLE001 — it's said; leaving untidily is fine
            pass
        if api._aiohttp_session and not api._aiohttp_session.closed:
            await api._aiohttp_session.close()


def play(where: tuple[str, str, str, int], sound: Callable[[int], bytes], port: int = 9000) -> float:
    """Say it. sound(rate) gives 16-bit mono at that rate. Returns its length as soon as the doorbell has started to listen."""
    if not _one.acquire(blocking=False):
        raise TalkError("Something is still being said at the door. Try again in a moment.")
    started: Future = Future()
    last.update(at=time.time(), sent=0, taken=0, error="")

    def run() -> None:
        try:
            asyncio.run(_speak(where, sound, started, port))
        except BaseException as e:  # noqa: BLE001
            last["error"] = str(e) if isinstance(e, TalkError) else type(e).__name__
            if not started.done():
                started.set_exception(e)
        finally:
            _one.release()
    threading.Thread(target=run, name="Door talk", daemon=True).start()
    try:
        return started.result(START_WAIT)
    except TalkError:
        raise
    except Exception as e:  # noqa: BLE001 — the library's own words can hold the address
        started.cancel()
        name = type(e).__name__
        raise TalkError({"CredentialsInvalidError": "The Reolink hub refused Ghost's user name or password.",
                         "TimeoutError": "The doorbell took too long to answer.",
                         "ReolinkConnectionError": "Ghost couldn't reach the Reolink hub on port 9000."}.get(name, f"The Reolink hub didn't accept it ({name}).")) from None
