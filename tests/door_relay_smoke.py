"""The whole talk path with a real go2rtc (python tests/door_relay_smoke.py path/to/go2rtc): Ghost Server, the relay, and a
pretend doorbell whose speaker is a file. Run by hand; the ordinary tests don't need the relay."""
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

os.environ["GHOST_DATA"] = tempfile.mkdtemp()
os.environ["GHOST_PORT"] = "18780"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
heard, said = bytearray(), []
SDP = ("v=0\r\no=- 1 1 IN IP4 127.0.0.1\r\ns=door\r\nt=0 0\r\na=control:*\r\n"
       "m=video 0 RTP/AVP 96\r\na=rtpmap:96 H264/90000\r\na=control:track1\r\na=recvonly\r\n")
BACK = "m=audio 0 RTP/AVP 8\r\na=rtpmap:8 PCMA/8000\r\na=control:track3\r\na=sendonly\r\n"


def doorbell(sock):
    while True:
        c, _ = sock.accept()
        threading.Thread(target=visit, args=(c,), daemon=True).start()


def visit(c):
    buf, chan = b"", {}
    while True:
        try:
            d = c.recv(65536)
        except OSError:
            return
        if not d:
            return
        buf += d
        while buf:
            if buf[:1] == b"$":
                if len(buf) < 4 or len(buf) < 4 + int.from_bytes(buf[2:4], "big"):
                    break
                n = int.from_bytes(buf[2:4], "big")
                if chan.get(buf[1]) == "track3":
                    heard.extend(buf[16:4 + n])                    # past the RTP header
                    said.append(time.monotonic())
                buf = buf[4 + n:]
                continue
            if b"\r\n\r\n" not in buf:
                break
            head, buf = buf.split(b"\r\n\r\n", 1)
            t = head.decode()
            verb, uri = t.split()[:2]
            out, body = [f"CSeq: {re.search(r'CSeq: *(.+)', t, re.I)[1].strip()}", "Session: 7"], ""
            if verb == "OPTIONS":
                out.append("Public: OPTIONS, DESCRIBE, SETUP, PLAY, TEARDOWN")
            elif verb == "DESCRIBE":
                body = SDP + (BACK if "backchannel" in t else "")
                out += ["Content-Type: application/sdp", f"Content-Base: {uri}/", f"Content-Length: {len(body)}"]
            elif verb == "SETUP":
                tr = re.search(r"Transport: *(.+)", t, re.I)[1].strip()
                chan[int(re.search(r"interleaved=(\d+)", tr)[1])] = uri.rsplit("/", 1)[-1]
                out.append("Transport: " + tr)
            c.sendall(("RTSP/1.0 200 OK\r\n" + "\r\n".join(out) + "\r\n\r\n" + body).encode())


sock = socket.create_server(("127.0.0.1", 18554))
threading.Thread(target=doorbell, args=(sock,), daemon=True).start()
conf = Path(os.environ["GHOST_DATA"]) / "relay.yaml"
conf.write_text(Path(__file__).resolve().parents[1].joinpath("go2rtc.yaml").read_text().replace(":8555", ":18555").replace("1984", "11984"))
relay = subprocess.Popen([sys.argv[1], "-c", str(conf)])
try:
    import uvicorn
    from ghost_server import cameras, door_talk, store
    from ghost_server.app import app
    threading.Thread(target=lambda: uvicorn.run(app, host="127.0.0.1", port=18780, log_level="warning"), daemon=True).start()
    time.sleep(5)
    store.put("camera_webrtc_enabled", True)
    store.put("camera_go2rtc_url", "http://127.0.0.1:11984")
    cam = cameras.Cam("rtsp:door", "Front Door", "rtsp", "rtsp://viewer:secret@127.0.0.1:18554/main")
    wav = subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "sine=440:duration=2", "-ar", "16000", "-f", "wav", "pipe:1"],
                         capture_output=True, check=True).stdout
    for turn in (1, 2):                                            # and again straight after
        heard.clear(); said.clear()
        t0 = time.monotonic()
        seconds = door_talk.play(cam, door_talk.to_alaw(wav))
        first = time.monotonic() - t0
        time.sleep(seconds + 1.5)
        long = said[-1] - said[0] if said else 0
        print(f"turn {turn}: accepted in {first:.2f}s, {len(heard) / 8000:.2f}s of sound over {long:.2f}s")
        assert len(heard) / 8000 > 2.2 and abs(long - seconds) < .7
        assert len(set(heard[2000:6000])) > 20, "silence reached the doorbell"
    print("PASS: words reach a doorbell's speaker through the relay, at speaking speed")
finally:
    relay.kill()
