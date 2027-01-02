#!/usr/bin/env python3
"""The AI PC's side of the Ghost PC app (docs/PC_APP.md).

    sudo python3 tools_build/pc_helper.py install     set it up once (a systemd service)
    sudo python3 tools_build/pc_helper.py remove      take it off again
    sudo python3 tools_build/pc_helper.py status      what the app would see right now

Ghost Server runs in Docker as an ordinary user: it can't see the graphics cards or the other containers,
and can't restart anything. This small service runs on the PC itself and answers Ghost Server over a
socket file in Ghost's data folder (/opt/ghost/ghost-server/pc.sock). Nothing listens on the network.

It runs as root, so it only knows a fixed list of things to do. A container's name is used only if Docker
itself lists it, and nothing it's sent is ever passed to a shell.
"""
from __future__ import annotations

import collections
import ipaddress
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

GHOST_DIR = Path(os.environ.get("GHOST_DIR", "/opt/ghost"))
SOCK = Path(os.environ.get("GHOST_PC_SOCK", str(GHOST_DIR / "ghost-server" / "pc.sock")))
CALLERS = {0, 1000, os.getuid()}         # root, and the "ghost" user Ghost Server runs as in its container
KEEP_ON = {"ghost-server", "cloudflared"}  # the app reaches the PC through these: restart, never stop
HISTORY = 120                            # samples kept for the charts
SAMPLE = 30                              # s between them: an hour in all
WATCHED_FOR = 45                         # s after the last look that the slow readings keep being taken
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z")
VERSION = 1


def run(args: list[str], timeout: float = 15) -> str:
    """A command's output, or "" if it isn't there or fails."""
    try:
        r = subprocess.run(args, capture_output=True, text=True, timeout=timeout, errors="replace", stdin=subprocess.DEVNULL)
        return r.stdout if r.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def num(s) -> float | None:
    try:
        return float(str(s).strip().rstrip("%"))
    except ValueError:
        return None                       # nvidia-smi says [N/A] for what a card doesn't report


def read(path) -> str:
    try:
        return Path(path).read_text(errors="replace")
    except OSError:
        return ""


# ── readings ─────────────────────────────────────────────────────────────────
def cpu_times() -> dict[str, tuple[int, int]]:
    """{cpu: (busy, total)} since the PC started."""
    out = {}
    for line in read("/proc/stat").splitlines():
        if not line.startswith("cpu"):
            break
        name, *v = line.split()
        v = [int(x) for x in v[:8]]
        out[name] = (sum(v) - v[3] - v[4], sum(v))
    return out


def cpu_use(a: dict, b: dict) -> dict[str, float]:
    return {k: round(100 * (b[k][0] - a[k][0]) / max(1, b[k][1] - a[k][1]), 1) for k in b if k in a}


def net_bytes() -> tuple[int, int]:
    """Received and sent by the real network cards (not Docker's)."""
    down = up = 0
    for line in read("/proc/net/dev").splitlines()[2:]:
        name, _, rest = line.partition(":")
        name, v = name.strip(), rest.split()
        if os.path.exists(f"/sys/class/net/{name}/device") and len(v) > 8:
            down, up = down + int(v[0]), up + int(v[8])
    return down, up


def memory() -> dict:
    m = {k: int(v.split()[0]) * 1024 for k, _, v in (l.partition(":") for l in read("/proc/meminfo").splitlines()) if v.split()}
    total = m.get("MemTotal", 0)
    return {"total": total, "used": total - m.get("MemAvailable", 0),
            "swap_total": m.get("SwapTotal", 0), "swap_used": m.get("SwapTotal", 0) - m.get("SwapFree", 0)}


def cpu_temp(root="/sys/class/hwmon") -> float | None:
    best = None
    for d in sorted(Path(root).glob("hwmon*")):
        if read(d / "name").strip() in ("coretemp", "k10temp", "zenpower", "cpu_thermal"):
            for f in d.glob("temp*_input"):
                v = num(read(f))
                if v is not None and 0 < v / 1000 < 130:
                    best = max(best or 0, v / 1000)
    return best


GPU_FIELDS = ("index", "name", "utilization.gpu", "memory.used", "memory.total", "temperature.gpu", "power.draw", "power.limit", "fan.speed")


def parse_gpus(text: str) -> list[dict]:
    out = []
    for line in text.splitlines():
        v = [x.strip() for x in line.split(",")]
        if len(v) != len(GPU_FIELDS):
            continue
        used, total = num(v[3]), num(v[4])
        out.append({"index": int(num(v[0]) or 0), "name": v[1].replace("NVIDIA ", "").replace("GeForce ", ""), "use": num(v[2]),
                    "mem_used": used and int(used * 1048576), "mem_total": total and int(total * 1048576),
                    "temp": num(v[5]), "watts": num(v[6]), "watts_max": num(v[7]), "fan": num(v[8])})
    return out


