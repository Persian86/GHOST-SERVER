"""The AI PC itself, on the Ghost PC app: how it's going, its containers and logs, and a few controls (docs/PC_APP.md).

Ghost Server can't do any of this from inside Docker, so it asks the small helper on the PC
(tools_build/pc_helper.py) over a socket file in the data folder. Only phones ticked on the admin page
get through, and everything they do goes in the security log.
"""
from __future__ import annotations

import json
import socket
import threading
import time

from fastapi import APIRouter, Depends, HTTPException, Request

from . import access, away, config, security, store
from .auth import _ip, admin_auth, device_auth

KIND = "manager"                 # what the Ghost PC app pairs as
PHONES = "pc_phones"             # ids of the phones allowed to manage this PC
WORDS = {"start": "started", "stop": "stopped", "restart": "restarted", "backup": "started a backup on",
         "reboot": "restarted", "shutdown": "shut down", "update": "started a Ghost update on"}
TELL = {"stop", "reboot", "shutdown"}     # these also message the owner's phone
SETUP = "The PC helper isn't running. On the AI PC run: sudo python3 /opt/ghost/src/tools_build/pc_helper.py install"

router = APIRouter()
_lock = threading.Lock()


def ask(req: dict, timeout: float = 30) -> dict:
    """One question to the helper. RuntimeError if it isn't there, ValueError with its own words if it says no."""
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        s.settimeout(timeout)
        s.connect(str(config.DATA_DIR / "pc.sock"))
        s.sendall(json.dumps(req).encode() + b"\n")
        data = b""
        while not data.endswith(b"\n"):
            got = s.recv(65536)
            if not got:
                break
            data += got
        r = json.loads(data)
    except (OSError, ValueError):
        raise RuntimeError(SETUP) from None
    finally:
        s.close()
    if not r.get("ok"):
        raise ValueError(str(r.get("error") or "The PC helper said no."))
    return r


# ── who may ──────────────────────────────────────────────────────────────────
def phones() -> list[dict]:
    chosen = set(store.get(PHONES) or [])
    return [{"id": d["id"], "name": d["name"], "allowed": d["id"] in chosen and bool(d["approved"]), "approved": bool(d["approved"]),
             "away": str(d["name"]).strip().lower() in away.allowed_names()}
            for d in store.devices() if d["kind"] == KIND and not access.limited(d["id"])]


def allowed(did: str) -> bool:
    row = store.device(did)
    return (row is not None and not row["revoked"] and bool(row["approved"]) and row["kind"] == KIND
            and did in (store.get(PHONES) or []) and not access.limited(did))


def allow(did: str, on: bool, away_too: bool | None = None) -> None:
    with _lock:
        if did not in {p["id"] for p in phones()}:
            raise ValueError("That isn't a phone with the Ghost PC app.")
        name = str(store.device(did)["name"]).strip()
        chosen = set(store.get(PHONES) or [])
        (chosen.add if on else chosen.discard)(did)
        store.put(PHONES, sorted(chosen))
        shared = any(d["id"] != did and str(d["name"]).strip().lower() == name.lower() for d in store.devices())
        if (away_too is not None or not on) and not (shared and not (on and away_too)):     # another device by this name keeps its own access
            names = [n.strip() for n in str(store.get(away.DEVICES) or "").split(",") if n.strip() and n.strip().lower() != name.lower()]
            if on and away_too:
                if "," in name:
                    raise ValueError("Rename the phone without a comma first.")
                names.append(name)
            store.put(away.DEVICES, ", ".join(names))
        store.add_security_event(f"{name} {'may now' if on else 'may no longer'} manage the AI PC", device_id=did, level="warn" if on else "ok")


def manager(dev: dict = Depends(device_auth)) -> dict:
    if not allowed(dev["id"]):
        raise HTTPException(403, "This phone isn't allowed to manage the PC yet. Tick it on the Ghost admin page, under Manage this PC.")
    return dev


# ── for the app ──────────────────────────────────────────────────────────────
def _update() -> dict:
    try:
        st = json.loads((config.DATA_DIR / "update_status.json").read_text())
        return {"ready": True, "pending": (config.DATA_DIR / "update_request").exists(), **st}
    except (OSError, ValueError):
        return {"ready": False, "pending": False, "state": "", "message": ""}


def _last_backup() -> float:
    try:
        return float((config.DATA_DIR / "last_backup").read_text().strip())
    except (OSError, ValueError):
        return 0.0


@router.get("/api/v1/pc")
def pc_get(request: Request, dev: dict = Depends(manager)):
    try:
        got = ask({"op": "status"})
    except (RuntimeError, ValueError) as e:
        raise HTTPException(503, str(e)) from None
    return {**got, "now": time.time(), "update": _update(), "last_backup": _last_backup(), "away": away.via_tunnel(request.headers)}


@router.get("/api/v1/pc/logs")
def pc_logs(name: str, lines: int = 200, dev: dict = Depends(manager)):
    try:
        return ask({"op": "logs", "name": name, "lines": lines})
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    except RuntimeError as e:
        raise HTTPException(503, str(e)) from None


@router.post("/api/v1/pc/do")
def pc_do(body: dict, request: Request, dev: dict = Depends(manager)):
    """{do: start|stop|restart|backup|update|reboot|shutdown, target?: a container}"""
    do, target = str(body.get("do") or ""), str(body.get("target") or "")[:128]
    if do not in WORDS:
        raise HTTPException(400, "That isn't something this app can do.")
    try:
        if do == "update":
            if not _update()["ready"]:
                raise ValueError("One-tap update isn't set up yet. On the AI PC run: sudo bash /opt/ghost/src/tools_build/updater.sh install")
            (config.DATA_DIR / "update_request").write_text(str(time.time()))
            got = {"ok": True, "message": "Updating Ghost. It takes about a minute."}
        else:
            got = ask({"op": "act", "do": do, "target": target, "by": dev["name"]}, 90)
    except ValueError as e:
        raise HTTPException(409, str(e)) from None
    except RuntimeError as e:
        raise HTTPException(503, str(e)) from None
    what = f"{dev['name']} {WORDS[do]} {target if do in ('start', 'stop', 'restart') else 'the AI PC'}"
    security.log(what, _ip(request), "warn" if do in TELL else "ok", dev["id"],
                 alert=what + "." if do in TELL else "", alert_key=f"pc:{do}:{target}", every=30)
    return got


@router.get("/api/v1/pc/activity")
def pc_activity(dev: dict = Depends(manager)):
    """What the phones with this app have done lately."""
    ids = [p["id"] for p in phones()] or [dev["id"]]
    rows = store.q(f"SELECT at, what, level FROM security_events WHERE device_id IN ({','.join('?' * len(ids))}) ORDER BY at DESC LIMIT 20", tuple(ids))
    return {"items": [dict(r) for r in rows]}


# ── for the admin page ───────────────────────────────────────────────────────
@router.get("/admin/api/pc")
def admin_pc(_: bool = Depends(admin_auth)):
    try:
        ask({"op": "status"}, 15)
        helper = ""
    except (RuntimeError, ValueError) as e:
        helper = str(e)
    return {"phones": phones(), "helper": helper, "away_ready": bool(away.url() and store.get(away.CF_ID) and store.get(away.CF_SECRET))}


@router.post("/admin/api/pc")
def admin_pc_set(body: dict, _: bool = Depends(admin_auth)):
    """{phone: id, allowed: bool, away?: bool}"""
    try:
        allow(str(body.get("phone") or ""), body.get("allowed") is True, body["away"] is True if "away" in body else None)
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    return {"phones": phones()}
