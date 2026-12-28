"""Cameras keep working when they're renamed or move to another address."""
import asyncio

import httpx
import pytest

from ghost_server import camera_links, camera_rtc, cameras, frigate, guard, store

HA = [("camera.porch_light_fluent", "Porchlight"), ("camera.west_shed_fluent", "Workshop"), ("camera.orchard_fluent", "Top Gate"),
      ("camera.cam9_fluent", "Orchard Camera"), ("camera.loft_cam_fluent", "Attic")]


@pytest.fixture
def cams(tmp_path, monkeypatch):
    store.init(tmp_path / "c.db"); camera_rtc._dead.clear(); monkeypatch.setattr(frigate, "_now", {"at": 0.0, "cams": []})
    monkeypatch.setattr(cameras, "ha_cameras", lambda: [cameras.Cam(i, n, "ha", area="Garden" if n in ("Top Gate", "Orchard Camera") else "") for i, n in HA])
    store.put("camera_webrtc_enabled", True)
    store.put("camera_direct_streams", "PORCH LIGHT = rtsp://u:p%40:w@10.0.0.1:554/sub\nWEST SHED = rtsp://u:p@10.0.0.2:554/sub\nORCHARD END = rtsp://u:p@10.0.0.3:554/sub")
    store.put("camera_main_streams", "PORCH LIGHT = rtsp://u:p%40:w@10.0.0.1:554/main")
    return lambda: {c.name: c for c in cameras.all_cameras()}


def test_a_renamed_camera_keeps_its_direct_link_and_isnt_shown_twice(cams):
    got = cams(); assert set(got) == {"Porchlight", "Workshop", "Top Gate", "Orchard Camera", "Attic", "ORCHARD END"}
    assert camera_rtc.source(got["Porchlight"]).endswith("0.1:554/sub") and camera_rtc.source(got["Porchlight"], "main").endswith("/main")
    assert camera_rtc.source(got["Workshop"]).endswith("0.2:554/sub") and not camera_rtc.source(got["Orchard Camera"])


def test_a_name_means_only_that_camera(cams):
    for said in ("orchard", "Orchard", "the orchard camera", "Orchard Camera"):
        assert [c.name for c in cameras.find(said)] == ["Orchard Camera"], said
    assert [c.name for c in cameras.find("porchlight")] == ["Porchlight"] and len(cameras.find("all")) == 6
    assert {c.name for c in cameras.find("garden")} >= {"Top Gate", "Orchard Camera"}


def test_renaming_a_link_joins_it_to_its_camera_and_saved_choices_follow(cams):
    camera_links.change("ORCHARD END", new_name="Top Gate")
    got = cams(); assert "ORCHARD END" not in got and camera_rtc.source(got["Top Gate"]).endswith("0.3:554/sub")
    assert [c.name for c in guard._pick(list(got.values()), ["ORCHARD END", "WEST SHED", "PORCH LIGHT"])] == ["Porchlight", "Workshop", "Top Gate"]
    assert not cameras.same(got["Orchard Camera"], "ORCHARD END")


def test_a_private_camera_stays_out_of_frigate_after_it_is_renamed(cams):
    store.put("camera_direct_streams", store.get("camera_direct_streams") + "\nAttic = rtsp://u:p@10.0.0.9/sub")
    store.put("frigate_exclude", "Loft Camera"); assert "attic" not in frigate.managed()["names"]
    store.put("frigate_exclude", ""); assert "attic" in frigate.managed()["names"]


def test_a_new_address_keeps_the_password_port_and_path(cams):
    camera_links.change("porch light", new_host="10.0.0.77")
    assert store.get("camera_direct_streams").splitlines()[0] == "PORCH LIGHT = rtsp://u:p%40:w@10.0.0.77:554/sub"
    assert store.get("camera_main_streams") == "PORCH LIGHT = rtsp://u:p%40:w@10.0.0.77:554/main" and "10.0.0.2:554" in store.get("camera_direct_streams")


@pytest.mark.parametrize("name,change", [("nope", {"new_host": "10.0.0.4"}), ("PORCH LIGHT", {"new_host": "u:p@10.0.0.4"}), ("PORCH LIGHT", {"new_host": "10.0.0.4/x"}),
                                         ("PORCH LIGHT", {"new_name": "a = b"}), ("PORCH LIGHT", {"new_name": "West Shed"})])
