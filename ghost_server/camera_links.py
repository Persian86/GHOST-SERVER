"""The cameras' direct video links, one at a time: see where each points, test it, give it a new name or a new address.

The links hold the cameras' passwords, so the admin page only shows them masked, and changing one used to mean typing them
all again. Here only the name and the address (never the user name, password or path) are shown and changed.
"""
from __future__ import annotations

import re
import threading
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit

from . import cameras, store

BOXES = {"camera_direct_streams": "Live picture", "camera_main_streams": "Enlarged picture", "rtsp_cameras": "Extra camera"}
_HOST = re.compile(r"^(?=.{1,253}$)[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?$")
_lock = threading.Lock()


def _parts(line: str) -> tuple[str, str] | None:
    if "=" not in line or line.lstrip().startswith("#"):
        return None
    name, url = (p.strip() for p in line.split("=", 1))
    return (name, url) if name and url.lower().startswith(("rtsp://", "rtsps://", "http://", "https://")) else None


def _host(url: str) -> str:
    try:
        return urlsplit(url).hostname or ""
    except ValueError:
        return ""


def _rows() -> list[tuple[str, int, str, str]]:
    return [(box, n, *p) for box in BOXES for n, line in enumerate(str(store.get(box) or "").splitlines()) if (p := _parts(line))]


def links() -> list[dict]:
    """One entry for each camera name: its address, and the camera in Ghost it belongs to."""
    cams, out = cameras.all_cameras(), {}
    for box, _, name, url in _rows():
        r = out.setdefault(cameras.key(name), {"name": name, "hosts": [], "uses": [], "camera": ""})
        if (h := _host(url)) and h not in r["hosts"]:
            r["hosts"].append(h)
        if BOXES[box] not in r["uses"]:
            r["uses"].append(BOXES[box])
        own = next((c for c in cams if c.source == "ha" and cameras.same(c, name)), None)
        r["camera"] = own.name if own else ""
    return list(out.values())


def _new_host(url: str, host: str) -> str:
    """The same link at another address. Everything else is kept to the letter: user, password, port and path."""
    scheme, rest = url.split("://", 1)
    end = re.search(r"[/?#]", rest)
    at = end.start() if end else len(rest)
    where, path = rest[:at], rest[at:]
    login, _, spot = where.rpartition("@")
    port = re.search(r":\d+$", spot)
    return f"{scheme}://{login + '@' if login else ''}{host}{port.group(0) if port else ''}{path}"


def change(name: str, new_name: str = "", new_host: str = "") -> None:
    new_name, new_host = re.sub(r"\s+", " ", str(new_name or "")).strip(), str(new_host or "").strip()
    want = cameras.key(name)
    if new_name and (len(new_name) > 60 or re.search(r"[=#\x00-\x1f]", new_name) or not cameras.key(new_name)):
        raise ValueError("Use a short name without = or #.")
    if new_host and not _HOST.match(new_host):
        raise ValueError("That address isn't right. It should look like 192.168.1.50.")
    with _lock:
        rows = _rows()
        if not want or not any(cameras.key(n) == want for _, _, n, _ in rows):
            raise ValueError("That camera link has gone. Reload the page.")
        if new_name and cameras.key(new_name) != want and any(cameras.key(n) == cameras.key(new_name) for _, _, n, _ in rows):
            raise ValueError("Another camera link already has that name.")
        for box in BOXES:
            lines, touched = str(store.get(box) or "").splitlines(), False
            for n, line in enumerate(lines):
                p = _parts(line)
                if p and cameras.key(p[0]) == want:
                    lines[n] = f"{new_name or p[0]} = {_new_host(p[1], new_host) if new_host else p[1]}"
                    touched = True
            if touched:
                store.put(box, "\n".join(lines))
        if new_name and cameras.key(new_name) != want:        # Guard, Frigate and the front door go on knowing it by the old name
            aliases = store.get(cameras.ALIASES)
            aliases = dict(aliases) if isinstance(aliases, dict) else {}
            aliases = {k: (new_name if cameras.key(v) == want else v) for k, v in aliases.items() if k != cameras.key(new_name)}
            aliases[want] = new_name
            store.put(cameras.ALIASES, aliases)


def check() -> dict[str, bool]:
    """{name: does its live link send a picture now?} Battery cameras can take several seconds to wake."""
    first: dict[str, tuple[str, str]] = {}
    for _, _, name, url in _rows():
        first.setdefault(cameras.key(name), (name, url))

    def look(item: tuple[str, str]) -> tuple[str, bool]:
        try:
            return item[0], len(cameras.snapshot(cameras.Cam("rtsp:check", item[0], "rtsp", item[1]), timeout=12)) > 500
        except Exception:  # noqa: BLE001 — the reason can hold the link
            return item[0], False
    with ThreadPoolExecutor(4) as pool:
        return dict(pool.map(look, first.values()))
