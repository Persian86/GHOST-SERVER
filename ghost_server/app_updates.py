"""Updates for the Ghost apps (tablet, bedroom hub, phone, the Ghost PC app, and the Windows desktop app).

Each app's GitHub build signs a release APK with Ghost's permanent app key and publishes it as a
release (tag app-<versionCode>) on its own private repository. Ghost Server reads those releases
with a read-only GitHub token you paste on the admin page, downloads the newest APK, checks it
against its description (package, size, SHA-256) and keeps it in /data/apps. Nothing is offered
until you approve it (or turn on automatic updates). The apps ask GET /api/v1/app-update; an
approved, newer build is offered, they download it from /api/v1/apps/<package>/<code>.apk (or .exe), check
its SHA-256 and hand it to Android, which installs it only if it's signed with the same key as
the installed app.

The desktop app works the same way with a Windows installer (app.exe) instead of an APK. Windows has
no such key check, so the PC relies on the pinned connection to this server and the SHA-256, and it
always asks the person at the PC before installing.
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

APPS = [
    {"id": "tablet", "name": "Tablet app", "repo": "Persian86/Ghost-Tablet-Agent", "package": "com.adam.ghosttablet"},
    {"id": "hub", "name": "Bedroom hub app", "repo": "Persian86/ghost-tablet-hub-master-bedroom",
     "package": "com.adam.ghosthub.bedroom"},
    {"id": "phone", "name": "Phone app", "repo": "Persian86/Ghost-Android-Mobile-Agent", "package": "com.adam.ghostagent"},
    {"id": "desktop", "name": "Desktop app", "repo": "Persian86/DESK-TOP-AI", "package": "com.adam.ghostdesktop",
     "ext": "exe"},
    {"id": "pc", "name": "Ghost PC app", "repo": "Persian86/Ghost-PC", "package": "com.adam.ghostpc"},
]
TOKEN = "github_app_token"           # read-only token for the private app repositories
APPROVED = "app_update_approved"     # {package: version_code}
AUTO = "app_update_auto"
SEEN = "app_update_seen"             # {device_id: {"package", "version_code", "can_install", "at"}}
STATE = "app_update_state"           # {"checked_at", "errors": {package: text}}
CHECK_EVERY = 5 * 60              # GitHub is asked every 5 minutes (one small request per app)
MAX_APK = 300 * 1024 * 1024
MAX_EXE = 600 * 1024 * 1024        # the Windows installer carries everything Ghost needs
KEEP = 2
_PKG = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$")
_lock = threading.Lock()
store.SECRET_KEYS.add(TOKEN)          # never shown back on the admin page


def _known(package: str) -> dict | None:
    return next((a for a in APPS if a["package"] == package), None)


def ext(package: str) -> str:
    return (_known(package) or {}).get("ext", "apk")


def _dir(package: str) -> Path:
    return config.DATA_DIR / "apps" / package


def available(package: str) -> list[dict]:
    out = []
    if not _known(package):
        return out
    for meta in _dir(package).glob("*/app.json"):
        try:
            m = json.loads(meta.read_text())
        except (OSError, ValueError):
            continue
        if m.get("package") == package and isinstance(m.get("version_code"), int) and (meta.parent / f"app.{ext(package)}").is_file():
            out.append(m)
    return sorted(out, key=lambda m: m["version_code"], reverse=True)


def latest(package: str) -> dict | None:
    a = available(package)
    return a[0] if a else None


def _headers(token: str, binary: bool = False) -> dict:
    return {"Authorization": f"Bearer {token}", "User-Agent": "ghost-server", "X-GitHub-Api-Version": "2022-11-28",
            "Accept": "application/octet-stream" if binary else "application/vnd.github+json"}


def _asset(url: str, token: str, limit: int) -> bytes:
    import httpx
    # GitHub answers with a redirect to its file store; httpx drops Authorization when the host changes.
    with httpx.stream("GET", url, headers=_headers(token, True), follow_redirects=True, timeout=120) as r:
        r.raise_for_status()
        buf = bytearray()
        for chunk in r.iter_bytes():
            buf += chunk
            if len(buf) > limit:
                raise ValueError("download larger than expected")
        return bytes(buf)


def _verify(app: dict, meta: dict, apk: bytes) -> None:
    if meta.get("package") != app["package"]:
        raise ValueError(f"release is for {meta.get('package')!r}, not {app['package']}")
    if not isinstance(meta.get("version_code"), int) or meta["version_code"] <= 0:
        raise ValueError("release has no version code")
    if len(apk) != meta.get("size") or hashlib.sha256(apk).hexdigest() != meta.get("sha256"):
        raise ValueError("the download doesn't match its description")
    if app.get("ext") == "exe":
        if apk[:2] != b"MZ":
            raise ValueError("not a Windows program")
    elif apk[:4] != b"PK\x03\x04":
        raise ValueError("not an APK")


def _check_one(app: dict, token: str) -> bool:
    import httpx
    r = httpx.get(f"https://api.github.com/repos/{app['repo']}/releases?per_page=20", headers=_headers(token), timeout=20)
    if r.status_code in (401, 403, 404):
        raise ValueError(f"GitHub refused ({r.status_code}): check the token can read {app['repo']}")
    r.raise_for_status()
    rels = [x for x in r.json() if str(x.get("tag_name", "")).startswith("app-")
            and not x.get("draft") and not x.get("prerelease")]
    rels.sort(key=lambda x: int(x["tag_name"][4:]) if x["tag_name"][4:].isdigit() else -1, reverse=True)
    if not rels or not rels[0]["tag_name"][4:].isdigit():
        return False
    code = int(rels[0]["tag_name"][4:])
    have = latest(app["package"])
    if have and have["version_code"] >= code:
        return False
    assets = {a["name"]: a["url"] for a in rels[0].get("assets", [])}
    meta = json.loads(_asset(assets["app.json"], token, 16384))
    if meta.get("version_code") != code:
        raise ValueError("release tag and description disagree")
    name = f"app.{ext(app['package'])}"
    apk = _asset(assets[name], token, MAX_EXE if name == "app.exe" else MAX_APK)
    _verify(app, meta, apk)
    clean = {k: meta[k] for k in ("package", "version_code", "version_name", "size", "sha256") if k in meta}
    clean["version_name"] = str(clean.get("version_name", ""))[:32]
    clean["commit"] = str(meta.get("commit", ""))[:40]
    clean["published"] = rels[0].get("published_at", "")
    dest = _dir(app["package"]) / str(code)
    tmp = _dir(app["package"]) / f".{code}.part"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    (tmp / name).write_bytes(apk)
    (tmp / "app.json").write_text(json.dumps(clean))
    shutil.rmtree(dest, ignore_errors=True)
    tmp.rename(dest)
    for old in available(app["package"])[KEEP:]:
        shutil.rmtree(_dir(app["package"]) / str(old["version_code"]), ignore_errors=True)
    store.add_security_event(f"{app['name']} build {code} downloaded and checked", level="ok")
    return True


def check(force: bool = False) -> dict:
    with _lock:
        st = dict(store.get(STATE) or {})
        if not force and time.time() - float(st.get("checked_at") or 0) < CHECK_EVERY:
            return st
        token = str(store.get(TOKEN) or "")
        errors = {}
        if not token:
            errors["*"] = "Add a read-only GitHub token to fetch app builds"
        else:
            for app in APPS:
                try:
                    if _check_one(app, token) and store.get(AUTO):
                        nudge(app["package"])
                except Exception as e:  # noqa: BLE001 — each app separately; try again later
                    errors[app["package"]] = f"{type(e).__name__}: {str(e)[:120]}"
        st.update(checked_at=time.time(), errors=errors)
        store.put(STATE, st)
        return st


def nudge(package: str) -> int:
    """Tell the connected devices running this app to check for its update right now, instead of
    waiting for their 30-minute check. Safe from any thread; never raises."""
    try:
        from .hub import hub
        ids = [d for d, v in (store.get(SEEN) or {}).items() if v.get("package") == package and d in hub.conns]
        return sum(1 for d in ids if hub.send_sync(d, {"type": "app_update", "package": package}))
    except Exception:  # noqa: BLE001
        return 0


def target(package: str) -> dict | None:
    if store.get(AUTO):
        return latest(package)
    want = (store.get(APPROVED) or {}).get(package)
    return next((m for m in available(package) if m["version_code"] == want), None) if want else None


def seen(device: dict, package: str, code: int, can_install: bool, problem: str = "") -> None:
    if not _known(package):
        return
    s = dict(store.get(SEEN) or {})
    prev = s.get(device["id"]) or {}
    problem = re.sub(r"[\x00-\x1f]", " ", str(problem or ""))[:160]
    now = {"package": package, "version_code": code, "can_install": can_install, "problem": problem}
    if any(prev.get(k) != v for k, v in now.items()) or time.time() - float(prev.get("at") or 0) > 300:
        s[device["id"]] = {**now, "at": time.time()}
        store.put(SEEN, s)


def offer(package: str, code: int) -> dict | None:
    t = target(package) if _known(package) else None
    if not t or t["version_code"] <= code:
        return None
    return {"version_code": t["version_code"], "version_name": t.get("version_name", ""), "size": t["size"],
            "sha256": t["sha256"], "path": f"/api/v1/apps/{package}/{t['version_code']}.{ext(package)}"}


def app_path(package: str, code: int) -> Path | None:
    if not _known(package) or not _PKG.match(package):
        return None
    t = target(package)
    if not t or t["version_code"] != code:
        return None
    p = _dir(package) / str(code) / f"app.{ext(package)}"
    return p if p.is_file() else None


def overview() -> dict:
    s = store.get(SEEN) or {}
    names = {d["id"]: d.get("name") or d["id"] for d in store.devices()}
    st = store.get(STATE) or {}
    approved = store.get(APPROVED) or {}
    apps = []
    for app in APPS:
        lat, t = latest(app["package"]), target(app["package"])
        devices = [{"id": did, "name": names.get(did, did), "version_code": v.get("version_code"),
                    "can_install": v.get("can_install", True), "problem": "" if lat and (v.get("version_code") or 0) >= lat["version_code"] else v.get("problem", ""), "seen": v.get("at") or 0,
                    "updating_to": t["version_code"] if t and t["version_code"] > (v.get("version_code") or 0) else 0}
                   for did, v in s.items() if v.get("package") == app["package"] and did in names]
        apps.append({**app, "latest": lat, "approved": approved.get(app["package"]) or 0, "devices": devices,
                     "error": (st.get("errors") or {}).get(app["package"], "")})
    return {"apps": apps, "auto": bool(store.get(AUTO)), "has_token": bool(store.get(TOKEN)),
            "checked_at": st.get("checked_at") or 0, "error": (st.get("errors") or {}).get("*", "")}


async def loop():
    import asyncio
    await asyncio.sleep(60)
    while True:
        await asyncio.to_thread(check)
        await asyncio.sleep(CHECK_EVERY)