def gpus() -> list[dict]:
    return parse_gpus(run(["nvidia-smi", "--query-gpu=" + ",".join(GPU_FIELDS), "--format=csv,noheader,nounits"], 8))


REAL_FS = {"ext4", "ext3", "ext2", "btrfs", "xfs", "zfs", "f2fs", "ntfs", "ntfs3", "fuseblk", "exfat", "vfat"}


def disks(mounts: str | None = None) -> list[dict]:
    """Each local drive once. Network shares are left out: one that's gone away would hang the reading."""
    out, seen = [], set()
    for line in (read("/proc/mounts") if mounts is None else mounts).splitlines():
        dev, where, fs, *_ = line.split()
        where = re.sub(r"\\(\d{3})", lambda m: chr(int(m[1], 8)), where)
        if fs not in REAL_FS or dev in seen or dev.startswith("/dev/loop") or where.startswith(("/boot", "/recovery", "/snap", "/var/lib/docker", "/etc/")):
            continue
        try:
            u = shutil.disk_usage(where)
        except OSError:
            continue
        seen.add(dev)
        out.append({"name": "System" if where == "/" else os.path.basename(where.rstrip("/")) or where, "path": where,
                    "total": u.total, "used": u.total - u.free, "free": u.free})
    return sorted(out, key=lambda d: d["path"] != "/")


def size(s: str) -> int:
    """"1.5GiB" → bytes, as `docker stats` writes them."""
    m = re.match(r"([\d.]+)\s*([kKMGT]?)(i?)B", s.strip())
    return int(float(m[1]) * (1024 if m[3] else 1000) ** " KMGT".index(m[2].upper() or " ")) if m else 0


def parse_containers(ps: str, stats: str, cores: int) -> list[dict]:
    use = {}
    for line in stats.splitlines():
        try:
            j = json.loads(line)
            use[j["Name"]] = (round((num(j.get("CPUPerc")) or 0) / max(1, cores), 1), size(j.get("MemUsage", "").split("/")[0]))
        except (ValueError, KeyError):
            continue
    out = []
    for line in ps.splitlines():
        try:
            j = json.loads(line)
            name, state, status = j["Names"].split(",")[0], j.get("State", ""), j.get("Status", "")
        except (ValueError, KeyError):
            continue
        cpu, mem = use.get(name, (None, None))
        out.append({"name": name, "image": j.get("Image", ""), "state": state, "status": status, "cpu": cpu, "mem": mem,
                    "ok": state == "running" and "unhealthy" not in status, "keep_on": name in KEEP_ON})
    return sorted(out, key=lambda c: (c["ok"], c["name"]))


def containers(with_stats: bool = True) -> list[dict]:
    ps = run(["docker", "ps", "-a", "--no-trunc", "--format", "{{json .}}"])
    return parse_containers(ps, run(["docker", "stats", "--no-stream", "--format", "{{json .}}"], 20) if with_stats and ps else "", os.cpu_count() or 1)


def parse_processes(text: str, cores: int) -> list[dict]:
    out = []
    for line in text.splitlines():
        v = line.split(None, 3)
        if len(v) == 4 and v[3] not in ("top", "ps"):
            out.append({"pid": int(v[0]), "cpu": round((num(v[1]) or 0) / max(1, cores), 1), "mem": int(num(v[2]) or 0) * 1024, "name": v[3].strip()})
    return sorted(out, key=lambda p: -p["mem"])[:8]


def processes() -> list[dict]:
    # the name only, never the arguments: those can hold passwords
    return parse_processes(run(["ps", "-eo", "pid=,pcpu=,rss=,comm=", "--sort=-rss"]), os.cpu_count() or 1)


def encrypted() -> bool:
    """A drive that asks for its password at start-up: after a restart the PC waits there for someone."""
    src = run(["findmnt", "-nvo", "SOURCE", "/"]).strip()
    return "crypt" in run(["lsblk", "-nso", "TYPE", src]).split() if src.startswith("/dev/") else False


def about() -> dict:
    os_name = re.search(r'^PRETTY_NAME="?([^"\n]+)', read("/etc/os-release"), re.M)
    cpu = re.search(r"^model name\s*:\s*(.+)$", read("/proc/cpuinfo"), re.M)
    return {"host": socket.gethostname(), "os": os_name[1] if os_name else "Linux", "kernel": os.uname().release,
            "cpu": re.sub(r"\s+", " ", cpu[1]).strip() if cpu else "", "cores": os.cpu_count() or 1, "encrypted": encrypted()}


