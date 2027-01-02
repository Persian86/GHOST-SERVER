"""The Ghost PC app: who may use it, and what the helper on the PC will and won't do."""
import importlib.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ghost_server import away, config, health, pc, store

HELPER = Path(__file__).parent.parent / "tools_build" / "pc_helper.py"
CF = {"Cf-Connecting-Ip": "203.0.113.9"}
DOCKER = r'''#!/usr/bin/env python3
import json, sys
a = sys.argv[1:]
open(__file__ + ".calls", "a").write(json.dumps(a) + "\n")
rows = [("ghost-server", "running", "Up 2 hours (healthy)"), ("frigate", "exited", "Exited (1) 3 minutes ago"), ("whisper", "running", "Up 2 hours")]
if a[:2] == ["ps", "-a"]:
    print("\n".join(n for n, *_ in rows) if a[-1] == "{{.Names}}" else
          "\n".join(json.dumps({"Names": n, "State": s, "Status": t, "Image": n + ":latest"}) for n, s, t in rows))
elif a[0] == "stats":
    print(json.dumps({"Name": "whisper", "CPUPerc": "50.00%", "MemUsage": "1.5GiB / 31GiB"}))
elif a[0] == "logs":
    print("ready"); print("GET /x?key=gk_abcdefghijklmnopqrstuvwxyz rtsp://admin:hunter2@192.0.2.1/live password=swordfish", file=sys.stderr)
'''


def load_helper():
    spec = importlib.util.spec_from_file_location("pc_helper", HELPER)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


@pytest.fixture
def env(tmp_path, monkeypatch):
    store.init(tmp_path / "a.db")
    store.put("approve_new_devices", False)
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    app_phone = store.redeem_pair_code(store.new_pair_code(), "Alex PC app", "manager")
    ghost_phone = store.redeem_pair_code(store.new_pair_code(), "Alex Mobile", "phone")
    store.put(away.URL, "https://ghostai.jp.net")
    store.put(away.DEVICES, "Alex Mobile")
    from ghost_server import app as appmod
    return TestClient(appmod.app), app_phone, ghost_phone


@pytest.fixture
def helper(env, tmp_path):
    """The real helper on a real socket, with a stand-in for Docker."""
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    for name, text in (("docker", DOCKER), ("systemctl", "#!/bin/sh\necho \"$@\" >> \"$0.calls\"\n[ \"$1\" = cat ] && echo unit\nexit 0\n"), ("nvidia-smi", "#!/bin/sh\necho '0, NVIDIA GeForce RTX 3060, 37, 9216, 12288, 61, 112.5, 170, [N/A]'\n")):
        (bin_ / name).write_text(text)
        (bin_ / name).chmod(0o755)
    p = subprocess.Popen([sys.executable, str(HELPER), "serve"], env={**os.environ, "PATH": f"{bin_}:{os.environ['PATH']}", "GHOST_PC_SOCK": str(tmp_path / "pc.sock")})
    for _ in range(100):
        if (tmp_path / "pc.sock").exists():
            break
        time.sleep(.05)
    yield lambda name: (bin_ / f"{name}.calls").read_text() if (bin_ / f"{name}.calls").exists() else ""
    p.kill()
    p.wait()


def key(k, **more): return {"Authorization": f"Bearer {k}", **more}


def test_only_a_ticked_phone_with_the_app_gets_in(env, helper):
    c, (did, k), (gid, gk) = env
    assert c.get("/api/v1/pc").status_code == 401
    assert c.get("/api/v1/pc", headers=key(k)).status_code == 403
    pc.allow(did, True)
    assert c.get("/api/v1/pc", headers=key(k)).status_code == 200
    with pytest.raises(ValueError):
        pc.allow(gid, True)                     # an ordinary Ghost phone can't be ticked
    store.put(pc.PHONES, [did, gid])
    for path in ("/api/v1/pc", "/api/v1/pc/logs?name=whisper", "/api/v1/pc/activity"):
        assert c.get(path, headers=key(gk)).status_code == 403
    assert c.post("/api/v1/pc/do", headers=key(gk), json={"do": "reboot"}).status_code == 403
    pc.allow(did, False)
    assert c.post("/api/v1/pc/do", headers=key(k), json={"do": "reboot"}).status_code == 403
    assert "reboot" not in helper("systemctl")
    assert c.get("/admin/api/pc").status_code == 401


