"""Guard mode watches a camera's direct live video when it has one, instead of hub snapshots."""
import io
import time

from ghost_server import cameras, guard

JPEG = b"\xff\xd8" + b"x" * 50 + b"\xff\xd9"


class FakeProc:
    def __init__(self, data):
        self.stdout = io.BytesIO(data)
    def kill(self):
        pass


def test_feed_keeps_the_latest_frame():
    guard._stop.clear()
    f = guard.Feed("rtsp://x", opener=lambda: FakeProc(JPEG + JPEG.replace(b"x", b"y"))).start()
    for _ in range(50):
        try:
            frame = f.latest()
            if b"y" in frame:
                break
        except RuntimeError:
            pass
        time.sleep(0.02)
    guard._stop.set()
    assert frame.startswith(b"\xff\xd8") and b"y" in frame


def test_no_picture_is_an_error_not_an_old_frame():
    f = guard.Feed("rtsp://x", opener=lambda: FakeProc(b""))
    f.frame, f.at = JPEG, time.time() - 60
    try:
        f.latest()
        assert False, "a minute-old picture must not be used"
    except RuntimeError:
        pass


def test_cameras_with_direct_video_use_it(monkeypatch):
    cam = cameras.Cam("camera.gate_fluent", "GATE", "ha")
    monkeypatch.setattr(guard, "_direct_url", lambda c: "rtsp://hub/Preview_01_sub")
    started = []
    monkeypatch.setattr(guard.Feed, "start", lambda self: started.append(self.url) or self)
    monkeypatch.setattr(guard, "_watch_loop", lambda *a: None)
    guard._watch(cam)
    assert started == ["rtsp://hub/Preview_01_sub"] and guard._status["sources"]["GATE"] == "live video"
    monkeypatch.setattr(guard, "_direct_url", lambda c: "")
    guard._watch(cam)
    assert guard._status["sources"]["GATE"] == "snapshots"