# ── turning it on over the network (Wake-on-LAN) ─────────────────────────────
def parse_wol(text: str) -> tuple[bool, bool]:
    """(the card can, it's switched on), from `ethtool <card>`. "g" is the magic packet."""
    can = re.search(r"Supports Wake-on:\s*(\S+)", text)
    on = re.search(r"^\s*Wake-on:\s*(\S+)", text, re.M)
    return bool(can and "g" in can[1]), bool(on and "g" in on[1])


def main_card(routes: str | None = None) -> str:
    """The network card the PC reaches the house with."""
    for line in (read("/proc/net/route") if routes is None else routes).splitlines()[1:]:
        v = line.split()
        if len(v) > 7 and v[1] == "00000000" and v[7] == "00000000":
            return v[0]
    return ""


def broadcast(card: str) -> str:
    try:
        for a in json.loads(run(["ip", "-j", "-4", "addr", "show", "dev", card]))[0]["addr_info"]:
            if a.get("scope") == "global":
                return str(ipaddress.ip_interface(f"{a['local']}/{a['prefixlen']}").network.broadcast_address)
    except (ValueError, KeyError, IndexError):
        pass
    return ""


def wake_ready(switch_on: bool = False) -> dict:
    """What a phone needs to wake this PC, and whether it would work. [switch_on] asks the card to listen for it
    while the PC is off; the card forgets that, so it's asked at every start and before every shutdown."""
    card = main_card()
    mac = read(f"/sys/class/net/{card}/address").strip().lower() if card else ""
    if not re.fullmatch(r"([0-9a-f]{2}:){5}[0-9a-f]{2}", mac) or not os.path.exists(f"/sys/class/net/{card}/device"):
        return {"mac": "", "broadcast": "", "on": False, "why": "The PC's network card wasn't found."}
    out = {"mac": mac, "broadcast": broadcast(card), "on": False, "why": ""}
    if os.path.exists(f"/sys/class/net/{card}/wireless"):
        return {**out, "why": "The PC is on Wi-Fi. Waking it needs its network cable."}
    if not shutil.which("ethtool"):
        return {**out, "why": "On the AI PC run: sudo apt install ethtool"}
    can, on = parse_wol(run(["ethtool", card]))
    if can and not on and switch_on:
        run(["ethtool", "-s", card, "wol", "g"])
        can, on = parse_wol(run(["ethtool", card]))
    return {**out, "on": on, "why": "" if on else "The network card didn't turn Wake-on-LAN on." if can else
            "The network card doesn't offer Wake-on-LAN. It may be switched off in the PC's BIOS."}


def unit_there(unit: str) -> bool:
    return bool(run(["systemctl", "cat", unit]))


class Readings:
    """Keeps the numbers fresh in the background, so a look at the app is answered straight away.
    The slow ones (Docker, processes) are only taken while someone's looking."""

    def __init__(self) -> None:
        self.now: dict = {}
        self.slow: dict = {"containers": [], "processes": []}
        self.slow_at = 0.0
        self.history: collections.deque = collections.deque(maxlen=HISTORY)
        self.looked = 0.0
        self.about = about()
        self.wol = wake_ready()
        self.wake = threading.Event()
        self.lock = threading.Lock()

    def sample(self, gap: float) -> None:
        c0, n0, t0 = cpu_times(), net_bytes(), time.monotonic()
        time.sleep(gap)
        c1, n1, t1 = cpu_times(), net_bytes(), time.monotonic()
        use = cpu_use(c0, c1)
        cards = gpus()
        self.now = {"at": time.time(), "cpu": use.pop("cpu", 0.0), "cores": list(use.values()), "cpu_temp": cpu_temp(),
                    "load": [round(x, 2) for x in os.getloadavg()], "memory": memory(), "gpus": cards, "disks": disks(),
                    "net": {"down": int((n1[0] - n0[0]) / (t1 - t0)), "up": int((n1[1] - n0[1]) / (t1 - t0))},
                    "uptime": float((read("/proc/uptime").split() or ["0"])[0])}
        last = self.history[-1]["at"] if self.history else 0
        if self.now["at"] - last >= SAMPLE - 2:
            m = self.now["memory"]
            self.history.append({"at": int(self.now["at"]), "cpu": self.now["cpu"], "mem": round(100 * m["used"] / max(1, m["total"]), 1),
                                 "gpu": [g["use"] for g in cards], "temp": self.now["cpu_temp"],
                                 "down": self.now["net"]["down"], "up": self.now["net"]["up"]})

    def refresh_slow(self) -> None:
        with self.lock:
            self.slow = {"containers": containers(), "processes": processes()}
            self.slow_at = time.time()

    def watched(self) -> bool:
        return time.time() - self.looked < WATCHED_FOR

    def loop(self) -> None:
        while True:
            try:
                self.sample(1.0)
            except Exception as e:  # noqa: BLE001 — one odd reading mustn't stop the rest
                print(f"reading: {type(e).__name__}: {e}", flush=True)
            self.wake.wait(2 if self.watched() else SAMPLE - 1)
            self.wake.clear()

    def slow_loop(self) -> None:
        while True:
            if self.watched():
                try:
                    self.refresh_slow()
                except Exception as e:  # noqa: BLE001
                    print(f"docker: {type(e).__name__}: {e}", flush=True)
            time.sleep(4)

    def status(self) -> dict:
        idle = not self.watched()
        self.looked = time.time()
        if idle:
            self.wake.set()
        if time.time() - self.slow_at > 30:      # first look in a while: the list now, its numbers a moment later
            self.slow = {**self.slow, "containers": containers(False)}
        if not self.now:
            self.sample(0.2)
        return {"ok": True, "version": VERSION, "about": self.about, "wake": self.wol, **self.now, **self.slow, "history": list(self.history),
                "can": {"backup": unit_there("ghost-backup.service")},
                "backing_up": run(["systemctl", "show", "-p", "ActiveState", "--value", "ghost-backup.service"]).strip() == "activating"}