def test_away_is_its_own_tick_and_leaves_other_phones_alone(env, helper):
    c, (did, k), _ = env
    pc.allow(did, True)
    assert c.get("/api/v1/pc", headers=key(k, **CF)).status_code == 403
    pc.allow(did, True, True)
    got = c.get("/api/v1/pc", headers=key(k, **CF))
    assert got.status_code == 200 and got.json()["away"] is True
    assert away.allowed_names() == ["alex mobile", "alex pc app"]
    pc.allow(did, False)
    assert away.allowed_names() == ["alex mobile"]
    store.x("UPDATE devices SET name='Alex Mobile' WHERE id=?", (did,))
    pc.allow(did, True); pc.allow(did, False)
    assert away.allowed_names() == ["alex mobile"]       # the Ghost app on the same phone still works away


def test_the_readings(env, helper):
    c, (did, k), _ = env
    pc.allow(did, True)
    (config.DATA_DIR / "last_backup").write_text("1000\n")
    c.get("/api/v1/pc", headers=key(k))
    time.sleep(6)
    j = c.get("/api/v1/pc", headers=key(k)).json()
    assert 0 <= j["cpu"] <= 100 and j["memory"]["total"] > j["memory"]["used"] > 0 and j["uptime"] > 0 and j["history"]
    g = j["gpus"][0]
    assert (g["name"], g["use"], g["temp"], g["fan"], g["mem_total"]) == ("RTX 3060", 37, 61, None, 12288 * 1048576)
    assert [x["name"] for x in j["containers"]] == ["frigate", "ghost-server", "whisper"] and not j["containers"][0]["ok"]
    assert j["containers"][2]["mem"] == int(1.5 * 1024 ** 3) and j["containers"][1]["keep_on"]
    assert j["last_backup"] == 1000 and j["update"]["ready"] is False


def test_logs_are_masked_and_only_for_real_containers(env, helper):
    c, (did, k), _ = env
    pc.allow(did, True)
    text = c.get("/api/v1/pc/logs", params={"name": "whisper"}, headers=key(k)).json()["text"]
    assert "ready" in text and not any(s in text for s in ("gk_abc", "hunter2", "swordfish"))
    for bad in ("nope", "--follow", "whisper; reboot", "../x", "whisper\n"):
        assert c.get("/api/v1/pc/logs", params={"name": bad}, headers=key(k)).status_code == 400


def test_controls(env, helper):
    c, (did, k), _ = env
    pc.allow(did, True)
    do = lambda **b: c.post("/api/v1/pc/do", headers=key(k), json=b)
    assert do(do="start", target="frigate").json()["message"] == "frigate started."
    assert '["start", "frigate"]' in helper("docker")
    assert do(do="stop", target="whisper").json()["message"] == "whisper stopped."
    assert do(do="stop", target="ghost-server").status_code == 409       # that would lock the app out
    assert do(do="restart", target="ghost-server").status_code == 200
    assert do(do="rm", target="whisper").status_code == 400 and do(do="restart", target="-f").status_code == 409
    assert do(do="update").status_code == 409
    (config.DATA_DIR / "update_status.json").write_text('{"state":"idle","message":""}')
    assert do(do="update").status_code == 200 and (config.DATA_DIR / "update_request").exists()
    assert do(do="backup").status_code == 200 and do(do="reboot").status_code == 200
    time.sleep(2)
    assert '["restart", "ghost-server"]' in helper("docker") and '["stop", "ghost-server"]' not in helper("docker")
    calls = helper("systemctl").splitlines()
    assert "start --no-block ghost-backup.service" in calls and "reboot" in calls and "poweroff" not in calls
    said = [i["what"] for i in c.get("/api/v1/pc/activity", headers=key(k)).json()["items"]]
    assert "Alex PC app restarted the AI PC" in said and "Alex PC app stopped whisper" in said


