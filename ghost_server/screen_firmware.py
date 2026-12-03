"""Over-the-air updates for the room screens.

GitHub publishes each merged screen firmware as a release (tag screen-v<version>, built and
signed by .github/workflows/waveshare.yml). Ghost Server checks for new ones, downloads and
checks them, and keeps the newest few in /data/firmware. Nothing reaches a screen until you
approve a version on the admin page (or turn on automatic updates). Each screen reports its
version when it checks in (GET /api/v1/modes); an approved, newer version is offered there, and
the screen downloads it from /api/v1/firmware/<version>/app.bin, checks it, installs it into its
spare slot and restarts. The screen itself only accepts images signed by the Ghost build.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import threading
import time
from pathlib import Path

from . import config, store

REPO = "Persian86/GHOST-SERVER"
BOARD = "waveshare-4b"
KEEP = 3
CHECK_EVERY = 6 * 3600
MAX_IMAGE = 0x7E0000                      # one over-the-air slot
SEEN = "screen_fw_seen"                   # {device_id: {"version", "at"}}
APPROVED = "screen_fw_approved"           # the version you said yes to
AUTO = "screen_fw_auto"                   # offer the newest automatically
STATE = "screen_fw_state"                 # {"checked_at", "error"}
_VERSION = re.compile(r"^\d{1,3}\.\d{1,3}\.\d{1,3}$")
_lock = threading.Lock()


def _dir() -> Path:
    return config.DATA_DIR / "firmware"


def vkey(v: str) -> tuple:
    try:
        return tuple(int(x) for x in str(v).split("."))
    except ValueError:
        return (-1,)


def available() -> list[dict]:
    """Downloaded, checked versions, newest first."""
    out = []
    for meta in _dir().glob("*/firmware.json"):
        try:
            m = json.loads(meta.read_text())
        except (OSError, ValueError):
            continue
        if _VERSION.match(str(m.get("version", ""))) and (meta.parent / "app.bin").is_file():
            out.append(m)
    return sorted(out, key=lambda m: vkey(m["version"]), reverse=True)


def latest() -> dict | None:
    a = available()
    return a[0] if a else None


def _get(url: str, limit: int) -> bytes:
    import httpx
    with httpx.stream("GET", url, follow_redirects=True, timeout=60,
                      headers={"Accept": "application/octet-stream", "User-Agent": "ghost-server"}) as r:
        r.raise_for_status()
        buf = bytearray()
        for chunk in r.iter_bytes():
            buf += chunk
            if len(buf) > limit:
                raise ValueError("download larger than expected")
        return bytes(buf)


def _verify(meta: dict, app: bytes, sums: str) -> None:
    if meta.get("board") != BOARD or not _VERSION.match(str(meta.get("version", ""))):
        raise ValueError("not room screen firmware")
    digest = hashlib.sha256(app).hexdigest()
    if digest != meta.get("sha256") or len(app) != meta.get("size"):
        raise ValueError("firmware doesn't match its description")
    listed = {p[1].lstrip("*"): p[0] for p in (line.split() for line in sums.splitlines()) if len(p) == 2}
    if listed.get("ghost_room_4b.bin") != digest:
        raise ValueError("firmware doesn't match its checksum list")
    if len(app) > MAX_IMAGE or app[:1] != b"\xe9" or int.from_bytes(app[12:14], "little") != 9:
        raise ValueError("not an ESP32-S3 application image")
    if app[48:80].split(b"\0")[0].decode("ascii", "replace") != meta["version"]:
        raise ValueError("image version differs from its description")


def check(force: bool = False) -> dict:
    """Look for a newer screen release on GitHub and download it. Returns the state."""
    with _lock:
        st = dict(store.get(STATE) or {})
        if not force and time.time() - float(st.get("checked_at") or 0) < CHECK_EVERY:
            return st
        st.update(checked_at=time.time(), error="")
        try:
            import httpx
            r = httpx.get(f"https://api.github.com/repos/{REPO}/releases?per_page=30", timeout=20,
                          headers={"Accept": "application/vnd.github+json", "User-Agent": "ghost-server"})
            r.raise_for_status()
            rels = [x for x in r.json() if str(x.get("tag_name", "")).startswith("screen-v")
                    and not x.get("draft") and not x.get("prerelease")]
            rels.sort(key=lambda x: vkey(x["tag_name"][8:]), reverse=True)
            if rels:
                rel = rels[0]
                version = rel["tag_name"][8:]
                have = latest()
                if _VERSION.match(version) and (not have or vkey(version) > vkey(have["version"])):
                    assets = {a["name"]: a["browser_download_url"] for a in rel.get("assets", [])}
                    meta = json.loads(_get(assets["firmware.json"], 4096))
                    app = _get(assets["ghost_room_4b.bin"], MAX_IMAGE)
                    sums = _get(assets["SHA256SUMS"], 4096).decode()
                    _verify(meta, app, sums)
                    meta["commit"] = str(meta.get("commit", ""))[:40]
                    meta["published"] = rel.get("published_at", "")
                    dest = _dir() / version
                    tmp = _dir() / f".{version}.part"
                    shutil.rmtree(tmp, ignore_errors=True)
                    tmp.mkdir(parents=True)
                    (tmp / "app.bin").write_bytes(app)
                    (tmp / "firmware.json").write_text(json.dumps(meta))
                    shutil.rmtree(dest, ignore_errors=True)
                    tmp.rename(dest)
                    for old in available()[KEEP:]:
                        shutil.rmtree(_dir() / old["version"], ignore_errors=True)
                    store.add_security_event(f"room screen firmware {version} downloaded and checked", level="ok")
        except Exception as e:  # noqa: BLE001 — try again next time
            st["error"] = f"{type(e).__name__}: {str(e)[:120]}"
        store.put(STATE, st)
        return st


def target() -> dict | None:
    """The version screens should move to, if any."""
    if store.get(AUTO):
        return latest()
    want = store.get(APPROVED)
    return next((m for m in available() if m["version"] == want), None) if want else None


def seen(device: dict, version: str | None) -> None:
    if device.get("kind") != "room" or not version or not _VERSION.match(version):
        return
    s = dict(store.get(SEEN) or {})
    prev = s.get(device["id"]) or {}
    if prev.get("version") != version or time.time() - float(prev.get("at") or 0) > 300:
        s[device["id"]] = {"version": version, "at": time.time()}
        store.put(SEEN, s)


def offer(device: dict, version: str | None) -> dict | None:
    """What /api/v1/modes tells this screen: an approved, newer version, or nothing."""
    if device.get("kind") != "room" or not version or not _VERSION.match(version):
        return None
    t = target()
    if not t or vkey(t["version"]) <= vkey(version):
        return None
    return {"version": t["version"], "size": t["size"], "sha256": t["sha256"]}


def image_path(version: str) -> Path | None:
    if not _VERSION.match(version or ""):
        return None
    p = _dir() / version / "app.bin"
    return p if p.is_file() else None


def overview() -> dict:
    """For the admin page."""
    t = target()
    s = store.get(SEEN) or {}
    screens = []
    for d in store.devices():
        if d.get("kind") != "room":
            continue
        v = (s.get(d["id"]) or {}).get("version") or ""
        screens.append({"id": d["id"], "name": d.get("name") or d["id"], "version": v,
                        "seen": (s.get(d["id"]) or {}).get("at") or 0,
                        "updating_to": t["version"] if t and v and vkey(t["version"]) > vkey(v) else ""})
    st = store.get(STATE) or {}
    return {"latest": latest(), "approved": store.get(APPROVED) or "", "auto": bool(store.get(AUTO)),
            "screens": screens, "checked_at": st.get("checked_at") or 0, "error": st.get("error") or ""}


async def loop():
    """Look for new screen firmware every few hours."""
    import asyncio
    await asyncio.sleep(60)
    while True:
        await asyncio.to_thread(check)
        await asyncio.sleep(1800)
