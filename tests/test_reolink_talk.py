"""Speaking through a doorbell behind a Reolink hub, against a pretend hub that speaks Reolink's own protocol."""
import asyncio
import struct
import threading
import time

import pytest

from ghost_server import camera_rtc, cameras, door, door_talk, reolink_talk as talk, store

PW = "p@ss w/rd"
ABILITY = ('<?xml version="1.0" encoding="UTF-8" ?>\n<body><TalkAbility version="1.1"><duplexList><duplex>FDX</duplex></duplexList>'
           "<audioStreamModeList><audioStreamMode>followVideoStream</audioStreamMode></audioStreamModeList><audioConfigList><audioConfig>"
           "<audioType>adpcm</audioType><sampleRate>16000</sampleRate><samplePrecision>16</samplePrecision><lengthPerEncoder>1024</lengthPerEncoder>"
           "<soundTrack>mono</soundTrack></audioConfig></audioConfigList></TalkAbility></body>")


def decode(block):
    """A plain DVI-4 decoder, written from the standard."""
    guess, at, _ = struct.unpack("<hBB", block[:4]); out = [guess]
    for b in block[4:]:
        for code in (b >> 4, b & 15):
            step = talk.STEPS[at]; d = step >> 3
            for bit, k in ((4, 0), (2, 1), (1, 2)):
                if code & bit: d += step >> k
            guess = max(-32768, min(32767, guess - d if code & 8 else guess + d)); at = max(0, min(88, at + talk.MOVES[code & 7])); out.append(guess)
    return out


class Hub:
    """Login, "what sound do you take?", start, pieces, stop."""
    def __init__(self, busy=0, speaker=True, wrong=False):
        self.busy, self.speaker, self.wrong, self.got, self.cmds, self.channels = busy, speaker, wrong, [], [], []
        self.up = threading.Event(); threading.Thread(target=lambda: asyncio.run(self.serve()), daemon=True).start(); assert self.up.wait(5)

    async def serve(self):
        s = await asyncio.start_server(self.client, "127.0.0.1", 0); self.port = s.sockets[0].getsockname()[1]; self.up.set()
        async with s: await s.serve_forever()

    async def client(self, r, w):
        from Cryptodome.Cipher import AES
        from reolink_aio.baichuan.util import encrypt_baichuan, md5_str_modern
        key = md5_str_modern(f"NONCE-{PW}")[:16].encode(); aes = lambda: AES.new(key=key, mode=AES.MODE_CFB, iv=b"0123456789abcdef", segment_size=128)
        try:
            while True:
                h = await r.readexactly(20); cmd, size, ident = struct.unpack("<III", h[4:16]); off = 0
                if h[18:20].hex() == "1464": off = struct.unpack("<I", await r.readexactly(4))[0]
                body = await r.readexactly(size); self.cmds.append(cmd)

                def reply(code, xml="", bc=False):
                    e = xml.encode(); e = encrypt_baichuan(e, ident & 255) if bc else aes().encrypt(e) if e else b""
                    if bc and code is None: w.write(h[:8] + struct.pack("<II", len(e), ident) + bytes.fromhex("12dd1466") + e)
                    else: w.write(h[:8] + struct.pack("<IIHHI", len(e), ident, code, 0x6414, 0) + e)
                if cmd == 1 and not size: reply(None, '<?xml version="1.0" encoding="UTF-8" ?>\n<body><Encryption version="1.1"><type>md5</type><nonce>NONCE</nonce></Encryption></body>', True)
                elif cmd == 1: reply(401 if self.wrong else 200, '' if self.wrong else '<?xml version="1.0" encoding="UTF-8" ?>\n<body><DeviceInfo version="1.1"><type>homehub</type><typeInfo>HOMEHUB</typeInfo><channelNum>8</channelNum></DeviceInfo></body>', True)
                elif cmd == 10: self.channels.append(ident & 255); reply(200, ABILITY if self.speaker else '<?xml version="1.0"?>\n<body/>')
                elif cmd == 201:
                    self.config = aes().decrypt(body[off:]).decode()
                    self.busy -= 1; reply(422 if self.busy >= 0 else 200)
                elif cmd == 202: self.ext = aes().decrypt(body[:off]).decode(); self.got.append(body[off:]); reply(200)
                else: reply(200)
                await w.drain()
        except (asyncio.IncompleteReadError, ConnectionError): pass


def sound(rate, seconds=.5):
    import math
    return b"".join(struct.pack("<h", int(9000 * math.sin(i * 2 * math.pi * 440 / rate))) for i in range(int(rate * seconds)))


def finished():
    for _ in range(100):
        if talk._one.acquire(blocking=False): talk._one.release(); return
        time.sleep(.1)
    raise AssertionError("still talking")


