"""Away from home through Cloudflare: only the away phone's API gets through."""
import pytest
from fastapi.testclient import TestClient

from ghost_server import away, store

CF = {"Cf-Connecting-Ip": "203.0.113.9", "Cf-Ray": "abc"}


@pytest.fixture
def env(tmp_path):
    store.init(tmp_path / "a.db")
    store.put("approve_new_devices", False)
    phone = store.redeem_pair_code(store.new_pair_code(), "Adam Mobile", "phone")
    tablet = store.redeem_pair_code(store.new_pair_code(), "Kitchen tablet", "tablet")
    store.put(away.URL, "https://ghostai.jp.net")
    store.put(away.DEVICES, "Adam Mobile")
    store.put(away.CF_ID, "abc123.access")
    store.put(away.CF_SECRET, "s3cretvalue1234567890")
    from ghost_server import app as appmod
    return TestClient(appmod.app), phone, tablet


def test_the_away_phone_works_through_cloudflare_and_nothing_else_does(env):
    c, (pid, pkey), (tid, tkey) = env
    assert c.get("/api/v1/health", headers=CF).status_code == 200
    assert c.get("/api/v1/key", headers={**CF, "Authorization": f"Bearer {pkey}"}).status_code == 200
    assert c.get("/api/v1/key", headers={**CF, "Authorization": f"Bearer {tkey}"}).status_code == 403
    assert c.get("/api/v1/key", headers=CF).status_code == 403
    assert c.get("/", headers=CF).status_code == 403                       # the admin page
    assert c.get("/admin/api/away", headers=CF).status_code == 403
    assert c.post("/api/v1/pair", headers=CF, json={}).status_code == 403
    assert c.get("/api/v1/key", headers={"Authorization": f"Bearer {tkey}"}).status_code == 200   # at home: as before


def test_the_agent_link_through_cloudflare_needs_the_away_phone(env):
    c, (pid, pkey), (tid, tkey) = env
    from starlette.websockets import WebSocketDisconnect
    with pytest.raises(WebSocketDisconnect):
        with c.websocket_connect(f"/api/v1/agent?key={tkey}", headers=CF) as ws:
            ws.receive_json()
    with c.websocket_connect(f"/api/v1/agent?key={pkey}", headers=CF) as ws:
        assert ws.receive_json()["type"] == "welcome"


def test_the_phone_gets_the_away_settings_only_at_home(env):
    c, (pid, pkey), (tid, tkey) = env
    got = c.get("/api/v1/away", headers={"Authorization": f"Bearer {pkey}"}).json()
    assert got == {"url": "https://ghostai.jp.net", "cf_access_client_id": "abc123.access",
                   "cf_access_client_secret": "s3cretvalue1234567890"}
    assert c.get("/api/v1/away", headers={"Authorization": f"Bearer {tkey}"}).json() == {}
    assert c.get("/api/v1/away", headers={**CF, "Authorization": f"Bearer {pkey}"}).json() == {}


def test_secrets_are_masked_and_the_address_must_be_https(env):
    assert away.CF_SECRET in store.SECRET_KEYS and away.CF_ID in store.SECRET_KEYS
    store.put(away.URL, "http://ghostai.jp.net")
    assert away.url() == ""


def test_a_live_map_link_opens_through_cloudflare(env):
    c, _, _ = env
    # The link's own token protects it (like /cam/): an unknown one is refused by the page, not the tunnel.
    assert away.permitted("/track/abc123", "", {}) and away.permitted("/track/abc123/live", "", {})
    assert c.get("/track/nonsense", headers=CF).status_code != 403
    assert not away.permitted("/track/../admin", "", {})


def test_away_the_camera_page_skips_webrtc_and_uses_the_picture_stream(env, monkeypatch):
    from ghost_server import camera_rtc, cameras
    c, _, _ = env
    monkeypatch.setattr(camera_rtc, "options", lambda cams: [{"enabled": True, "main": True} for _ in cams])
    tok = cameras.issue([cameras.Cam("camera.door", "Door", "ha")])
    home = c.get(f"/cam/{tok}").text
    away_page = c.get(f"/cam/{tok}", headers=CF).text
    assert '"enabled": true' in home and '"enabled": false' in away_page