def test_a_bad_change_changes_nothing(cams, name, change):
    before = store.get("camera_direct_streams")
    with pytest.raises(ValueError): camera_links.change(name, **change)
    assert store.get("camera_direct_streams") == before


def test_the_page_never_gets_a_password(cams, monkeypatch):
    def run(args, **kw):
        bad = "0.2" in str(args)
        return type("R", (), {"stdout": b"" if bad else b"x" * 900, "stderr": b"rtsp://u:p@10.0.0.2:554/sub: Server returned 401 Unauthorized"})()
    monkeypatch.setattr(camera_links.subprocess, "run", run)
    links = camera_links.links(); assert "p%40" not in str(links) and "u:" not in str(links)
    assert links[0] == {"name": "PORCH LIGHT", "hosts": ["10.0.0.1"], "uses": ["Live picture", "Enlarged picture"], "camera": "Porchlight"}
    assert camera_links.check() == {"PORCH LIGHT": "", "WEST SHED": "It refused the user name or password.", "ORCHARD END": ""}
    from fastapi.testclient import TestClient
    from ghost_server.app import app
    assert TestClient(app).get("/admin/api/camera-links").status_code == 401


def test_a_dead_direct_link_goes_straight_to_the_backup_picture(cams):
    offer = "v=0\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\na=recvonly\r\n"
    store.put("camera_go2rtc_url", "http://127.0.0.1:1984"); door = cams()["Porchlight"]

    def client(code): return lambda **kw: httpx.AsyncClient(transport=httpx.MockTransport(
        lambda r: httpx.Response(200 if r.method == "GET" else code, text="v=0")), **{k: v for k, v in kw.items() if k == "timeout"})
    assert camera_rtc.options([door])[0]["enabled"]
    with pytest.raises(camera_rtc.CameraRTCError): asyncio.run(camera_rtc.answer(door, offer, client_factory=client(500)))
    assert not camera_rtc.options([door])[0]["enabled"] and camera_rtc.options([cams()["ORCHARD END"]])[0]["enabled"]
    camera_links.change("PORCH LIGHT", new_host="10.0.0.50"); assert camera_rtc.options([cams()["Porchlight"]])[0]["enabled"]
    assert asyncio.run(camera_rtc.answer(cams()["Porchlight"], offer, client_factory=client(200))) == "v=0"


def test_a_link_saved_by_entity_belongs_to_that_camera_alone(cams):
    store.put("camera_direct_streams", "camera.orchard_fluent = rtsp://u:p@10.0.0.5/ch1"); store.put("camera_main_streams", "")
    got = cams(); assert camera_rtc.source(got["Top Gate"]).endswith("/ch1") and not camera_rtc.source(got["Orchard Camera"])
    assert set(got) == {n for _, n in HA} and camera_links.links()[0]["camera"] == "Top Gate"
    assert cameras.same(got["Top Gate"], "camera.orchard_fluent") and not cameras.same(got["Orchard Camera"], "camera.orchard_fluent")
    camera_links.change("camera.orchard_fluent", new_host="10.0.0.6"); assert camera_rtc.source(cams()["Top Gate"]) == "rtsp://u:p@10.0.0.6/ch1"


def test_a_name_it_had_before_still_finds_it(cams, monkeypatch):
    cams(); monkeypatch.setattr(cameras, "ha_cameras", lambda: [cameras.Cam("camera.orchard_fluent", "Fruit Trees", "ha")])
    now = cams()["Fruit Trees"]; assert cameras.same(now, "Top Gate") and guard._pick([now], ["TOP GATE"]) == [now]


@pytest.mark.parametrize("said,words", [("Connection refused", "RTSP"), ("Server returned 404 Not Found", "channel"), ("No route to host", "Nothing answers"), ("Error -5", "sent no picture"), ("[rtsp @ 0x5574013a] 127.0.0.1:40123 method failed: 404 Not Found", "channel")])
def test_it_says_why_without_saying_the_link(cams, monkeypatch, said, words):
    monkeypatch.setattr(camera_links.subprocess, "run", lambda *a, **k: type("R", (), {"stdout": b"", "stderr": f"rtsp://u:pw@10.0.0.401/x: {said}".encode()})())
    why = camera_links.probe("rtsp://u:pw@10.0.0.401/x"); assert words in why and "pw" not in why and "10.0" not in why


def _event(camera, now):
    return {"type": "update", "after": {"id": "1.0-abc", "camera": camera, "label": "person", "box": [0, 0, 50, 90], "start_time": now}}