# ── things it can do ─────────────────────────────────────────────────────────
SECRET = re.compile(r"(?i)((?:[?&](?:key|k|token)=)|(?:bearer\s+)|(?:\b(?:api[_-]?key|token|password|passwd|secret|authorization)\b[\"']?\s*[:=]\s*[\"']?))[^\s\"'&,;]+")
URL_LOGIN = re.compile(r"(\b[a-z][a-z0-9+.-]*://)[^/\s:@]+:[^/\s@]+@", re.I)
KEYS = re.compile(r"\b(?:sk-[A-Za-z0-9_-]{12,}|AIza[A-Za-z0-9_-]{20,}|gk_[A-Za-z0-9_-]{20,}|eyJ[A-Za-z0-9_-]{20,}[A-Za-z0-9_.-]*)")
ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def clean_log(text: str) -> str:
    """Logs go to the phone with keys and passwords masked."""
    text = ANSI.sub("", text).replace("\r", "")
    return KEYS.sub("•••", SECRET.sub(r"\1•••", URL_LOGIN.sub(r"\1•••@", text)))


def known(name) -> str:
    """The container's name, only if Docker has one called exactly that."""
    name = str(name or "")
    if not NAME.match(name) or name not in run(["docker", "ps", "-a", "--format", "{{.Names}}"]).split():
        raise ValueError("There's no container with that name.")
    return name


