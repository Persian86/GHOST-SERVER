"""Who may call Ghost Server: device keys, the admin login, and the admin password for actions
outside the admin page. Used by app.py and the route modules."""
from __future__ import annotations
import asyncio
import hashlib
import hmac
import json
import secrets
from fastapi import Header, HTTPException, Request
from . import (security, store)
from .hub import hub

# ─────────────────────────────────────────────────────────────────────────────
#  Auth helpers
# ─────────────────────────────────────────────────────────────────────────────
def _key_from(authorization: str | None, k: str | None = None) -> str:
    if authorization and authorization.startswith("Bearer "):
        return authorization[7:].strip()
    return (k or "").strip()


def _ip(request) -> str:
    return getattr(getattr(request, "client", None), "host", "") or ""


from . import access

def _close_device_link(did, code=1000, reason="access policy changed"):
    conn = hub.conns.get(did)
    if conn is not None and hub.loop is not None:
        asyncio.run_coroutine_threadsafe(conn.ws.close(code=code,reason=reason),hub.loop)

WAITING = "Waiting for approval — approve this device on the Ghost Server admin page (Security)"


def _check_device(row, ip: str, secure: bool | None = None) -> None:
    """Shared by the HTTP API and the live link: approval, "used from a new address" alerts, and
    remembering whether the device has moved to HTTPS (shown on the Security tab)."""
    if not row["approved"]:
        raise HTTPException(403, WAITING)
    if secure is not None:
        info = json.loads(row["info"] or "{}")
        if info.get("https") != secure:
            store.touch_device(row["id"], info={"https": secure})
    if ip and store.note_ip(row["id"], ip):
        security.log(f"{row['name']} connected from a new address", ip, "warn", row["id"],
                     alert=f"{row['name']} just connected from a new address ({ip}). If that wasn't you, "
                           "remove it on the admin page.", alert_key="ip:" + row["id"], every=3600)


def device_auth(request: Request, authorization: str | None = Header(None)) -> dict:
    row = store.device_by_key(_key_from(authorization))
    if row is None:
        raise HTTPException(401, "Unknown or revoked device key — pair this device again")
    _check_device(row, _ip(request), request.url.scheme == "https")
    try:
        access.check_route(row["id"],request.method,request.url.path)
    except PermissionError as exc:
        raise HTTPException(403,str(exc))
    store.touch_device(row["id"])
    return {"id": row["id"], "name": row["name"], "kind": row["kind"]}


def _pw_hash(pw: str, salt: str | None = None) -> str:
    salt = salt or secrets.token_hex(8)
    h = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt.encode(), 200_000).hex()
    return f"{salt}${h}"


def _pw_ok(pw: str, stored: str) -> bool:
    try:
        salt, _ = stored.split("$", 1)
        return hmac.compare_digest(_pw_hash(pw, salt), stored)
    except ValueError:
        return False


def admin_auth(request: Request) -> bool:
    # the page's own background refresh says X-Ghost-Passive: it mustn't keep an unattended page unlocked
    passive = request.headers.get("x-ghost-passive") == "1"
    if not security.session_ok(request.cookies.get("ghost_admin", ""), touch=not passive):
        raise HTTPException(401, "Admin login needed")
    # another web page can't make your browser change things here: it can't add this header
    if request.method not in ("GET", "HEAD", "OPTIONS") and request.headers.get("x-ghost-admin") != "1":
        raise HTTPException(403, "Missing X-Ghost-Admin header")
    return True


def _admin_password_check(pw: str, code: str, ip: str, what: str) -> None:
    """Password (+ two-step code if on) for actions outside the admin page, e.g. adding a
    person on the tablet. Wrong tries count towards the same lockout as the login page."""
    left = security.locked_for("admin", ip)
    if left:
        raise HTTPException(429, f"Too many wrong tries — wait {security.lock_words(left)}")
    stored = str(store.get("admin_password_hash") or "")
    ok = bool(stored) and _pw_ok(pw, stored)
    if ok and security.two_step_on():
        ok = bool(security.check_second_step(code))
    if not ok:
        if security.fail("admin", ip):
            security.log(f"Admin page locked for 15 minutes ({what})", ip, "bad",
                         alert="Too many wrong admin passwords — the admin page is locked for 15 minutes.",
                         alert_key="lock:admin")
        else:
            security.log(f"Wrong admin password or code ({what})", ip, "bad",
                         alert="Someone typed a wrong Ghost admin password.", alert_key="fail:admin")
        raise HTTPException(403, "That isn't the admin password" +
                            (" and code" if security.two_step_on() else ""))
    security.clear("admin", ip)


