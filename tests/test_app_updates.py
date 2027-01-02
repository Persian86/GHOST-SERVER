"""Ghost app over-the-air updates: fetched from private GitHub releases, offered only once approved."""
import hashlib
import json

import pytest
from fastapi.testclient import TestClient

from ghost_server import app_updates as au, config, store

PKG = "com.adam.ghosttablet"


def build(code=29000001, package=PKG, tamper=False):
    apk = b"PK\x03\x04" + bytes(range(256)) * 8
    meta = {"package": package, "version_code": code, "version_name": "1.4", "size": len(apk),
            "sha256": hashlib.sha256(apk).hexdigest(), "commit": "abc"}
    if tamper:
        apk = apk[:-1] + b"\x01"
    return meta, apk


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    store.init(tmp_path / "g.db")
    store.put(au.TOKEN, "github_pat_test")
    return tmp_path


def fake_github(monkeypatch, rel, status=200):
    meta, apk = rel
    seen = []

    class R:
        status_code = status
        def raise_for_status(self): pass
        def json(self):
            return [{"tag_name": f"app-{meta['version_code']}", "draft": False, "prerelease": False, "published_at": "now",
                     "assets": [{"name": "app.json", "url": "https://x/json"}, {"name": "app.apk", "url": "https://x/apk"}]},
                    {"tag_name": "app-5", "draft": False, "prerelease": False, "assets": []},
                    {"tag_name": "nightly", "draft": False, "prerelease": False, "assets": []}]

    def get(url, headers=None, **k):
        seen.append(headers["Authorization"])
        return R() if "Tablet" in url else type("E", (), {"status_code": 200, "raise_for_status": lambda s: None,
                                                          "json": lambda s: []})()
    import httpx
    monkeypatch.setattr(httpx, "get", get)
    files = {"https://x/json": json.dumps(meta).encode(), "https://x/apk": apk}
    monkeypatch.setattr(au, "_asset", lambda url, token, limit: files[url])
    return seen


def test_new_build_is_downloaded_checked_and_kept(env, monkeypatch):
    seen = fake_github(monkeypatch, build())
    st = au.check(force=True)
    assert st["errors"] == {} and au.latest(PKG)["version_code"] == 29000001
    assert seen and all(h == "Bearer github_pat_test" for h in seen)
    assert au.latest("com.adam.ghostagent") is None


def test_tampered_or_wrong_app_builds_are_refused(env, monkeypatch):
    fake_github(monkeypatch, build(tamper=True))
    assert "match" in au.check(force=True)["errors"][PKG] and au.latest(PKG) is None
    fake_github(monkeypatch, build(package="com.evil.app"))
    assert "not" in au.check(force=True)["errors"][PKG] and au.latest(PKG) is None


def test_no_token_means_no_check(env, monkeypatch):
    store.put(au.TOKEN, "")
    assert "token" in au.check(force=True)["errors"]["*"]


def test_token_is_never_shown_back(env):
    from ghost_server import app as appmod
    TestClient(appmod.app)
    assert au.TOKEN in store.SECRET_KEYS
    assert au.overview()["has_token"] is True and "github_pat_test" not in json.dumps(au.overview())


def test_nothing_offered_until_approved_then_only_to_older_builds(env, monkeypatch):
    fake_github(monkeypatch, build())
    au.check(force=True)
    assert au.offer(PKG, 28000000) is None
    store.put(au.APPROVED, {PKG: 29000001})
    o = au.offer(PKG, 28000000)
    assert o["version_code"] == 29000001 and o["path"] == f"/api/v1/apps/{PKG}/29000001.apk"
    assert au.offer(PKG, 29000001) is None
    assert au.offer("com.adam.ghostagent", 1) is None
    store.put(au.APPROVED, {})
    store.put(au.AUTO, True)
    assert au.offer(PKG, 1)["version_code"] == 29000001


def test_apps_get_the_offer_and_the_apk_over_the_api(env, monkeypatch):
    from ghost_server import app as appmod
    fake_github(monkeypatch, build())
    au.check(force=True)
    store.put("approve_new_devices", False)
    did, key = store.redeem_pair_code(store.new_pair_code(), "Kitchen tablet", "tablet")
    c = TestClient(appmod.app)
    h = {"Authorization": f"Bearer {key}"}
    q = f"/api/v1/app-update?package={PKG}&version_code=28000000&can_install=false"
    assert c.get(q, headers=h).json() == {}
    assert c.get(f"/api/v1/apps/{PKG}/29000001.apk", headers=h).status_code == 404
    store.put(au.APPROVED, {PKG: 29000001})
    o = c.get(q, headers=h).json()
    r = c.get(o["path"], headers=h)
    assert r.status_code == 200 and hashlib.sha256(r.content).hexdigest() == o["sha256"]
    assert store.get(au.SEEN)[did] == {**store.get(au.SEEN)[did], "version_code": 28000000, "can_install": False}
    dev = au.overview()["apps"][0]["devices"][0]
    assert dev["name"] == "Kitchen tablet" and dev["updating_to"] == 29000001
    assert c.get(o["path"]).status_code == 401
    assert c.get(f"/api/v1/apps/{PKG}/29000002.apk", headers=h).status_code == 404