def test_what_is_said_arrives_whole(monkeypatch):
    monkeypatch.setattr(talk, "PLAY_OUT", .05); hub = Hub()
    assert talk.play(("127.0.0.1", "admin", PW, 2), sound, hub.port) == .5
    finished(); assert not talk.last["error"] and talk.last["taken"] == talk.last["sent"] == len(hub.got) == 8 and hub.channels == [3]
    assert "<channelId>2</channelId>" in hub.config and "<sampleRate>16000<" in hub.config and "<binaryData>1<" in hub.ext and hub.cmds[-2:] == [11, 2]
    heard = []
    for f in hub.got:
        size = struct.unpack("<H", f[4:6])[0]; assert f[:4] == b"01wb" and f[6:8] == f[4:6] and len(f) % 8 == 0; heard += decode(f[12:8 + size])
    want = struct.unpack("<8000h", sound(16000)); assert max(abs(a - b) for a, b in zip(want[200:], heard[200:8000])) < 700


def test_what_can_go_wrong_is_said_plainly(monkeypatch):
    monkeypatch.setattr(talk, "PLAY_OUT", .05); go = lambda h: talk.play(("127.0.0.1", "admin", PW, 0), sound, h.port)
    left_open = Hub(busy=1); assert go(left_open) == .5; finished(); assert left_open.cmds.count(201) == 2
    for h, words in ((Hub(busy=9), "already talking"), (Hub(speaker=False), "speaker"), (Hub(wrong=True), "user name or password")):
        with pytest.raises(talk.TalkError, match=words) as e: go(h)
        assert PW not in str(e.value) and "127.0" not in str(e.value); finished()


@pytest.mark.parametrize("url,want", [("rtsp://admin:p%40ss@192.0.2.9:554/Preview_03_sub", ("192.0.2.9", "admin", "p@ss", 2)),
    ("rtsp://a:b@192.0.2.9/h264Preview_01_main", ("192.0.2.9", "a", "b", 0)), ("rtsp://a:b@192.0.2.9/stream1", None), ("", None)])
def test_which_links_are_reolinks(url, want): assert talk.target(url) == want


def test_the_ordinary_way_is_still_there(tmp_path, monkeypatch):
    store.init(tmp_path / "t.db"); store.put("camera_webrtc_enabled", True); cam = cameras.Cam("camera.d", "Door", "ha"); used = []
    monkeypatch.setattr(door_talk, "_convert", lambda s, rate, kind: b"x"); monkeypatch.setattr(door_talk, "play", lambda c, s: (used.append("relay"), 1.0)[1])
    monkeypatch.setattr(talk, "play", lambda where, s: (used.append("hub"), 2.0)[1])
    monkeypatch.setattr(camera_rtc, "source", lambda c, q="preview": "rtsp://a:b@192.0.2.9/Preview_03_sub"); assert door_talk.send(cam, b"s") == 2.0
    def no(*a): raise talk.TalkError("The hub said no.")
    monkeypatch.setattr(talk, "play", no); assert door_talk.send(cam, b"s") == 1.0
    def neither(c, s): raise door_talk.DoorError("rtsp")
    monkeypatch.setattr(door_talk, "play", neither)
    with pytest.raises(door_talk.DoorError, match="The hub said no"): door_talk.send(cam, b"s")


def test_walking_up_is_not_announced_over_the_bell(monkeypatch):
    from types import SimpleNamespace as NS
    said = []; monkeypatch.setattr(door, "recognise", lambda j, c, wait=0: ([], j)); monkeypatch.setattr(door, "deliver", lambda *a, **k: said.append(a[0]))
    monkeypatch.setattr(door, "_last_ring", {"b": time.time() - 5}); w = NS(cam=cameras.Cam("c", "Door", "ha"))
    door.on_motion(w, "A man.", b"", False); assert not said
    door.on_motion(w, "Fire!", b"", True); monkeypatch.setattr(door, "_last_ring", {"b": time.time() - 90}); door.on_motion(w, "A man.", b"", False); assert said == ["Fire!", "A man."]


def test_a_message_given_up_on_is_never_said_late(monkeypatch):
    """The screen was told it didn't work, and the ordinary way may have said it by now."""
    monkeypatch.setattr(talk, "PLAY_OUT", .05); monkeypatch.setattr(talk, "START_WAIT", .3); hub = Hub()
    def slow(rate): time.sleep(1.2); return sound(rate)
    with pytest.raises(talk.TalkError, match="too long"): talk.play(("127.0.0.1", "admin", PW, 0), slow, hub.port)
    finished(); assert not hub.got and 201 not in hub.cmds