def logs(name, lines=200) -> dict:
    name = known(name)
    try:
        n = max(10, min(500, int(lines)))
        r = subprocess.run(["docker", "logs", "--tail", str(n), "--timestamps", name], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           text=True, errors="replace", timeout=15, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as e:
        raise ValueError(f"Docker didn't answer ({type(e).__name__}).") from None
    return {"ok": True, "name": name, "text": clean_log(r.stdout)[-60_000:]}


def later(args: list[str], wait: float = 1.5) -> None:
    """Give the answer time to reach the phone first: these take Ghost Server or the PC down."""
    def go():
        time.sleep(wait)
        subprocess.run(args, stdin=subprocess.DEVNULL, check=False)
    threading.Thread(target=go, daemon=False).start()


def act(do: str, target="") -> dict:
    if do in ("start", "stop", "restart"):
        name = known(target)
        if do == "stop" and name in KEEP_ON:
            raise ValueError(f"{name} is how this app reaches the PC, so it can be restarted but not stopped.")
        if name in KEEP_ON:
            later(["docker", do, name])
            return {"ok": True, "message": f"Restarting {name}. The app reconnects in a moment."}
        try:
            r = subprocess.run(["docker", do, name], capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError) as e:
            raise ValueError(f"Docker didn't finish ({type(e).__name__}).") from None
        if r.returncode:
            raise ValueError(clean_log(r.stderr).strip()[-300:] or "Docker couldn't do that.")
        return {"ok": True, "message": f"{name} {'stopped' if do == 'stop' else do + 'ed'}."}
    if do == "backup":
        if not unit_there("ghost-backup.service"):
            raise ValueError("Backups aren't switched on. On the AI PC run: sudo bash /opt/ghost/src/tools_build/backup.sh install")
        subprocess.run(["systemctl", "start", "--no-block", "ghost-backup.service"], check=False, stdin=subprocess.DEVNULL)
        return {"ok": True, "message": "Backup started."}
    if do == "reboot":
        later(["systemctl", "reboot"])
        return {"ok": True, "message": "Restarting the PC."}
    if do == "shutdown":
        wake_ready(True)
        later(["systemctl", "poweroff"])
        return {"ok": True, "message": "Shutting down the PC."}
    raise ValueError("That isn't something the PC helper can do.")


def answer(req: dict, readings: Readings) -> dict:
    op = req.get("op")
    try:
        if op == "status":
            return readings.status()
        if op == "logs":
            return logs(req.get("name"), req.get("lines") or 200)
        if op == "act":
            got = act(str(req.get("do") or ""), req.get("target"))
            print(f"did {req.get('do')} {req.get('target') or ''} for {str(req.get('by') or '?')[:60]!r}", flush=True)
            if req.get("do") in ("start", "stop", "restart"):
                readings.refresh_slow()
            return got
        raise ValueError("Unknown request.")
    except ValueError as e:
        return {"ok": False, "error": str(e)}
    except Exception as e:  # noqa: BLE001 — always answer
        print(f"{op}: {type(e).__name__}: {e}", flush=True)
        return {"ok": False, "error": f"The PC helper hit a problem ({type(e).__name__})."}


# ── the socket ───────────────────────────────────────────────────────────────
def handle(conn: socket.socket, readings: Readings) -> None:
    with conn:
        try:
            conn.settimeout(10)
            _, uid, _ = struct.unpack("3i", conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
            if uid not in CALLERS:
                return
            data = b""
            while not data.endswith(b"\n") and len(data) < 8192:
                got = conn.recv(4096)
                if not got:
                    break
                data += got
            req = json.loads(data)
            conn.settimeout(90)
            conn.sendall(json.dumps(answer(req if isinstance(req, dict) else {}, readings)).encode() + b"\n")
        except (OSError, ValueError):
            pass


def serve() -> None:
    wake_ready(True)
    readings = Readings()
    threading.Thread(target=readings.loop, daemon=True).start()
    threading.Thread(target=readings.slow_loop, daemon=True).start()
    SOCK.unlink(missing_ok=True)
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    old = os.umask(0o111)                 # anyone may knock; handle() checks who it is
    s.bind(str(SOCK))
    os.umask(old)
    s.listen(16)
    print(f"Ghost PC helper on {SOCK}", flush=True)
    while True:
        conn, _ = s.accept()
        threading.Thread(target=handle, args=(conn, readings), daemon=True).start()


UNIT = "/etc/systemd/system/ghost-pc.service"
BIN = "/usr/local/sbin/ghost-pc"


def install() -> None:
    if not SOCK.parent.is_dir():
        sys.exit(f"No Ghost data folder at {SOCK.parent}")
    me = Path(__file__).resolve()
    if str(me) != BIN:
        shutil.copyfile(me, BIN)
    os.chmod(BIN, 0o755)
    Path(UNIT).write_text(f"""[Unit]
Description=Ghost PC helper (stats and controls for the Ghost PC app)
After=docker.service
[Service]
Environment=GHOST_DIR={GHOST_DIR}
ExecStart=/usr/bin/python3 -I {BIN} serve
Restart=always
RestartSec=3
[Install]
WantedBy=multi-user.target
""")
    subprocess.run(["systemctl", "daemon-reload"], check=True)
    subprocess.run(["systemctl", "enable", "ghost-pc.service"], check=True)
    subprocess.run(["systemctl", "restart", "ghost-pc.service"], check=True)
    print("The PC helper is on. Next: pair the Ghost PC app, then tick the phone on the admin page.")


def remove() -> None:
    subprocess.run(["systemctl", "disable", "--now", "ghost-pc.service"], check=False)
    for p in (UNIT, BIN, SOCK):
        Path(p).unlink(missing_ok=True)
    subprocess.run(["systemctl", "daemon-reload"], check=False)
    print("The PC helper is off.")


if __name__ == "__main__":
    what = sys.argv[1] if len(sys.argv) == 2 else ""
    if what in ("install", "remove", "serve") and os.getuid() != 0 and "GHOST_PC_SOCK" not in os.environ:
        sys.exit("Run it with sudo.")
    if what == "serve":
        serve()
    elif what == "install":
        install()
    elif what == "remove":
        remove()
    elif what == "status":
        r = Readings()
        r.refresh_slow()
        print(json.dumps(r.status(), indent=1))
    else:
        sys.exit(__doc__)