def test_admin_can_save_token_approve_and_pause(env, monkeypatch):
    from ghost_server import app as appmod
    fake_github(monkeypatch, build())
    au.check(force=True)
    appmod.app.dependency_overrides[appmod.admin_auth] = lambda: True
    try:
        c = TestClient(appmod.app)
        assert c.post("/admin/api/app-updates", json={"token": "bad token!"}).status_code == 400
        assert c.post("/admin/api/app-updates", json={"approve": {PKG: 123}}).status_code == 400
        assert c.post("/admin/api/app-updates", json={"approve": {"com.x.y": 1}}).status_code == 400
        r = c.post("/admin/api/app-updates", json={"approve": {PKG: 29000001}}).json()
        assert r["apps"][0]["approved"] == 29000001
        r = c.post("/admin/api/app-updates", json={"approve": {PKG: 0}}).json()
        assert r["apps"][0]["approved"] == 0
        c.post("/admin/api/app-updates", json={"token": ""})
        assert c.get("/admin/api/app-updates").json()["has_token"] is False
    finally:
        appmod.app.dependency_overrides.clear()


def test_approving_tells_the_devices_running_that_app_to_update_now(env, monkeypatch):
    from ghost_server import app as appmod
    from ghost_server.hub import hub
    fake_github(monkeypatch, build())
    au.check(force=True)
    store.put(au.SEEN, {"tab": {"package": PKG, "version_code": 1}, "phone": {"package": "com.adam.ghostagent", "version_code": 1},
                        "gone": {"package": PKG, "version_code": 1}})
    sent = []
    monkeypatch.setattr(hub, "conns", {"tab": object(), "phone": object()})
    monkeypatch.setattr(hub, "send_sync", lambda d, m: sent.append((d, m)) or True)
    appmod.app.dependency_overrides[appmod.admin_auth] = lambda: True
    try:
        TestClient(appmod.app).post("/admin/api/app-updates", json={"approve": {PKG: 29000001}})
    finally:
        appmod.app.dependency_overrides.clear()
    assert sent == [("tab", {"type": "app_update", "package": PKG})]



def test_limited_devices_still_receive_the_update_nudge(monkeypatch):
    from ghost_server import access
    monkeypatch.setattr(access, "enabled", lambda: False)
    monkeypatch.setattr(access, "limited", lambda did: True)
    assert access.outgoing_allowed("kid-tablet", {"type": "app_update", "package": PKG})
    assert not access.outgoing_allowed("kid-tablet", {"type": "say", "text": "hi"})


def test_a_device_reports_what_stopped_its_update(env, monkeypatch):
    from ghost_server import app as appmod
    fake_github(monkeypatch, build())
    au.check(force=True)
    store.put("approve_new_devices", False)
    did, key = store.redeem_pair_code(store.new_pair_code(), "Hub", "tablet")
    c = TestClient(appmod.app)
    c.get(f"/api/v1/app-update?package={PKG}&version_code=1&problem=Android%20wants%20a%20tap%0A",
          headers={"Authorization": f"Bearer {key}"})
    dev = au.overview()["apps"][0]["devices"][0]
    assert dev["problem"] == "Android wants a tap "


DESK = "com.adam.ghostdesktop"


def test_the_desktop_app_gets_a_windows_installer_the_same_way(env, monkeypatch):
    from ghost_server import app as appmod
    exe = b"MZ" + bytes(range(256)) * 8
    meta = {"package": DESK, "version_code": 29000009, "version_name": "0.3.0", "size": len(exe),
            "sha256": hashlib.sha256(exe).hexdigest(), "commit": "abc"}
    app = next(a for a in au.APPS if a["package"] == DESK)
    au._verify(app, meta, exe)
    with pytest.raises(ValueError):                       # an APK, or anything else, is no Windows program
        bad = b"PK\x03\x04" + exe
        au._verify(app, {**meta, "size": len(bad), "sha256": hashlib.sha256(bad).hexdigest()}, bad)
    d = au._dir(DESK) / "29000009"
    d.mkdir(parents=True)
    (d / "app.exe").write_bytes(exe)
    (d / "app.json").write_text(json.dumps(meta))
    store.put("approve_new_devices", False)
    did, key = store.redeem_pair_code(store.new_pair_code(), "Office PC", "desktop")
    c, h = TestClient(appmod.app), {"Authorization": f"Bearer {key}"}
    q = f"/api/v1/app-update?package={DESK}&version_code=1"
    assert c.get(q, headers=h).json() == {}               # nothing until it's approved
    store.put(au.APPROVED, {DESK: 29000009})
    o = c.get(q, headers=h).json()
    assert o["path"] == f"/api/v1/apps/{DESK}/29000009.exe"
    assert c.get(o["path"], headers=h).content == exe
    assert c.get(o["path"].replace(".exe", ".apk"), headers=h).status_code == 404
    assert c.get(o["path"]).status_code == 401


def test_the_pc_app_gets_its_updates_away_from_home_too(env):
    from ghost_server import app as appmod, away, pc
    store.put("approve_new_devices", False)
    did, key = store.redeem_pair_code(store.new_pair_code(), "Alex PC app", "manager")
    pc.allow(did, True, True)
    meta, apk = build(code=30000001, package="com.adam.ghostpc")
    d = env / "apps" / "com.adam.ghostpc" / "30000001"
    d.mkdir(parents=True)
    (d / "app.apk").write_bytes(apk)
    (d / "app.json").write_text(json.dumps(meta))
    c, h = TestClient(appmod.app), {"Authorization": f"Bearer {key}", "Cf-Connecting-Ip": "203.0.113.9"}
    ask = lambda code: c.get("/api/v1/app-update", params={"package": "com.adam.ghostpc", "version_code": code}, headers=h).json()
    assert ask(1) == {}                                     # not approved yet
    store.put(au.APPROVED, {"com.adam.ghostpc": 30000001})
    offer = ask(1)
    assert offer["sha256"] == meta["sha256"] and c.get(offer["path"], headers=h).content == apk
    assert ask(30000001) == {}