def test_what_frigate_sees_on_a_renamed_camera_reaches_guard(cams, monkeypatch):
    store.put(frigate.MAP, {"west_shed": "WEST SHED", "gone": "Old one"})       # sent to Frigate before the rename
    assert frigate.camera_names() == {"west_shed": "Workshop", "gone": "Old one"}
    heard = []; monkeypatch.setattr(frigate, "_handlers", [lambda ev, cam: heard.append(cam)])
    frigate.handle({"topic": "events", "payload": _event("west_shed", 1.0)})
    assert heard == ["Workshop"]
    monkeypatch.setattr(guard, "_status", {**guard._status, "on": True, "cameras": ["Workshop"]}); monkeypatch.setattr(guard, "_fg", {})
    guard.on_frigate(_event("west_shed", 1.0), heard[0], now=1.0, background=False)
    assert "1.0-abc" in guard._fg


def test_names_hold_when_home_assistant_is_away(cams, monkeypatch):
    store.put(frigate.MAP, {"west_shed": "WEST SHED"}); assert frigate.camera_names() == {"west_shed": "Workshop"}
    frigate._now["at"] = 0; monkeypatch.setattr(cameras, "all_cameras", lambda: [])
    assert frigate.camera_names() == {"west_shed": "Workshop"}


def test_parcel_cameras_picked_by_an_old_name_still_count(cams):
    from ghost_server import homewatch
    store.put(frigate.MAP, {"west_shed": "WEST SHED", "porch": "PORCH LIGHT"}); store.put("parcel_cameras", "west shed")
    assert homewatch.parcel_cameras() == ["Workshop"]


def test_the_door_watch_says_the_new_name(cams, monkeypatch):
    from types import SimpleNamespace
    from ghost_server import door, watcher
    old = cameras.Cam("camera.porch_light_fluent", "PORCH LIGHT", "ha")
    w = SimpleNamespace(id="door:x", cam=old, door=True); monkeypatch.setattr(watcher, "WATCHES", {"door:x": w})
    store.put("door_cameras", "PORCH LIGHT"); store.put("door_watch", True)
    assert door.sync_watch() == ["Porchlight"] and w.cam.name == "Porchlight"


def test_a_new_hub_password_goes_in_every_link_there_and_nowhere_else(cams, monkeypatch):
    tried = []; monkeypatch.setattr(camera_links, "probe", lambda url, timeout=15: tried.append(url) or "")
    store.put("camera_direct_streams", "A = rtsp://admin:old@10.0.0.1:554/ch1\n# note\nB = rtsp://admin:old@10.0.0.1/ch2\nC = rtsp://admin:old@10.0.0.2/ch1\nD = http://10.0.0.1/flv?user=admin&password=old&x=1")
    store.put("camera_main_streams", "A = rtsp://admin:old@10.0.0.1:554/main")
    assert camera_links.new_login("10.0.0.1", "n@w/p:%?#") == 4 and len(tried) == 1
    safe = "n%40w%2Fp%3A%25%3F%23"
    assert store.get("camera_direct_streams").splitlines() == [f"A = rtsp://admin:{safe}@10.0.0.1:554/ch1", "# note", f"B = rtsp://admin:{safe}@10.0.0.1/ch2",
                                                               "C = rtsp://admin:old@10.0.0.2/ch1", f"D = http://10.0.0.1/flv?user=admin&password={safe}&x=1"]
    assert store.get("camera_main_streams") == f"A = rtsp://admin:{safe}@10.0.0.1:554/main"
    camera_links.new_login("10.0.0.2", "x", "viewer"); assert "C = rtsp://viewer:x@10.0.0.2/ch1" in store.get("camera_direct_streams")


def test_a_refused_password_is_tried_once_and_not_saved(cams, monkeypatch):
    tried = []; monkeypatch.setattr(camera_links, "probe", lambda url, timeout=15: tried.append(url) or camera_links.REFUSED)
    before = store.get("camera_direct_streams")
    with pytest.raises(ValueError, match="nothing was changed") as bad: camera_links.new_login("10.0.0.1", "wrongone")
    assert "“u”" in str(bad.value) and len(tried) == 1 and "wrongone" not in str(bad.value) and store.get("camera_direct_streams") == before
    for host, pw in (("10.0.0.1", ""), ("10.0.0.1", "a\nb"), ("10.9.9.9", "x"), ("", "x")):
        with pytest.raises(ValueError): camera_links.new_login(host, pw)
    assert len(tried) == 1