def test_without_the_helper_it_says_what_to_run(env):
    c, (did, k), _ = env
    pc.allow(did, True)
    r = c.get("/api/v1/pc", headers=key(k))
    assert r.status_code == 503 and "pc_helper.py install" in r.json()["detail"]


def test_a_closed_app_is_not_an_offline_device(env):
    _, (did, _), _ = env
    store.x("UPDATE devices SET last_seen=1000 WHERE id=?", (did,))
    assert "Alex PC app" not in json.dumps(health.check_devices(time.time(), set()))


def test_parsing():
    h = load_helper()
    assert h.size("512MiB") == 512 << 20 and h.size("1.2kB") == 1200 and h.size("0B") == 0 and h.size("--") == 0
    d = h.disks("/dev/nvme0n1p3 / ext4 rw 0 0\n/dev/nvme0n1p3 /again ext4 rw 0 0\n/dev/nvme0n1p1 /boot/efi vfat rw 0 0\nnas:/x /mnt nfs rw 0 0\n/dev/loop3 /snap/x squashfs ro 0 0\n")
    assert [x["path"] for x in d] == ["/"] and d[0]["used"] > 0
    assert h.parse_gpus("[Insufficient Permissions]") == []
    assert h.parse_processes("1 200.0 1000 python3 \n2 0.0 1 ps\n", 4) == [{"pid": 1, "cpu": 50.0, "mem": 1024000, "name": "python3"}]


def test_waking_it_over_the_network(env, helper, monkeypatch):
    h = load_helper()
    assert h.parse_wol("\tSupports Wake-on: pumbg\n\tWake-on: d\n") == (True, False)
    assert h.parse_wol("\tSupports Wake-on: pumbg\n\tWake-on: g\n") == (True, True)
    assert h.parse_wol("\tSupports Wake-on: d\n") == (False, False) and h.parse_wol("") == (False, False)
    routes = "Iface Destination Gateway Flags RefCnt Use Metric Mask\ndocker0 000011AC 0 1 0 0 0 0000FFFF\nenp5s0 00000000 0150A8C0 3 0 0 100 00000000\n"
    assert h.main_card(routes) == "enp5s0" and h.main_card("") == ""
    monkeypatch.setattr(h, "main_card", lambda: "enp5s0")
    monkeypatch.setattr(h, "read", lambda p: "AA:BB:CC:00:11:22\n")
    monkeypatch.setattr(h.os.path, "exists", lambda p: p.endswith("/device"))
    monkeypatch.setattr(h.shutil, "which", lambda n: "/sbin/ethtool")
    card = {"wol": "d"}
    def run(args, timeout=15):
        if args[:2] == ["ethtool", "-s"]: card["wol"] = args[4]
        if args[0] == "ip": return json.dumps([{"addr_info": [{"scope": "global", "local": "192.0.2.10", "prefixlen": 24}]}])
        return f"\tSupports Wake-on: pumbg\n\tWake-on: {card['wol']}\n"
    monkeypatch.setattr(h, "run", run)
    assert h.wake_ready()["on"] is False                       # looking never changes anything
    assert h.wake_ready(True) == {"mac": "aa:bb:cc:00:11:22", "broadcast": "192.0.2.255", "on": True, "why": ""}
    c, (did, k), _ = env
    pc.allow(did, True)
    assert set(c.get("/api/v1/pc", headers=key(k)).json()["wake"]) == {"mac", "broadcast", "on", "why"}
