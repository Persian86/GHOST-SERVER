"""Room screen over-the-air updates: fetched from GitHub releases, offered only once approved."""
import hashlib
import json

import pytest
from fastapi.testclient import TestClient

from ghost_server import config, screen_firmware as sf, store


def image(version="0.4.1", size=4096):
    app = bytearray(size)
    app[0] = 0xE9
    app[12:14] = (9).to_bytes(2, "little")
    app[48:48 + len(version)] = version.encode()
    return bytes(app)


def release(version="0.4.1", tamper=False):
    app = image(version)
    meta = {"board": "waveshare-4b", "version": version, "size": len(app),
            "sha256": hashlib.sha256(app).hexdigest(), "commit": "abc"}
    sums = f"{meta['sha256']}  ghost_room_4b.bin\n"
    if tamper:
        app = app[:-1] + b"\x01"
    return meta, app, sums


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    store.init(tmp_path / "g.db")
    return tmp_path


def fake_github(monkeypatch, rel):
    meta, app, sums = rel
    files = {"https://x/firmware.json": json.dumps(meta).encode(), "https://x/app": app, "https://x/sums": sums.encode()}

    class R:
        def raise_for_status(self): pass
        def json(self):
            return [{"tag_name": f"screen-v{meta['version']}", "draft": False, "prerelease": False, "published_at": "now",
                     "assets": [{"name": "firmware.json", "browser_download_url": "https://x/firmware.json"},
                                {"name": "ghost_room_4b.bin", "browser_download_url": "https://x/app"},
                                {"name": "SHA256SUMS", "browser_download_url": "https://x/sums"}]},
                    {"tag_name": "v1.0-desktop", "draft": False, "prerelease": False, "assets": []}]
    import httpx
    monkeypatch.setattr(httpx, "get", lambda *a, **k: R())
    monkeypatch.setattr(sf, "_get", lambda url, limit: files[url])


def test_new_release_is_downloaded_checked_and_kept(env, monkeypatch):
    fake_github(monkeypatch, release("0.4.1"))
    st = sf.check(force=True)
    assert st["error"] == "" and sf.latest()["version"] == "0.4.1"
    assert sf.image_path("0.4.1").read_bytes()[:1] == b"\xe9"


def test_a_tampered_release_is_refused(env, monkeypatch):
    fake_github(monkeypatch, release("0.4.1", tamper=True))
    st = sf.check(force=True)
    assert "match" in st["error"] and sf.latest() is None


def test_nothing_offered_until_approved_then_only_to_older_screens(env, monkeypatch):
    fake_github(monkeypatch, release("0.4.1"))
    sf.check(force=True)
    screen = {"id": "s1", "name": "Kitchen", "kind": "room"}
    assert sf.offer(screen, "0.4.0") is None                      # not approved yet
    store.put(sf.APPROVED, "0.4.1")
    o = sf.offer(screen, "0.4.0")
    assert o["version"] == "0.4.1" and len(o["sha256"]) == 64
    assert sf.offer(screen, "0.4.1") is None                      # already there
    assert sf.offer({"id": "p", "kind": "phone"}, "0.4.0") is None  # not a screen
    store.put(sf.APPROVED, "")
    store.put(sf.AUTO, True)
    assert sf.offer(screen, "0.4.0")["version"] == "0.4.1"        # automatic


def test_screens_get_the_offer_and_the_image_over_the_api(env, monkeypatch):
    from ghost_server import app as appmod
    fake_github(monkeypatch, release("0.4.1"))
    sf.check(force=True)
    store.put("approve_new_devices", False)
    code = store.new_pair_code()
    did, key = store.redeem_pair_code(code, "Kitchen screen", "room")
    c = TestClient(appmod.app)
    h = {"Authorization": f"Bearer {key}", "X-Ghost-Firmware": "0.4.0"}
    assert "firmware" not in c.get("/api/v1/modes", headers=h).json()
    assert c.get("/api/v1/firmware/0.4.1/app.bin", headers=h).status_code == 404   # not approved
    store.put(sf.APPROVED, "0.4.1")
    fw = c.get("/api/v1/modes", headers=h).json()["firmware"]
    r = c.get(f"/api/v1/firmware/{fw['version']}/app.bin", headers=h)
    assert r.status_code == 200 and hashlib.sha256(r.content).hexdigest() == fw["sha256"]
    assert (store.get(sf.SEEN) or {})[did]["version"] == "0.4.0"
    pcode = store.new_pair_code()
    _, pkey = store.redeem_pair_code(pcode, "Phone", "phone")
    assert c.get("/api/v1/firmware/0.4.1/app.bin", headers={"Authorization": f"Bearer {pkey}"}).status_code == 403
    assert c.get("/api/v1/firmware/0.4.1/app.bin").status_code == 401
